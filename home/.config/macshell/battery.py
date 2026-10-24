"""Battery panel (click the battery in the menu bar): level and power graphs for the last 24 hours,
time estimates, health and charge limit. Same glass and effects as the Control Center.

History comes from UPower's own logs in /var/lib/upower, so the graphs are filled from boot on."""
import glob
import cairo
import math
import os
import time

from gi.repository import Gdk, GLib, Gtk, GtkLayerShell

from common import Overlay, glass, run
from controlcenter import flat_button

BAT = "/sys/class/power_supply/BAT0"
UPOWER = "/var/lib/upower"
DAY = 24 * 3600
BINS = 96                      # 15-minute bars in the power graph
GREEN = (0.188, 0.820, 0.345)  # macOS system green (#30d158): charging
WHITE = (1.0, 1.0, 1.0)        # not charging


def read(attr, default=None):
    try:
        with open(os.path.join(BAT, attr), errors="ignore") as f:  # model_name has junk bytes
            v = "".join(c for c in f.read() if c.isprintable()).strip()
        return int(v) if v.lstrip("-").isdigit() else v
    except OSError:
        return default


def on_ac():
    for path in glob.glob("/sys/class/power_supply/*/online"):
        try:
            if open(path).read().strip() == "1":
                return True
        except OSError:
            pass
    return False


def history(kind):
    """[(timestamp, value, state)] from UPower's log for this battery (the largest matching file)."""
    files = [f for f in glob.glob(os.path.join(UPOWER, f"history-{kind}-*.dat")) if "generic_id" not in f]
    if not files:
        return []
    rows = []
    try:
        with open(max(files, key=os.path.getsize)) as f:
            for line in f:
                parts = line.split()
                if len(parts) == 3 and parts[2] != "unknown":
                    rows.append((int(parts[0]), float(parts[1]), parts[2]))
    except (OSError, ValueError):
        return []
    return rows


def hm(hours):
    if hours <= 0 or hours > 48:
        return None
    m = round(hours * 60)
    return f"{m // 60}:{m % 60:02d}"


def snapshot():
    """Everything the battery views show, read now: status line, 24 h level / power series, stats.
    Shared by the menu-bar panel and Task Manager's Battery page."""
    now = time.time()
    cap = read("capacity", 0)
    status = read("status", "Unknown")
    ac = on_ac()
    e_now, e_full = read("energy_now", 0) / 1e6, read("energy_full", 0) / 1e6
    e_design = read("energy_full_design", 0) / 1e6
    watts = abs(read("power_now", 0)) / 1e6
    limit = read("charge_control_end_threshold")
    start = read("charge_control_start_threshold")
    shown = 100 if cap >= 99 else cap
    left = None

    if status == "Charging":
        goal = e_full * (limit if isinstance(limit, int) and limit < 100 else 100) / 100
        left = hm((goal - e_now) / watts) if watts > 0.1 else None
        line = f"Charging · {left} until {'limit' if isinstance(limit, int) and limit < 100 else 'full'}" \
            if left else "Charging"
    elif ac:
        if shown == 100 or status == "Full":
            line = "Fully Charged"
        elif isinstance(limit, int) and limit < 100 and cap >= (start or limit) - 1:
            line = f"Charging on hold · limit {limit}%"
        else:
            line = "Not Charging"
    else:
        left = hm(e_now / watts) if watts > 0.1 else None
        line = f"{left} remaining" if left else "On battery"

    # level: UPower's log for the last day, plus where we are right now
    pts, before = [], None
    for t, v, state in history("charge"):
        if t < now - DAY:
            before = (t, v, state)
            continue
        pts.append((t, v, state == "charging"))
    if before:
        pts.insert(0, (now - DAY, before[1], before[2] == "charging"))
    pts.append((now, min(cap, 100), status == "Charging"))

    # power: one bar per 15 minutes, the rate in force at that time
    rates = history("rate")
    bins, j, cur = [], 0, None
    for i in range(BINS):
        t = now - DAY + (i + 0.5) * DAY / BINS
        while j < len(rates) and rates[j][0] <= t:
            cur = rates[j]
            j += 1
        bins.append((t, cur[1] if cur else 0.0, bool(cur) and cur[2] == "charging"))
    if bins:
        bins[-1] = (now, watts, status == "Charging")
    peak = max([v for _t, v, _c in bins] + [1])

    health = e_full / e_design * 100 if e_design else 0
    stats = [
        ("Condition", "Normal" if health >= 80 else "Service Recommended"),
        ("Maximum Capacity", f"{health:.1f}%" if health else "—"),
        ("Cycle Count", str(read("cycle_count", "—"))),
        ("Energy", f"{e_now:.1f} / {e_full:.1f} Wh"),
        ("Power Draw", f"{watts:.1f} W" + (" in" if status == "Charging" else "")),
        ("Voltage", f"{read('voltage_now', 0) / 1e6:.2f} V"),
        ("Charge Limit", f"{limit}% (resumes {start}%)" if isinstance(limit, int) and limit < 100
         and isinstance(start, int) else f"{limit or 100}%"),
        ("Technology", str(read("technology", "—"))),
    ]
    return {"cap": cap, "shown": shown, "status": status, "ac": ac, "line": line, "left": left,
            "source": "Power Adapter" if ac else "Battery", "watts": watts, "level": pts,
            "power": bins, "power_top": 5 * math.ceil(peak / 5), "stats": stats,
            "design_wh": e_design, "full_wh": e_full,
            "model": f"{read('manufacturer', '')} {read('model_name', '')}".strip()}


class Chart(Gtk.DrawingArea):
    """Last-24-hours chart: 'area' (battery level, %) or 'bars' (power, W). Hover shows a readout."""

    PAD_R = 34   # room for the y labels on the right
    PAD_B = 16   # room for the time labels

    def __init__(self, kind, readout):
        super().__init__()
        self.kind, self.readout = kind, readout
        self.points = []    # area: [(t, pct, charging)]; bars: [(t, watts, charging)] one per bin
        self.top = 100
        self.hover = None
        self.set_size_request(-1, 104 if kind == "area" else 84)
        self.add_events(Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK)
        self.connect("draw", self._draw)
        self.connect("motion-notify-event", self._motion)
        self.connect("leave-notify-event", self._leave)

    def set_points(self, points, top=100):
        self.points, self.top = points, top
        self.queue_draw()

    def _plot(self):
        w, h = self.get_allocated_width(), self.get_allocated_height()
        return 0, 4, w - self.PAD_R, h - self.PAD_B - 4

    def _x(self, t, now):
        x, _y, pw, _ph = self._plot()
        return x + (t - (now - DAY)) / DAY * pw

    def _motion(self, _w, ev):
        self.hover = ev.x
        self.queue_draw()
        return False

    def _leave(self, *_):
        self.hover = None
        self.readout()
        self.queue_draw()
        return False

    def _draw(self, _w, cr):
        now = time.time()
        x0, y0, pw, ph = self._plot()
        w, h = self.get_allocated_width(), self.get_allocated_height()
        top = self.top or 1
        cr.select_font_face("Inter")
        cr.set_font_size(9.5)
        # recessive grid: three hairlines with labels on the right
        for frac in (0, 0.5, 1):
            gy = round(y0 + ph * (1 - frac)) + 0.5
            cr.set_source_rgba(1, 1, 1, 0.10 if frac else 0.22)
            cr.set_line_width(1)
            cr.move_to(x0, gy)
            cr.line_to(x0 + pw, gy)
            cr.stroke()
            label = f"{round(top * frac)}{'%' if self.kind == 'area' else ' W'}"
            cr.set_source_rgba(1, 1, 1, 0.5)
            cr.move_to(x0 + pw + 5, gy + 3.5)
            cr.show_text(label)
        # time labels at whole 6-hour marks
        lt = time.localtime(now)
        mark = now - (lt.tm_hour % 6) * 3600 - lt.tm_min * 60 - lt.tm_sec
        while mark > now - DAY:
            tx = self._x(mark, now)
            text = time.strftime("%H:%M", time.localtime(mark))
            ext = cr.text_extents(text)
            cr.set_source_rgba(1, 1, 1, 0.5)
            cr.move_to(min(max(tx - ext.width / 2, 0), x0 + pw - ext.width), h - 3)
            cr.show_text(text)
            cr.set_source_rgba(1, 1, 1, 0.06)
            cr.move_to(round(tx) + 0.5, y0)
            cr.line_to(round(tx) + 0.5, y0 + ph)
            cr.stroke()
            mark -= 6 * 3600
        if self.kind == "area":
            self._draw_area(cr, now, x0, y0, pw, ph, top)
        else:
            self._draw_bars(cr, now, x0, y0, pw, ph, top)
        return False

    def _draw_area(self, cr, now, x0, y0, pw, ph, top):
        pts = self.points
        if not pts:
            return
        xy = [(self._x(t, now), y0 + ph * (1 - v / top), c) for t, v, c in pts]
        # fill each stretch in its state's color (green while charging), then the 2px line on top
        for i in range(len(xy) - 1):
            (ax, ay, c), (bx, by, _c) = xy[i], xy[i + 1]
            if bx <= ax:
                continue
            col = GREEN if c else WHITE
            grad = cairo.LinearGradient(0, y0, 0, y0 + ph)
            grad.add_color_stop_rgba(0, *col, 0.42 if c else 0.30)
            grad.add_color_stop_rgba(1, *col, 0.04)
            cr.move_to(ax, y0 + ph)
            cr.line_to(ax, ay)
            cr.line_to(bx, by)
            cr.line_to(bx, y0 + ph)
            cr.close_path()
            cr.set_source(grad)
            cr.fill()
        cr.set_line_width(2)
        cr.set_line_join(1)  # round
        cr.set_line_cap(1)
        for i in range(len(xy) - 1):
            (ax, ay, c), (bx, by, _c) = xy[i], xy[i + 1]
            cr.move_to(ax, ay)
            cr.line_to(bx, by)
            cr.set_source_rgba(*(GREEN if c else WHITE), 1.0 if c else 0.9)
            cr.stroke()
        if self.hover is not None:
            hx = min(max(self.hover, x0), x0 + pw)
            t = now - DAY + (hx - x0) / pw * DAY
            v, c = self._value_at(t)
            if v is None:
                return
            hy = y0 + ph * (1 - v / top)
            cr.set_source_rgba(1, 1, 1, 0.35)
            cr.set_line_width(1)
            cr.move_to(round(hx) + 0.5, y0)
            cr.line_to(round(hx) + 0.5, y0 + ph)
            cr.stroke()
            # 8px marker with a 2px ring so it stays legible over the line
            cr.arc(hx, hy, 5, 0, 2 * math.pi)
            cr.set_source_rgba(0.13, 0.13, 0.16, 1)
            cr.fill()
            cr.arc(hx, hy, 4, 0, 2 * math.pi)
            cr.set_source_rgb(*(GREEN if c else WHITE))
            cr.fill()
            self.readout(f"{time.strftime('%H:%M', time.localtime(t))}  ·  {round(v)}%"
                         f"  ·  {'Charging' if c else 'Not charging'}")

    def _value_at(self, t):
        pts = self.points
        if not pts or t < pts[0][0]:
            return None, False
        for (ta, va, ca), (tb, vb, _cb) in zip(pts, pts[1:]):
            if ta <= t <= tb:
                k = (t - ta) / (tb - ta) if tb > ta else 0
                return va + (vb - va) * k, ca
        return pts[-1][1], pts[-1][2]

    def _draw_bars(self, cr, now, x0, y0, pw, ph, top):
        slot = pw / BINS
        bw = max(1.0, slot - 1)  # 1px surface gap between bars at this density
        hover_i = None
        if self.hover is not None:
            hover_i = int(min(max(self.hover - x0, 0), pw - 1) // slot)
        for i, (t, v, c) in enumerate(self.points):
            if v <= 0:
                continue
            bh = max(1.5, ph * v / top)
            bx, by = x0 + i * slot, y0 + ph - bh
            r = min(1.5, bw / 2, bh / 2)
            cr.new_sub_path()
            cr.arc(bx + bw - r, by + r, r, -math.pi / 2, 0)
            cr.line_to(bx + bw, y0 + ph)
            cr.line_to(bx, y0 + ph)
            cr.arc(bx + r, by + r, r, math.pi, 3 * math.pi / 2)
            cr.close_path()
            alpha = 1.0 if hover_i is None or hover_i == i else 0.45
            cr.set_source_rgba(*(GREEN if c else WHITE), alpha * (1.0 if c else 0.85))
            cr.fill()
        if hover_i is not None and hover_i < len(self.points):
            t, v, c = self.points[hover_i]
            self.readout(f"{time.strftime('%H:%M', time.localtime(t))}  ·  {v:.1f} W"
                         f"  ·  {'Charging' if c else 'Not charging'}")


class BatteryPanel(Overlay):
    def __init__(self, app):
        super().__init__(app, "macshell-battery", halign=Gtk.Align.END,
                         margins=(36, 8, 0, 0), keyboard=GtkLayerShell.KeyboardMode.ON_DEMAND)
        self.glow, self.stagger, self.corner_radius = True, True, 26
        glass(self.panel, "cc-panel")
        self.panel.set_size_request(340, -1)
        self.panel.set_spacing(10)

        head = Gtk.Box(spacing=8)
        head.set_margin_start(6)
        head.set_margin_end(6)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        title = Gtk.Label(label="Battery", xalign=0)
        title.get_style_context().add_class("nc-title")
        title.set_margin_start(0)
        self.status = Gtk.Label(xalign=0)
        self.status.get_style_context().add_class("cc-sub")
        left.pack_start(title, False, False, 0)
        left.pack_start(self.status, False, False, 0)
        head.pack_start(left, True, True, 0)
        self.pct = Gtk.Label(xalign=1)
        self.pct.get_style_context().add_class("bat-pct")
        head.pack_end(self.pct, False, False, 0)
        self.panel.pack_start(head, False, False, 0)

        self.level_tile, self.level, self.level_sub = self._chart_tile("Battery Level", "area")
        legend = Gtk.Box(spacing=12)
        for col, name in ((GREEN, "Charging"), (WHITE, "Not charging")):
            dot = Gtk.DrawingArea()
            dot.set_size_request(8, 8)
            dot.set_valign(Gtk.Align.CENTER)
            dot.connect("draw", lambda _w, cr, c=col: (cr.arc(4, 4, 4, 0, 2 * math.pi), cr.set_source_rgb(*c),
                                                      cr.fill()) and False)
            item = Gtk.Box(spacing=5)
            item.pack_start(dot, False, False, 0)
            lbl = Gtk.Label(label=name)
            lbl.get_style_context().add_class("bat-legend")
            item.pack_start(lbl, False, False, 0)
            legend.pack_start(item, False, False, 0)
        self.level_tile.pack_start(legend, False, False, 0)
        self.panel.pack_start(self.level_tile, False, False, 0)
        self.power_tile, self.power, self.power_sub = self._chart_tile("Power", "bars")
        self.panel.pack_start(self.power_tile, False, False, 0)

        stats = glass(Gtk.Grid(column_spacing=12, row_spacing=6, column_homogeneous=True), "cc-tile")
        self.stat_labels = {}
        names = ["Condition", "Maximum Capacity", "Cycle Count", "Energy", "Power Draw", "Voltage",
                 "Charge Limit", "Technology"]
        for i, name in enumerate(names):
            cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            k = Gtk.Label(label=name, xalign=0)
            k.get_style_context().add_class("cc-sub")
            v = Gtk.Label(xalign=0)
            v.get_style_context().add_class("bat-value")
            cell.pack_start(k, False, False, 0)
            cell.pack_start(v, False, False, 0)
            stats.attach(cell, i % 2, i // 2, 1, 1)
            self.stat_labels[name] = v
        self.panel.pack_start(stats, False, False, 0)

        more = flat_button("cc-seg", label="Battery Settings…")
        more.connect("clicked", lambda *_: (self.close_panel(), run("~/.local/bin/macshell settings battery")))
        self.panel.pack_start(more, False, False, 0)
        self.hover_targets = [self.level_tile, self.power_tile, stats]
        self._live = 0

    def _chart_tile(self, title, kind):
        tile = glass(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8), "cc-tile")
        row = Gtk.Box()
        t = Gtk.Label(label=title, xalign=0)
        t.get_style_context().add_class("cc-title")
        sub = Gtk.Label(label="Last 24 Hours", xalign=1)
        sub.get_style_context().add_class("cc-sub")
        row.pack_start(t, True, True, 0)
        row.pack_end(sub, False, False, 0)
        tile.pack_start(row, False, False, 0)

        def readout(text=None):
            sub.set_text(text or "Last 24 Hours")
        chart = Chart(kind, readout)
        tile.pack_start(chart, False, False, 0)
        return tile, chart, sub

    def on_show(self):
        self.refresh()
        if not self._live:
            self._live = GLib.timeout_add_seconds(2, self._tick)

    def _tick(self):
        if not self.get_visible():
            self._live = 0
            return False
        self.refresh()
        return True

    def refresh(self):
        snap = snapshot()
        self.pct.set_text(f"{snap['shown']}%")
        self.status.set_text(f"{snap['line']}  ·  {snap['source']}")
        self.level.set_points(snap["level"], 100)
        self.power.set_points(snap["power"], snap["power_top"])
        for name, value in snap["stats"]:
            self.stat_labels[name].set_text(value)
