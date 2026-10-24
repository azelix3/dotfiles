#!/usr/bin/env python3
"""System Settings for the macOS-style sway desktop.

    settings.py [pane]     open (or focus) System Settings, optionally on a pane id (e.g. wallpaper)
"""
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import prefs  # noqa: E402

HERE = prefs.HERE
HOME = prefs.HOME
APP_ID = "dev.macshell.Settings"
FACE = os.path.join(HOME, ".face")
USER_WALLPAPERS = os.path.join(HOME, "Pictures", "Wallpapers")

CSS = b"""
.sidebar { background-color: rgba(255, 255, 255, 0.035); border-right: 1px solid rgba(255, 255, 255, 0.07); }
.sidebar list, .sidebar row { background: transparent; }
.sidebar row { padding: 4px 8px; border-radius: 7px; margin: 0 8px; }
.sidebar row:selected { background-color: #0a84ff; }
.sidebar .search { margin: 10px 10px 6px 10px; border-radius: 8px; min-height: 28px; }
.sidebar .user-card { padding: 10px 14px 12px 14px; }
.user-name { font-weight: 600; font-size: 13px; }
.user-sub { font-size: 11px; opacity: 0.6; }
.tile { border-radius: 6px; min-width: 22px; min-height: 22px; color: #ffffff; }
.tile image { color: #ffffff; }
.tile-blue { background-color: #0a84ff; } .tile-green { background-color: #30d158; }
.tile-red { background-color: #ff453a; } .tile-orange { background-color: #ff9f0a; }
.tile-purple { background-color: #bf5af2; } .tile-gray { background-color: #8e8e93; }
.tile-teal { background-color: #40c8e0; } .tile-indigo { background-color: #5e5ce6; }
.tile-pink { background-color: #ff375f; } .tile-yellow { background-color: #ffd60a; }
.pane-title { font-size: 20px; font-weight: 700; margin-bottom: 4px; }
.group { background-color: rgba(255, 255, 255, 0.05); border: 1px solid rgba(255, 255, 255, 0.07); border-radius: 10px; }
.group-title { font-weight: 600; font-size: 12px; opacity: 0.65; margin: 10px 4px 4px 4px; }
.row { padding: 9px 12px; border-top: 1px solid rgba(255, 255, 255, 0.06); min-height: 26px; }
.row.first { border-top: none; }
.row-sub { font-size: 11.5px; opacity: 0.6; }
.hint { font-size: 11.5px; opacity: 0.6; margin: 4px 4px 0 4px; }
.wall-thumb { border-radius: 8px; border: 2px solid transparent; padding: 0; background: none; }
.wall-thumb.selected { border-color: #0a84ff; }
.pill-btn { border-radius: 99px; padding: 3px 14px; }
.accent-btn { background-image: none; background-color: #0a84ff; color: #ffffff; border-color: #0a84ff; }
.danger { color: #ff6b61; }
.storage-bar trough { min-height: 10px; border-radius: 99px; }
.accent-dot { min-width: 18px; min-height: 18px; border-radius: 99px; padding: 0; margin: 0 2px;
              border: 2px solid transparent; box-shadow: inset 0 0 0 1px rgba(0, 0, 0, 0.25); }
.accent-dot.selected { border-color: rgba(255, 255, 255, 0.9); }
.dot-blue { background: rgb(10, 132, 255); } .dot-purple { background: #bf5af2; } .dot-pink { background: #ff375f; }
.dot-red { background: #ff453a; } .dot-orange { background: #ff9f0a; } .dot-yellow { background: #ffd60a; }
.dot-green { background: #30d158; } .dot-graphite { background: #8e8e93; }
.login-icon { margin-right: 2px; }
.storage-bar progress { min-height: 10px; border-radius: 99px; background-color: #0a84ff; }
"""


def out(cmd, timeout=5):
    try:
        return subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, timeout=timeout).stdout.strip()
    except (subprocess.TimeoutExpired, OSError):
        return ""


def run(cmd):
    subprocess.Popen(["sh", "-c", cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def bg(fn, then):
    threading.Thread(target=lambda: GLib.idle_add(then, fn()), daemon=True).start()


def lbl(text, cls=None, xalign=0, wrap=False, markup=False):
    w = Gtk.Label(xalign=xalign)
    (w.set_markup if markup else w.set_text)(text)
    if wrap:
        w.set_line_wrap(True)
        w.set_max_width_chars(60)
    if cls:
        for c in cls.split():
            w.get_style_context().add_class(c)
    return w


def icon(name, size=16):
    img = Gtk.Image.new_from_icon_name(name, Gtk.IconSize.BUTTON)
    img.set_pixel_size(size)
    return img


class Group(Gtk.Box):
    """macOS grouped list: a rounded box of rows (title [+ subtitle] on the left, control on the right)."""

    def __init__(self, title=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        if title:
            self.outer.pack_start(lbl(title, "group-title"), False, False, 0)
        self.get_style_context().add_class("group")
        self.outer.pack_start(self, False, False, 0)
        self.count = 0

    def row(self, title, control=None, subtitle=None, prefix=None):
        r = Gtk.Box(spacing=10)
        r.get_style_context().add_class("row")
        if self.count == 0:
            r.get_style_context().add_class("first")
        self.count += 1
        if prefix:
            r.pack_start(prefix, False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        text.set_valign(Gtk.Align.CENTER)
        text.pack_start(lbl(title), False, False, 0)
        if subtitle:
            text.pack_start(lbl(subtitle, "row-sub", wrap=True), False, False, 0)
        r.pack_start(text, True, True, 0)
        if control is not None:
            control.set_valign(Gtk.Align.CENTER)
            r.pack_end(control, False, False, 0)
        self.pack_start(r, False, False, 0)
        return r

    def widget(self, w):
        r = Gtk.Box()
        r.get_style_context().add_class("row")
        if self.count == 0:
            r.get_style_context().add_class("first")
        self.count += 1
        r.pack_start(w, True, True, 0)
        self.pack_start(r, False, False, 0)
        return r


def switch(active, on_change):
    s = Gtk.Switch(active=active)
    s.connect("notify::active", lambda w, _p: on_change(w.get_active()))
    return s


class TrackPointTester(Gtk.Box):
    """Live view of the TrackPoint switcher: a dot that follows the push, a ring at the push needed,
    and four arrows that light up blue each time focus would move (read from the service's state file)."""

    STATE = "/run/macshell/trackpoint-state.json"
    ARROWS = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.area = Gtk.DrawingArea()
        self.area.set_size_request(-1, 170)
        self.area.connect("draw", self._draw)
        self.pack_start(self.area, False, False, 0)
        self.caption = lbl("Push the TrackPoint to try it · Shift moves the window · Ctrl resizes it",
                           "row-sub", xalign=0.5)
        self.pack_start(self.caption, False, False, 0)
        self.state, self.seq, self.flash = {}, None, {}
        self._poll = 0
        self.connect("map", lambda *_: self._start())

    def _start(self):
        if not self._poll:
            self._poll = GLib.timeout_add(33, self._read)

    def _read(self):
        if not self.get_mapped():
            self._poll = 0
            return False
        try:
            with open(self.STATE) as f:
                st = json.load(f)
        except (OSError, ValueError):
            self.caption.set_text("The TrackPoint service isn't running")
            return True
        if self.seq is not None and st.get("seq") != self.seq and st.get("dir"):
            self.flash[st["dir"]] = (time.monotonic(), st.get("action", "focus"))
            arrow = {"up": "↑", "down": "↓", "left": "←", "right": "→"}[st["dir"]]
            what = {"move": f"Window moves {st['dir']}  (Shift)",
                    "resize": ("Window gets " + {"right": "wider", "left": "narrower", "down": "taller",
                                                  "up": "shorter"}[st["dir"]] + "  (Ctrl)")}.get(
                st.get("action"), f"Focus moves {st['dir']}")
            self.caption.set_text(f"{arrow}  {what}")
        self.seq = st.get("seq")
        self.state = st
        self.area.queue_draw()
        return True

    def _draw(self, w, cr):
        width, height = w.get_allocated_width(), w.get_allocated_height()
        cx, cy, r = width / 2, height / 2, 52
        now = time.monotonic()
        # pad
        cr.arc(cx, cy, r, 0, 2 * math.pi)
        cr.set_source_rgba(1, 1, 1, 0.07)
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, 0.16)
        cr.set_line_width(1)
        cr.stroke()
        # ring: how far a push has to go
        ring = r * 0.72
        cr.set_dash([3, 4])
        cr.arc(cx, cy, ring, 0, 2 * math.pi)
        cr.set_source_rgba(1, 1, 1, 0.28)
        cr.stroke()
        cr.set_dash([])
        # arrows, lit for half a second after each step: blue = focus, orange = move, green = resize
        colors = {"focus": (0.04, 0.52, 1.0), "move": (1.0, 0.62, 0.04), "resize": (0.19, 0.82, 0.35)}
        for name, (dx, dy) in self.ARROWS.items():
            when, action = self.flash.get(name, (-9, "focus"))
            lit = max(0.0, 1 - (now - when) / 0.5)
            col = colors.get(action, colors["focus"])
            ax, ay = cx + dx * (r + 16), cy + dy * (r + 16)
            px, py = -dy, dx  # perpendicular
            cr.move_to(ax + dx * 7, ay + dy * 7)
            cr.line_to(ax - dx * 3 + px * 8, ay - dy * 3 + py * 8)
            cr.line_to(ax - dx * 3 - px * 8, ay - dy * 3 - py * 8)
            cr.close_path()
            cr.set_source_rgba(*(c * lit + 1.0 * (1 - lit) for c in col), 0.35 + 0.65 * lit)
            cr.fill()
        # the push itself
        push = max(1, self.state.get("push", 50))
        x, y = self.state.get("x", 0) / push * ring, self.state.get("y", 0) / push * ring
        d = math.hypot(x, y)
        if d > r - 8:
            x, y = x / d * (r - 8), y / d * (r - 8)
        cr.arc(cx + x, cy + y, 8, 0, 2 * math.pi)
        cr.set_source_rgb(0.04, 0.52, 1.0) if d >= ring - 0.5 else cr.set_source_rgba(1, 1, 1, 0.9)
        cr.fill()
        return False


def scale(lo, hi, step, value, on_change, width=220, marks=None, fmt=None):
    s = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, step)
    s.set_value(value)
    s.set_size_request(width, -1)
    s.set_draw_value(fmt is not None)
    if fmt:
        s.connect("format-value", lambda _s, v: fmt(v))
        s.set_value_pos(Gtk.PositionType.RIGHT)
    for v, text in (marks or []):
        s.add_mark(v, Gtk.PositionType.BOTTOM, text)
    pending = [0]

    def changed(w):
        if pending[0]:
            GLib.source_remove(pending[0])

        def fire():
            pending[0] = 0
            on_change(w.get_value())
            return False
        pending[0] = GLib.timeout_add(150, fire)
    s.connect("value-changed", changed)
    return s


def combo(options, current, on_change):
    """options: list of (id, label)."""
    c = Gtk.ComboBoxText()
    for oid, text in options:
        c.append(str(oid), text)
    c.set_active_id(str(current))
    c.connect("changed", lambda w: w.get_active_id() is not None and on_change(w.get_active_id()))
    return c


def button(text, on_click, cls="pill-btn"):
    b = Gtk.Button(label=text)
    for c in cls.split():
        b.get_style_context().add_class(c)
    b.connect("clicked", lambda *_: on_click())
    return b


# =========================================================================== panes

class Panes:
    """Each pane_* method returns a widget; `self.app` gives access to prefs + helpers."""

    def __init__(self, win):
        self.win = win
        self.s = prefs.load()

    def set(self, **changes):
        changed = {k for k, v in changes.items() if self.s.get(k) != v}
        self.s.update(changes)
        prefs.save(self.s)
        prefs.write_sway_include(self.s)
        prefs.apply_live(self.s, changed)

    def page(self, title):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(18)
        box.set_margin_bottom(24)
        box.set_margin_start(24)
        box.set_margin_end(24)
        box.pack_start(lbl(title, "pane-title"), False, False, 0)
        return box

    def add(self, page, group):
        page.pack_start(group.outer, False, False, 4)

    # ------------------------------------------------------------------ Wi-Fi

    def pane_wifi(self):
        page = self.page("Wi-Fi")
        g = Group()
        enabled = out("nmcli radio wifi") == "enabled"
        g.row("Wi-Fi", switch(enabled, lambda on: (run(f"nmcli radio wifi {'on' if on else 'off'}"),
                                                    GLib.timeout_add(1500, self.win.refresh))),
              prefix=self.win.tile("network-wireless-symbolic", "blue"))
        self.add(page, g)
        known = Group("Known Networks")
        nets = Group("Other Networks")
        self.add(page, nets)
        self.add(page, known)
        spinner = Gtk.Spinner(active=True)
        nets.widget(spinner)

        def read():
            return (out("nmcli -t -f IN-USE,SSID,SIGNAL,SECURITY dev wifi list --rescan auto", timeout=10),
                    out("nmcli -t -f NAME,TYPE con show"))

        def fill(data):
            listing, saved = data
            for c in nets.get_children():
                nets.remove(c)
            nets.count = 0
            saved_wifi = [l.rsplit(":", 1)[0] for l in saved.splitlines() if l.endswith(":802-11-wireless")]
            seen = set()
            for line in listing.splitlines():
                parts = re.split(r"(?<!\\):", line)
                if len(parts) < 4 or not parts[1] or parts[1] in seen:
                    continue
                ssid = parts[1].replace("\\:", ":")
                seen.add(ssid)
                in_use, strength, secure = parts[0] == "*", int(parts[2] or 0), parts[3] not in ("", "--")
                level = "excellent" if strength > 75 else "good" if strength > 50 else "ok" if strength > 25 else "weak"
                if in_use:
                    ctl = button("Disconnect", lambda s=ssid: (run(f"nmcli con down id {GLib.shell_quote(s)}"),
                                                                GLib.timeout_add(1500, self.win.refresh)))
                elif ssid in saved_wifi:
                    ctl = button("Connect", lambda s=ssid: (run(f"nmcli con up id {GLib.shell_quote(s)}"),
                                                             GLib.timeout_add(3000, self.win.refresh)))
                else:
                    ctl = button("Connect", lambda s=ssid, sec=secure: self.join_wifi(s, sec))
                nets.row(ssid + ("  ✓" if in_use else ""), ctl, "Secured" if secure else "Open",
                         prefix=icon(f"network-wireless-signal-{level}-symbolic"))
            if not seen:
                nets.widget(lbl("Wi-Fi is off" if not enabled else "No networks found", "row-sub"))
            for name in saved_wifi:
                known.row(name, button("Forget", lambda n=name: (run(f"nmcli con delete id {GLib.shell_quote(n)}"),
                                                                 GLib.timeout_add(800, self.win.refresh)),
                                       "pill-btn danger"))
            if not saved_wifi:
                known.widget(lbl("No saved networks", "row-sub"))
            page.show_all()
            return False
        bg(read, fill)
        page.pack_start(lbl("Ethernet and VPN connections are managed in Advanced Network Configuration.", "hint", wrap=True),
                        False, False, 0)
        adv = button("Advanced…", lambda: run("nm-connection-editor"))
        adv.set_halign(Gtk.Align.END)
        page.pack_start(adv, False, False, 0)
        return page

    def join_wifi(self, ssid, secure):
        if not secure:
            run(f"nmcli dev wifi connect {GLib.shell_quote(ssid)}")
            GLib.timeout_add(3000, self.win.refresh)
            return
        dialog = Gtk.Dialog(title=f"Join “{ssid}”", transient_for=self.win, modal=True)
        dialog.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Join", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)
        box = dialog.get_content_area()
        box.set_spacing(8)
        box.set_margin_start(16)
        box.set_margin_end(16)
        box.set_margin_top(12)
        box.pack_start(lbl(f"Enter the password for “{ssid}”."), False, False, 0)
        entry = Gtk.Entry(visibility=False, activates_default=True)
        box.pack_start(entry, False, False, 0)
        dialog.show_all()
        if dialog.run() == Gtk.ResponseType.OK and entry.get_text():
            pw = entry.get_text()

            def connect():
                r = subprocess.run(["nmcli", "dev", "wifi", "connect", ssid, "password", pw],
                                   capture_output=True, text=True, timeout=45)
                return r.returncode == 0, (r.stderr or r.stdout).strip()

            def done(res):
                ok, msg = res
                if not ok:
                    self.win.message("Couldn't join the network", msg)
                self.win.refresh()
                return False
            bg(connect, done)
        dialog.destroy()

    # ------------------------------------------------------------------ Bluetooth

    def pane_bluetooth(self):
        page = self.page("Bluetooth")
        g = Group()
        info = out("timeout 3 bluetoothctl show", timeout=4)
        powered = "Powered: yes" in info
        g.row("Bluetooth", switch(powered, lambda on: (run(f"bluetoothctl power {'on' if on else 'off'}"),
                                                        GLib.timeout_add(1200, self.win.refresh))),
              "This computer is discoverable while Bluetooth Settings is open." if powered else None,
              prefix=self.win.tile("bluetooth-active-symbolic", "blue"))
        self.add(page, g)
        if not powered:
            return page
        mine = Group("My Devices")
        nearby = Group("Nearby Devices")
        self.add(page, mine)
        self.add(page, nearby)
        paired = []
        connected = {l.split(" ", 2)[1] for l in out("timeout 3 bluetoothctl devices Connected", 4).splitlines()
                     if l.startswith("Device ")}
        for l in out("timeout 3 bluetoothctl devices Paired", 4).splitlines():
            if l.startswith("Device ") and l.count(" ") >= 2:
                _, mac, name = l.split(" ", 2)
                paired.append(mac)
                is_on = mac in connected
                actions = Gtk.Box(spacing=6)
                actions.pack_start(button("Disconnect" if is_on else "Connect", lambda m=mac, c=is_on: (
                    run(f"bluetoothctl {'disconnect' if c else 'connect'} {m}"), GLib.timeout_add(3500, self.win.refresh))),
                    False, False, 0)
                actions.pack_start(button("Remove", lambda m=mac: (run(f"bluetoothctl remove {m}"),
                                                                   GLib.timeout_add(1200, self.win.refresh)),
                                          "pill-btn danger"), False, False, 0)
                mine.row(name, actions, "Connected" if is_on else "Not Connected", prefix=icon("bluetooth-symbolic"))
        if not paired:
            mine.widget(lbl("No devices", "row-sub"))
        nearby.widget(Gtk.Spinner(active=True))

        def scan():
            # discoverable + scan for a few seconds, then list unpaired devices
            out("bluetoothctl discoverable on; timeout 8 bluetoothctl --timeout 7 scan on", timeout=10)
            found = []
            for l in out("timeout 3 bluetoothctl devices", 4).splitlines():
                if l.startswith("Device ") and l.count(" ") >= 2:
                    _, mac, name = l.split(" ", 2)
                    if mac not in paired and name.replace("-", ":") != mac:
                        found.append((mac, name))
            return found

        def fill(found):
            for c in nearby.get_children():
                nearby.remove(c)
            nearby.count = 0
            for mac, name in found:
                nearby.row(name, button("Connect", lambda m=mac: self.pair(m)), mac, prefix=icon("bluetooth-symbolic"))
            if not found:
                nearby.widget(lbl("No devices found. Make sure the device is in pairing mode.", "row-sub", wrap=True))
            page.show_all()
            return False
        bg(scan, fill)
        return page

    def pair(self, mac):
        def work():
            r = out(f"timeout 25 bluetoothctl pair {mac}; bluetoothctl trust {mac}; timeout 15 bluetoothctl connect {mac}", 45)
            return "Connection successful" in r or "Pairing successful" in r, r

        def done(res):
            ok, msg = res
            if not ok:
                self.win.message("Couldn't connect", msg.strip().splitlines()[-1] if msg.strip() else "No response")
            self.win.refresh()
            return False
        bg(work, done)

    # ------------------------------------------------------------------ Sound

    def pane_sound(self):
        page = self.page("Sound")

        def devices(kind):
            items, current = [], out(f"pactl get-default-{kind}")
            name = None
            for line in out(f"pactl list {kind}s").splitlines():
                line = line.strip()
                if line.startswith("Name:"):
                    name = line.split(":", 1)[1].strip()
                elif line.startswith("Description:") and name and not name.endswith(".monitor"):
                    items.append((name, line.split(":", 1)[1].strip()))
            return items, current

        for kind, title, verb in (("sink", "Output", "Output volume"), ("source", "Input", "Input volume")):
            items, current = devices(kind)
            g = Group(title)
            if not items:
                g.widget(lbl("No devices", "row-sub"))
                self.add(page, g)
                continue
            g.row(f"Play sound through" if kind == "sink" else "Use this microphone",
                  combo(items, current, lambda n, k=kind: (run(f"pactl set-default-{k} {GLib.shell_quote(n)}"),
                                                         GLib.timeout_add(400, self.win.refresh))))
            vol = re.search(r"(\d+)%", out(f"pactl get-{kind}-volume @DEFAULT_{kind.upper()}@"))
            muted = "yes" in out(f"pactl get-{kind}-mute @DEFAULT_{kind.upper()}@")
            g.row(verb, scale(0, 100, 1, int(vol.group(1)) if vol else 50,
                              lambda v, k=kind: run(f"pactl set-{k}-volume @DEFAULT_{k.upper()}@ {int(v)}%")))
            g.row("Mute", switch(muted, lambda on, k=kind: run(f"pactl set-{k}-mute @DEFAULT_{k.upper()}@ {int(on)}")))
            self.add(page, g)
        fx = Group("Sound Effects")
        fx.row("Play feedback when volume is changed", switch(self.s["volume_feedback"],
                                                              lambda on: self.set(volume_feedback=on)))
        self.add(page, fx)
        page.pack_start(button("Advanced Sound Settings…", lambda: run("pavucontrol")), False, False, 6)
        return page

    # ------------------------------------------------------------------ Displays

    def pane_displays(self):
        page = self.page("Displays")
        g = Group("Built-in Display")
        g.row("Scaling", combo([(v, f"{int(v * 100)}%" + ("  (default)" if v == 1.25 else ""))
                                for v in (1.0, 1.25, 1.5, 1.75, 2.0)],
                               self.s["scale"], lambda v: self.set(scale=float(v))),
              "Larger text and controls take more of the screen")
        cur, mx = out("brightnessctl g"), out("brightnessctl m")
        if cur.isdigit() and mx.isdigit() and int(mx):
            g.row("Brightness", scale(1, 100, 1, round(int(cur) * 100 / int(mx)),
                                      lambda v: run(f"brightnessctl -q set {int(v)}%")))
        self.add(page, g)
        n = Group("Night Shift")
        available = bool(shutil.which("wlsunset"))
        n.row("Night Shift", switch(self.s["night_shift"], lambda on: self.set(night_shift=on)),
              "Shifts colours to the warmer end of the spectrum after dark" if available
              else "Install wlsunset (in daily-driver-setup.sh) to use Night Shift")
        times = [f"{h:02d}:00" for h in range(24)]
        loc = prefs.timezone_location()
        modes = [("custom", "Custom"), ("always", "Always On (no schedule)")]
        if loc:
            modes.insert(1, ("sun", "Sunset to Sunrise"))
        timed = []

        def set_mode(m):
            self.set(night_shift_mode=m)
            for r in timed:
                r.set_visible(m == "custom")
        n.row("Schedule", combo(modes, self.s["night_shift_mode"], set_mode),
              f"Sunset to Sunrise follows the sun at your time zone ({loc[0]}°, {loc[1]}°)" if loc else None)
        timed.append(n.row("From", combo([(t, t) for t in times], self.s["night_shift_from"],
                                         lambda t: self.set(night_shift_from=t))))
        timed.append(n.row("To", combo([(t, t) for t in times], self.s["night_shift_to"],
                                       lambda t: self.set(night_shift_to=t))))
        for r in timed:
            r.show_all()
            r.set_no_show_all(True)
            r.set_visible(self.s["night_shift_mode"] == "custom")
        n.row("Colour temperature", scale(2500, 6000, 100, self.s["night_shift_temp"],
                                          lambda v: self.set(night_shift_temp=int(v)),
                                          marks=[(2500, "Warmer"), (6000, "Less warm")]))
        self.add(page, n)
        return page

    # ------------------------------------------------------------------ Appearance

    def pane_appearance(self):
        page = self.page("Appearance")
        g = Group()
        dark = "dark" in out("gsettings get org.gnome.desktop.interface color-scheme")

        def set_mode(mode):
            d = mode == "dark"
            run(f"gsettings set org.gnome.desktop.interface color-scheme {'prefer-dark' if d else 'default'}; "
                f"gsettings set org.gnome.desktop.interface gtk-theme {'WhiteSur-Dark' if d else 'WhiteSur-Light'}")
        g.row("Appearance", combo([("light", "Light"), ("dark", "Dark")], "dark" if dark else "light", set_mode),
              "Apps follow this. The menu bar, taskbar and panels stay dark glass.")
        sizes = [("0.9", "Smaller"), ("1.0", "Default"), ("1.1", "Larger"), ("1.25", "Largest")]
        factor = float(out("gsettings get org.gnome.desktop.interface text-scaling-factor") or "1.0")
        nearest = min(sizes, key=lambda o: abs(float(o[0]) - factor))[0]
        g.row("Text size", combo(sizes, nearest,
                                 lambda f: run(f"gsettings set org.gnome.desktop.interface text-scaling-factor {f}")))
        g.row("Reduce transparency", switch(self.s["reduce_transparency"], lambda on: (
            self.set(reduce_transparency=on), run(f"{prefs.MACSHELL} restart"))),
            "Use solid panels instead of frosted glass")
        dots = Gtk.Box(spacing=2)
        for key in prefs.ACCENTS:
            b = Gtk.Button()
            b.set_relief(Gtk.ReliefStyle.NONE)
            b.set_tooltip_text(key.title())
            for c in ("accent-dot", f"dot-{key}") + (("selected",) if key == self.s["accent"] else ()):
                b.get_style_context().add_class(c)
            b.connect("clicked", lambda _b, k=key: self.set_accent(k))
            dots.pack_start(b, False, False, 0)
        g.row("Accent colour", dots, "Switches, sliders and highlights in the shell and System Settings")
        self.add(page, g)

        t = Group("Themes")
        t.row("Icons", combo([(n, n) for n in self._themes("icons")], self.s["icon_theme"],
                             lambda v: self.set(icon_theme=v)))
        t.row("Pointer", combo([(n, n) for n in self._themes("cursors")], self.s["cursor_theme"],
                               lambda v: self.set(cursor_theme=v)))
        t.row("Pointer size", combo([(n, label) for n, label in ((24, "Default"), (32, "Large"), (40, "Larger"),
                                                                 (48, "Largest"))],
                                    self.s["cursor_size"], lambda v: self.set(cursor_size=int(v))),
              "New windows pick up pointer changes")
        self.add(page, t)

        f = Group("Fonts")
        f.row("Interface font", self._font_button("font"))
        f.row("Monospace font", self._font_button("mono_font", mono=True), "Terminals and code editors")
        self.add(page, f)
        return page

    def set_accent(self, key):
        self.set(accent=key)
        self.win.get_application().load_css()
        run(f"{prefs.MACSHELL} restart")
        self.win.refresh()

    @staticmethod
    def _themes(kind):
        """Installed icon themes (kind="icons") or pointer themes (kind="cursors")."""
        found = set()
        for base in (os.path.join(HOME, ".icons"), os.path.join(HOME, ".local", "share", "icons"), "/usr/share/icons"):
            try:
                names = os.listdir(base)
            except OSError:
                continue
            for n in names:
                d = os.path.join(base, n)
                if kind == "cursors" and os.path.isdir(os.path.join(d, "cursors")):
                    found.add(n)
                elif kind == "icons" and os.path.exists(os.path.join(d, "index.theme")) and n not in ("default", "hicolor", "locolor") \
                        and "Directories=" in open(os.path.join(d, "index.theme"), errors="ignore").read():
                    found.add(n)
        return sorted(found, key=str.lower)

    def _font_button(self, key, mono=False):
        b = Gtk.FontButton(font=self.s[key])
        b.set_use_font(True)
        b.set_show_style(False)
        if mono:
            b.set_filter_func(lambda family, _face, *_: family.is_monospace())
        b.connect("font-set", lambda w: self.set(**{key: w.get_font()}))
        return b

    # ------------------------------------------------------------------ Wallpaper

    def pane_wallpaper(self):
        page = self.page("Wallpaper")
        current = self.s["wallpaper"]
        preview = Gtk.Image()
        try:
            preview.set_from_pixbuf(GdkPixbuf.Pixbuf.new_from_file_at_scale(current, 420, 262, True))
        except GLib.Error:
            pass
        preview.set_halign(Gtk.Align.START)
        page.pack_start(preview, False, False, 6)

        def grid(title, paths):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            box.pack_start(lbl(title, "group-title"), False, False, 0)
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_max_children_per_line(4)
            flow.set_column_spacing(10)
            flow.set_row_spacing(10)
            for p in paths:
                b = Gtk.Button()
                b.set_relief(Gtk.ReliefStyle.NONE)
                b.get_style_context().add_class("wall-thumb")
                if p == current:
                    b.get_style_context().add_class("selected")
                try:
                    b.add(Gtk.Image.new_from_pixbuf(GdkPixbuf.Pixbuf.new_from_file_at_scale(p, 150, 94, False)))
                except GLib.Error:
                    continue
                b.set_tooltip_text(os.path.splitext(os.path.basename(p))[0].replace("-", " ").title())
                b.connect("clicked", lambda _b, path=p: self.set_wallpaper(path))
                flow.add(b)
            box.pack_start(flow, False, False, 0)
            return box

        builtin = sorted(os.path.join(prefs.WALLPAPERS, f) for f in os.listdir(prefs.WALLPAPERS) if f.endswith(".svg"))
        page.pack_start(grid("Dynamic Wallpapers", builtin), False, False, 0)
        os.makedirs(USER_WALLPAPERS, exist_ok=True)
        mine = sorted(os.path.join(USER_WALLPAPERS, f) for f in os.listdir(USER_WALLPAPERS)
                      if f.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".svg")))
        if mine:
            page.pack_start(grid("Your Pictures", mine), False, False, 0)
        add = button("Add Photo…", self.add_wallpaper)
        add.set_halign(Gtk.Align.START)
        page.pack_start(add, False, False, 4)
        page.pack_start(lbl("Photos you add are copied to Pictures › Wallpapers.", "hint"), False, False, 0)
        return page

    def set_wallpaper(self, path):
        self.set(wallpaper=path)
        bg(lambda: prefs.render_lock_background(path), lambda _r: False)
        self.win.refresh()

    def add_wallpaper(self):
        chooser = Gtk.FileChooserNative.new("Choose a Picture", self.win, Gtk.FileChooserAction.OPEN, "Choose", "Cancel")
        f = Gtk.FileFilter()
        f.set_name("Images")
        for m in ("image/png", "image/jpeg", "image/webp", "image/svg+xml"):
            f.add_mime_type(m)
        chooser.add_filter(f)
        if chooser.run() == Gtk.ResponseType.ACCEPT:
            src = chooser.get_filename()
            os.makedirs(USER_WALLPAPERS, exist_ok=True)
            dst = os.path.join(USER_WALLPAPERS, os.path.basename(src))
            if os.path.abspath(src) != os.path.abspath(dst):
                shutil.copy2(src, dst)
            self.set_wallpaper(dst)

    # ------------------------------------------------------------------ Taskbar & Menu Bar

    def pane_taskbar(self):
        page = self.page("Taskbar & Menu Bar")
        import json
        dock_cfg = os.path.join(HERE, "dock.json")
        try:
            dock = json.load(open(dock_cfg))
        except (OSError, ValueError):
            dock = {}

        def set_icon_size(v):
            dock["icon_size"] = int(v)
            json.dump(dock, open(dock_cfg, "w"), indent=2)
            run(f"{prefs.MACSHELL} restart")
        g = Group("Taskbar")
        g.row("Icon size", scale(22, 40, 2, dock.get("icon_size", 28), set_icon_size,
                                 marks=[(22, "Small"), (40, "Large")]))
        g.row("Pinned apps", None, "Right-click an app in the taskbar and choose Pin or Unpin.")
        self.add(page, g)
        m = Group("Menu Bar")
        m.row("Use 24-hour time", switch(self.s["clock_24h"], self.set_clock_24h))
        self.add(page, m)
        return page

    def set_clock_24h(self, on):
        self.set(clock_24h=on)
        path = os.path.join(HOME, ".config", "waybar", "config")
        text = open(path).read()
        fmt = "{:%a %b %e  %H:%M}" if on else "{:%a %b %e  %I:%M %p}"
        text = re.sub(r'("clock":\s*\{\s*"format":\s*)"[^"]*"', lambda m: m.group(1) + '"' + fmt + '"', text)
        open(path, "w").write(text)
        run("pkill -SIGUSR2 -x waybar")

    # ------------------------------------------------------------------ Lock Screen & Touch ID

    def pane_lock(self):
        page = self.page("Lock Screen & Touch ID")
        opts = [(1, "1 minute"), (2, "2 minutes"), (5, "5 minutes"), (10, "10 minutes"), (15, "15 minutes"),
                (30, "30 minutes"), (60, "1 hour"), (0, "Never")]
        g = Group("Lock Screen")
        g.row("Lock when inactive for", combo(opts, self.s["lock_after_min"], lambda v: self.set(lock_after_min=int(v))))
        g.row("Turn display off when inactive for", combo(opts, self.s["screen_off_after_min"],
                                                          lambda v: self.set(screen_off_after_min=int(v))))
        g.row("Lock now", button("Lock Screen", lambda: run(f"{prefs.MACSHELL} lock")), "Super+Shift+X")
        self.add(page, g)
        t = Group("Touch ID (fingerprint)")
        listing = out("fprintd-list $(id -un)")
        if "Device at" not in listing and "Using device" not in listing:
            t.widget(lbl("No fingerprint reader found (or fprintd is not installed).", "row-sub", wrap=True))
        else:
            fingers = re.findall(r"#\d+: (\S+)", listing)
            for f in fingers:
                t.row(self.FINGERS.get(f, f), button("Remove", lambda f=f: self.remove_finger(f), "pill-btn danger"),
                      "Unlocks the lock screen and sudo", prefix=icon("auth-fingerprint-symbolic", 18))
            if not fingers:
                t.widget(lbl("No fingerprints added yet.", "row-sub"))
            free = [f for f in self.FINGERS if f not in fingers]
            if free:
                add = button("Add Fingerprint…", lambda: self.enroll_finger(free))
                add.set_halign(Gtk.Align.START)
                t.widget(add)
        self.add(page, t)
        page.pack_start(lbl("Adding or removing a fingerprint asks for your password.", "hint", wrap=True),
                        False, False, 0)
        return page

    FINGERS = {"right-index-finger": "Right index finger", "left-index-finger": "Left index finger",
               "right-thumb": "Right thumb", "left-thumb": "Left thumb",
               "right-middle-finger": "Right middle finger", "left-middle-finger": "Left middle finger",
               "right-ring-finger": "Right ring finger", "left-ring-finger": "Left ring finger",
               "right-little-finger": "Right little finger", "left-little-finger": "Left little finger"}
    # fprintd-enroll's "Enroll result: <status>" lines → (message, finished?, success?)
    ENROLL_STATUS = {
        "enroll-stage-passed": ("Lift your finger and touch the sensor again", False, False),
        "enroll-retry-scan": ("Didn't catch that. Touch the sensor again", False, False),
        "enroll-swipe-too-short": ("Too short. Touch the sensor again", False, False),
        "enroll-finger-not-centered": ("Centre your finger on the sensor", False, False),
        "enroll-remove-and-retry": ("Lift your finger, then touch the sensor again", False, False),
        "enroll-completed": ("Fingerprint added", True, True),
        "enroll-duplicate": ("This finger is already enrolled (maybe under another name)", True, False),
        "enroll-data-full": ("The sensor's memory is full. Remove a fingerprint first", True, False),
        "enroll-disconnected": ("The fingerprint reader was disconnected", True, False),
        "enroll-failed": ("Enrollment failed. Try again", True, False),
        "enroll-unknown-error": ("The sensor reported an error. Try again", True, False),
    }

    def remove_finger(self, finger):
        def done(res):
            if res.returncode != 0:
                self.win.message("Couldn't remove the fingerprint", (res.stdout + res.stderr).strip() or "Not authorized")
            self.win.refresh()
            return False
        bg(lambda: subprocess.run(["fprintd-delete", os.environ.get("USER", ""), "-f", finger],
                                  capture_output=True, text=True), done)

    def enroll_finger(self, free):
        """Enroll in a dialog: pick the finger, then follow the sensor stage by stage. fprintd asks
        polkit for the password itself (no terminal, no sudo: sudo would first ask for a fingerprint)."""
        d = Gtk.Dialog(title="Add Fingerprint", transient_for=self.win, modal=True)
        d.set_resizable(False)  # size to the content
        box = d.get_content_area()
        box.set_spacing(12)
        for side in ("start", "end", "top", "bottom"):
            getattr(box, f"set_margin_{side}")(18)
        img = icon("auth-fingerprint-symbolic", 64)
        box.pack_start(img, False, False, 0)
        pick = combo([(f, self.FINGERS[f]) for f in free], free[0], lambda _f: None)
        pick_row = Gtk.Box(spacing=10)
        pick_row.pack_start(lbl("Finger"), False, False, 0)
        pick_row.pack_end(pick, False, False, 0)
        box.pack_start(pick_row, False, False, 0)
        status = lbl("Choose a finger, then press Start.", wrap=True, xalign=0.5)
        box.pack_start(status, False, False, 0)
        bar = Gtk.ProgressBar()
        bar.get_style_context().add_class("storage-bar")
        box.pack_start(bar, False, False, 0)
        cancel = d.add_button("Cancel", Gtk.ResponseType.CANCEL)
        start = d.add_button("Start", Gtk.ResponseType.APPLY)
        start.get_style_context().add_class("accent-btn")
        stages = re.search(r"(\d+)", out("gdbus call --system --dest net.reactivated.Fprint "
                                          "--object-path /net/reactivated/Fprint/Device/0 --method "
                                          "org.freedesktop.DBus.Properties.Get net.reactivated.Fprint.Device "
                                          "num-enroll-stages"))
        total = int(stages.group(1)) if stages and int(stages.group(1)) > 0 else 10
        state = {"proc": None, "done": 0, "over": False}

        def finish(msg, ok):
            state["over"] = True
            status.set_text(msg)
            if ok:
                bar.set_fraction(1.0)
            start.set_label("Try Again" if not ok else "Done")
            pick_row.set_sensitive(not ok)
            start.set_sensitive(True)
            start.set_visible(True)
            cancel.set_visible(not ok)

        def on_line(line):
            line = line.strip()
            m = re.search(r"Enroll result: (\S+)", line)
            if m:
                msg, over, ok = self.ENROLL_STATUS.get(m.group(1), (m.group(1), False, False))
                if m.group(1) == "enroll-stage-passed":
                    state["done"] += 1
                    bar.set_fraction(min(state["done"] / total, 0.97))
                if over:
                    finish(msg, ok)
                else:
                    status.set_text(msg)
            elif line.startswith("Enrolling"):
                status.set_text("Touch the sensor with your " + self.FINGERS[pick.get_active_id()].lower())
            elif re.search(r"(fail|error|denied|not authori)", line, re.I) and not state["over"]:
                finish("Password cancelled or not accepted" if "authori" in line.lower() else line, False)
            return False

        def reader(proc):
            for line in proc.stdout:
                GLib.idle_add(on_line, line)
            proc.wait()
            GLib.idle_add(lambda: (not state["over"] and finish(
                "Enrollment stopped" if proc.returncode else "Fingerprint added", proc.returncode == 0), False)[1])

        def run_enroll():
            state.update(done=0, over=False)
            bar.set_fraction(0)
            pick_row.set_sensitive(False)
            start.set_visible(False)
            cancel.set_visible(True)
            status.set_text("Confirm with your password…")
            state["proc"] = subprocess.Popen(["stdbuf", "-oL", "fprintd-enroll", "-f", pick.get_active_id(),
                                              os.environ.get("USER", "")],
                                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            threading.Thread(target=reader, args=(state["proc"],), daemon=True).start()

        def on_response(_d, resp):
            if resp == Gtk.ResponseType.APPLY:
                if state["over"] and start.get_label() == "Done":
                    d.destroy()
                    self.win.refresh()
                else:
                    run_enroll()
                return
            p = state["proc"]
            if p and p.poll() is None:
                p.terminate()  # fprintd-enroll stops the enrollment and releases the sensor
            d.destroy()
            self.win.refresh()
        d.connect("response", on_response)
        d.show_all()

    # ------------------------------------------------------------------ Keyboard

    LAYOUTS = [("fr:latin9", "French"), ("fr:mac", "French (Macintosh)"), ("fr:", "French (legacy)"),
               ("us:", "English (US)"), ("us:intl", "English (US, international)"), ("gb:", "English (UK)"),
               ("be:", "Belgian"), ("ch:fr", "Swiss French"), ("de:", "German"), ("es:", "Spanish"),
               ("it:", "Italian"), ("pt:", "Portuguese")]

    def pane_keyboard(self):
        page = self.page("Keyboard")
        g = Group()
        g.row("Key repeat rate", scale(10, 80, 1, self.s["repeat_rate"], lambda v: self.set(repeat_rate=int(v)),
                                       marks=[(10, "Slow"), (80, "Fast")]))
        g.row("Delay until repeat", scale(150, 800, 10, self.s["repeat_delay"], lambda v: self.set(repeat_delay=int(v)),
                                          marks=[(150, "Short"), (800, "Long")]))
        self.add(page, g)
        i = Group("Input Source")
        cur = f"{self.s['keyboard_layout']}:{self.s['keyboard_variant']}"

        def set_layout(v):
            layout, variant = v.split(":", 1)
            self.set(keyboard_layout=layout, keyboard_variant=variant)
        i.row("Keyboard layout", combo(self.LAYOUTS + ([(cur, cur)] if cur not in dict(self.LAYOUTS) else []), cur, set_layout))
        self.add(page, i)
        k = Group("Keyboard Shortcuts")
        for keys, what in (("Super + Space", "Spotlight"), ("Super + G", "Launchpad"),
                           ("Super + C", "Clipboard History"), ("Super + Ctrl + C", "Control Center"),
                           ("Super + N", "Notification Center"), ("Super + Q", "Close window"),
                           ("Super + Shift + X", "Lock screen"),
                           ("Super + Shift + 3 / 4 / 5", "Screenshot screen / area / window"),
                           ("Alt + Tab", "Switch apps"), ("Ctrl + Shift + Esc", "Task Manager"),
                           ("Super + Alt + Esc", "Force Quit"), ("Super + 1…0", "Switch desktop"),
                           ("Super + Enter", "Terminal")):
            k.row(what, lbl(keys, "row-sub"))
        self.add(page, k)
        return page

    # ------------------------------------------------------------------ Trackpad

    def pane_trackpad(self):
        page = self.page("Trackpad")
        g = Group("Trackpad")
        g.row("Tracking speed", scale(-0.5, 1.0, 0.05, self.s["pointer_speed"], lambda v: self.set(pointer_speed=round(v, 2)),
                                      marks=[(-0.5, "Slow"), (1.0, "Fast")]))
        g.row("Tap to click", switch(self.s["tap_to_click"], lambda on: self.set(tap_to_click=on)))
        g.row("Natural scrolling", switch(self.s["natural_scroll"], lambda on: self.set(natural_scroll=on)),
              "Content tracks finger movement")
        g.row("Secondary click", None, "Click or tap with two fingers")
        self.add(page, g)
        t = Group("TrackPoint")
        speed = []

        def set_trackpoint(on):
            self.set(trackpoint_enabled=on)
            for i, r in enumerate(speed):
                r.set_visible(on and (i < 2 or self.s["trackpoint_focus"]))
        t.row("TrackPoint", switch(self.s["trackpoint_enabled"], set_trackpoint),
              "The red pointing stick and the three buttons above the trackpad")
        speed.append(t.row("Tracking speed", scale(-0.5, 1.0, 0.05, self.s["trackpoint_speed"],
                                                   lambda v: self.set(trackpoint_speed=round(v, 2)),
                                                   marks=[(-0.5, "Slow"), (1.0, "Fast")])))
        if os.path.exists("/etc/systemd/system/macshell-trackpoint.service"):
            push_row = []

            def set_focus(on):
                self.set(trackpoint_focus=on)
                for r in push_row:
                    r.set_visible(on)
            speed.append(t.row("Switch windows", switch(self.s["trackpoint_focus"], set_focus),
                               "Push the stick towards a window to focus it (hold to keep going). "
                               "The cursor stays put; hold the middle button to scroll."))
            push_row.append(t.row("Push needed", scale(20, 150, 5, self.s["trackpoint_focus_push"],
                                                       lambda v: self.set(trackpoint_focus_push=int(v)),
                                                       marks=[(20, "Light"), (150, "Firm")])))
            push_row.append(t.widget(TrackPointTester()))
            speed.extend(push_row)
        else:
            speed.append(t.row("Switch windows", None, "Run sudo ~/trackpoint-focus-setup.sh to switch windows "
                                                       "with the TrackPoint"))
        for r in speed:
            r.show_all()
            r.set_no_show_all(True)
            r.set_visible(self.s["trackpoint_enabled"])
        if self.s["trackpoint_enabled"] and not self.s["trackpoint_focus"] and len(speed) > 2:
            for r in speed[2:]:
                r.set_visible(False)  # Push needed + tester hide while Switch windows is off
        self.add(page, t)
        return page

    # ------------------------------------------------------------------ Battery

    def pane_battery(self):
        page = self.page("Battery")
        bat = "/sys/class/power_supply/BAT0"

        def read(name):
            try:
                return open(os.path.join(bat, name)).read().strip()
            except OSError:
                return ""
        cap, status = read("capacity"), read("status")
        g = Group()
        g.row("Battery level", lbl(f"{cap}% · {status}" if cap else "Unknown", "row-sub"),
              prefix=self.win.tile("battery-good-symbolic", "green"))
        full, design, cycles = read("energy_full"), read("energy_full_design"), read("cycle_count")
        if full.isdigit() and design.isdigit() and int(design):
            health = round(int(full) * 100 / int(design))
            g.row("Maximum capacity", lbl(f"{health}%", "row-sub"),
                  "Capacity relative to when it was new" + (f" · {cycles} cycles" if cycles.isdigit() else ""))
        self.add(page, g)
        if shutil.which("powerprofilesctl"):
            e = Group("Energy Mode")
            e.row("Energy mode", combo([("power-saver", "Low Power"), ("balanced", "Automatic (Balanced)"),
                                        ("performance", "High Performance")],
                                       out("powerprofilesctl get"), lambda p: run(f"powerprofilesctl set {p}")))
            self.add(page, e)
        c = Group("Charging")
        end = read("charge_control_end_threshold")
        writable = os.access(os.path.join(bat, "charge_control_end_threshold"), os.W_OK)

        def set_limit(v):
            try:
                prefs.set_charge_limit(v)
                self.set(charge_limit=int(v))
            except OSError as err:
                self.win.message("Couldn't change the charge limit", str(err))
        if end.isdigit():
            ctl = combo([(80, "80% (best for battery health)"), (90, "90%"), (100, "100% (full charge)")],
                        int(end) if int(end) in (80, 90, 100) else 80, set_limit)
            ctl.set_sensitive(writable)
            c.row("Charge limit", ctl, None if writable else "Run daily-driver-setup.sh to change this here")
        self.add(page, c)
        p = Group("Power")
        p.row("Sleep when inactive for", combo([(0, "Never"), (15, "15 minutes"), (30, "30 minutes"), (60, "1 hour"),
                                                (120, "2 hours")], self.s["sleep_after_min"],
                                               lambda v: self.set(sleep_after_min=int(v))),
              "The screen locks first (Lock Screen settings)")
        p.row("When the lid is closed", combo([("sleep", "Sleep"), ("lock", "Lock, keep running"),
                                               ("nothing", "Do nothing")], self.s["lid_action"],
                                              lambda v: self.set(lid_action=v)),
              "Keep running is handy for music or downloads with the lid shut")
        self.add(page, p)
        return page

    # ------------------------------------------------------------------ Notifications

    def pane_notifications(self):
        page = self.page("Notifications")
        g = Group()
        dnd = out("cat ~/.cache/macshell/dnd 2>/dev/null") == "1"
        g.row("Do Not Disturb", switch(dnd, lambda on: run(f"macshell-send dnd:{'on' if on else 'off'}")),
              "Silence notifications. Also in Control Center › Focus.")
        g.row("Notification Center", button("Open", lambda: run("macshell-send notifications")))
        g.row("Clear all notifications", button("Clear", lambda: run("macshell-send notifications:clear")))
        self.add(page, g)
        return page

    # ------------------------------------------------------------------ Date & Time

    def pane_datetime(self):
        page = self.page("Date & Time")
        g = Group()
        info = out("timedatectl show")
        tz = re.search(r"^Timezone=(.*)$", info, re.M)
        ntp = re.search(r"^NTP=(.*)$", info, re.M)
        g.row("Set time and date automatically", switch(bool(ntp and ntp.group(1) == "yes"),
                                                        lambda on: run(f"timedatectl set-ntp {'true' if on else 'false'}")))
        zones = out("timedatectl list-timezones").splitlines()
        current = tz.group(1) if tz else "UTC"
        tz_combo = combo([(z, z.replace("_", " ")) for z in zones], current, lambda z: run(f"timedatectl set-timezone {z}"))
        tz_combo.set_wrap_width(4)
        g.row("Time zone", tz_combo)
        g.row("24-hour time", switch(self.s["clock_24h"], self.set_clock_24h))
        self.add(page, g)
        page.pack_start(lbl("Changing the time zone asks for your password.", "hint"), False, False, 0)
        return page

    # ------------------------------------------------------------------ Default Apps

    KINDS = [("x-scheme-handler/https", "Web browser", ["x-scheme-handler/http", "text/html", "application/xhtml+xml"]),
             ("application/pdf", "PDF documents", []),
             ("image/jpeg", "Images", ["image/png", "image/gif", "image/webp", "image/svg+xml", "image/heic", "image/bmp", "image/tiff"]),
             ("video/mp4", "Videos", ["video/x-matroska", "video/webm", "video/quicktime", "video/x-msvideo"]),
             ("audio/mpeg", "Music", ["audio/flac", "audio/ogg", "audio/x-wav", "audio/mp4"]),
             ("text/plain", "Text files", ["text/markdown", "application/x-shellscript", "text/x-python", "application/json"]),
             ("application/zip", "Archives", ["application/x-tar", "application/x-7z-compressed", "application/gzip",
                                             "application/x-xz-compressed-tar", "application/vnd.rar"]),
             ("inode/directory", "Folders", []),
             ("x-scheme-handler/mailto", "Email", []),
             ("text/calendar", "Calendar files", [])]

    def _apps_in(self, *categories):
        apps = {}
        for a in Gio.AppInfo.get_all():
            cats = set((a.get_categories() or "").split(";")) if isinstance(a, Gio.DesktopAppInfo) else set()
            if a.get_id() and a.should_show() and cats & set(categories):
                apps[a.get_id()] = a
        return sorted(apps.values(), key=lambda a: a.get_display_name().lower())

    def pane_defaults(self):
        page = self.page("Default Apps")
        shell = Group("Desktop")
        music = self._apps_in("Audio", "Music", "Player")
        if self.s["music_app"] not in [a.get_id() for a in music]:
            cur = Gio.DesktopAppInfo.new(self.s["music_app"])
            music = ([cur] if cur else []) + music
        shell.row("Music app", combo([(a.get_id(), a.get_display_name()) for a in music], self.s["music_app"],
                                     lambda v: self.set(music_app=v)),
                  "Shown in Now Playing on the taskbar when nothing plays, and preferred when several apps play")
        terms = [a for a in self._apps_in("TerminalEmulator")
                 if prefs.desktop_binary(a.get_id()) in prefs.TERMINALS]
        shell.row("Terminal", combo([(a.get_id(), a.get_display_name()) for a in terms], self.s["terminal"],
                                    lambda v: self.set(terminal=v)),
                  "Super+Return, and the password prompts in System Settings")
        self.add(page, shell)
        g = Group("Open Files With")
        for mime, title, extra in self.KINDS:
            # Also check each app's own MimeType list: the shared cache can be stale or missing
            apps = {a.get_id(): a for a in Gio.AppInfo.get_all_for_type(mime) if a.get_id()}
            for a in Gio.AppInfo.get_all():
                if a.get_id() and a.should_show() and mime in (a.get_supported_types() or []):
                    apps.setdefault(a.get_id(), a)
            current = Gio.AppInfo.get_default_for_type(mime, False)
            if current and current.get_id():
                apps.setdefault(current.get_id(), current)
            apps = sorted(apps.values(), key=lambda a: a.get_display_name().lower())
            if not apps:
                continue

            def choose(app_id, mime=mime, extra=extra):
                for m in [mime] + extra:
                    run(f"xdg-mime default {app_id} {m}")
                if mime == "x-scheme-handler/https":
                    run(f"xdg-settings set default-web-browser {app_id}")
            g.row(title, combo([(a.get_id(), a.get_display_name()) for a in apps if a.get_id()],
                               current.get_id() if current else "", choose))
        self.add(page, g)
        return page

    # ------------------------------------------------------------------ Login Items

    AUTOSTART = os.path.join(HOME, ".config", "autostart")

    def pane_login(self):
        page = self.page("Login Items")
        g = Group("Open at Login")
        items = prefs.autostart_entries()
        for path, e, enabled in items:
            info = Gio.DesktopAppInfo.new_from_filename(path)
            img = Gtk.Image.new_from_gicon(info.get_icon(), Gtk.IconSize.LARGE_TOOLBAR) if info and info.get_icon() \
                else icon("application-x-executable", 24)
            img.set_pixel_size(24)
            ctl = Gtk.Box(spacing=8)
            ctl.pack_start(switch(enabled, lambda on, p=path: self._set_login_enabled(p, on)), False, False, 0)
            rm = button("Remove", lambda p=path: (os.remove(p), self.win.refresh()), "pill-btn danger")
            ctl.pack_start(rm, False, False, 0)
            g.row(e.get("Name", os.path.basename(path)[:-8]), ctl, e.get("Comment") or None, prefix=img)
        if not items:
            g.widget(lbl("No apps open at login yet.", "row-sub"))
        self.add(page, g)
        add = button("Add App…", self._add_login_item)
        add.set_halign(Gtk.Align.START)
        page.pack_start(add, False, False, 4)
        page.pack_start(lbl("These apps open each time you log in, after the desktop is ready.", "hint", wrap=True),
                        False, False, 0)
        return page

    def _set_login_enabled(self, path, on):
        text = open(path).read()
        text = re.sub(r"^(Hidden|X-GNOME-Autostart-enabled)=.*\n", "", text, flags=re.M)
        text = re.sub(r"^\[Desktop Entry\]\n", "[Desktop Entry]\n" + ("" if on else "Hidden=true\n"), text,
                      count=1, flags=re.M)
        with open(path, "w") as f:
            f.write(text)

    def _add_login_item(self):
        d = Gtk.Dialog(title="Add Login Item", transient_for=self.win, modal=True)
        d.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Add", Gtk.ResponseType.OK)
        d.set_default_size(380, 460)
        search = Gtk.SearchEntry(placeholder_text="Search apps")
        lb = Gtk.ListBox()
        apps = sorted((a for a in Gio.AppInfo.get_all() if a.should_show() and isinstance(a, Gio.DesktopAppInfo)),
                      key=lambda a: a.get_display_name().lower())
        for a in apps:
            row = Gtk.ListBoxRow()
            row.app = a
            box = Gtk.Box(spacing=10)
            box.set_margin_start(8)
            box.set_margin_top(4)
            box.set_margin_bottom(4)
            img = Gtk.Image.new_from_gicon(a.get_icon(), Gtk.IconSize.LARGE_TOOLBAR) if a.get_icon() else Gtk.Image()
            img.set_pixel_size(24)
            box.pack_start(img, False, False, 0)
            box.pack_start(lbl(a.get_display_name()), False, False, 0)
            row.add(box)
            lb.add(row)
        lb.set_filter_func(lambda r: search.get_text().lower() in r.app.get_display_name().lower())
        search.connect("search-changed", lambda *_: lb.invalidate_filter())
        lb.connect("row-activated", lambda *_: d.response(Gtk.ResponseType.OK))
        sc = Gtk.ScrolledWindow()
        sc.add(lb)
        area = d.get_content_area()
        area.set_spacing(6)
        area.pack_start(search, False, False, 0)
        area.pack_start(sc, True, True, 0)
        d.show_all()
        row = None
        if d.run() == Gtk.ResponseType.OK:
            row = lb.get_selected_row()
        d.destroy()
        if row:
            os.makedirs(self.AUTOSTART, exist_ok=True)
            shutil.copy(row.app.get_filename(), os.path.join(self.AUTOSTART, row.app.get_id()))
            self.win.refresh()

    # ------------------------------------------------------------------ Screenshots

    def pane_screenshots(self):
        page = self.page("Screenshots")
        g = Group()
        folder = Gtk.FileChooserButton(title="Save Screenshots To", action=Gtk.FileChooserAction.SELECT_FOLDER)
        target = os.path.expanduser(self.s["screenshot_dir"])
        os.makedirs(target, exist_ok=True)
        folder.set_filename(target)
        folder.set_size_request(200, -1)

        def chose(w):
            path = w.get_filename()
            if path:
                self.set(screenshot_dir=path.replace(HOME, "~", 1) if path.startswith(HOME) else path)
        folder.connect("file-set", chose)
        g.row("Save to", folder)
        g.row("Also copy to the clipboard", switch(self.s["screenshot_clipboard"],
                                                   lambda on: self.set(screenshot_clipboard=on)),
              "Paste it straight into a chat or document")
        g.row("Show a notification", switch(self.s["screenshot_notify"], lambda on: self.set(screenshot_notify=on)))
        g.row("Open folder", button("Show", lambda: run(f"xdg-open {GLib.shell_quote(target)}")))
        self.add(page, g)
        k = Group("Shortcuts")
        for keys, what in (("Super + Shift + 3", "Whole screen"), ("Super + Shift + 4", "Drag to select an area"),
                           ("Super + Shift + 5", "Focused window"), ("Print Screen", "Whole screen")):
            k.row(what, lbl(keys, "row-sub"))
        self.add(page, k)
        return page

    # ------------------------------------------------------------------ Users

    def pane_users(self):
        page = self.page("Users & Groups")
        g = Group()
        avatar = Gtk.Image()
        self._load_avatar(avatar, 64)
        g.row(os.environ.get("USER", "user"), button("Change Picture…", lambda: self.change_picture(avatar)),
              "Admin · shown on the lock screen", prefix=avatar)
        g.row("Password", button("Change Password…", lambda: run(
            prefs.in_terminal("Change Password", "sh -c 'passwd; read -p \"Press Enter to close\" x'"))))
        self.add(page, g)
        return page

    def _load_avatar(self, img, size):
        try:
            pb = GdkPixbuf.Pixbuf.new_from_file(FACE)
            side = min(pb.get_width(), pb.get_height())
            pb = pb.new_subpixbuf((pb.get_width() - side) // 2, (pb.get_height() - side) // 2, side, side)
            img.set_from_pixbuf(pb.scale_simple(size, size, GdkPixbuf.InterpType.BILINEAR))
        except GLib.Error:
            img.set_from_icon_name("avatar-default", Gtk.IconSize.DIALOG)
            img.set_pixel_size(size)

    def change_picture(self, avatar):
        chooser = Gtk.FileChooserNative.new("Choose a Picture", self.win, Gtk.FileChooserAction.OPEN, "Choose", "Cancel")
        f = Gtk.FileFilter()
        f.set_name("Images")
        for m in ("image/png", "image/jpeg", "image/webp"):
            f.add_mime_type(m)
        chooser.add_filter(f)
        if chooser.run() == Gtk.ResponseType.ACCEPT:
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file(chooser.get_filename())
                side = min(pb.get_width(), pb.get_height())
                pb = pb.new_subpixbuf((pb.get_width() - side) // 2, (pb.get_height() - side) // 2, side, side)
                pb.scale_simple(512, 512, GdkPixbuf.InterpType.BILINEAR).savev(FACE, "png", [], [])
                self._load_avatar(avatar, 64)
                self.win.refresh_user()
            except GLib.Error as err:
                self.win.message("Couldn't use that picture", str(err))

    # ------------------------------------------------------------------ About / Software Update

    @staticmethod
    def _compositor_version():
        """Version of the sway binary actually running (SwayFX lives in ~/.local/opt)."""
        m = re.search(r"\.(\d+)\.sock$", os.environ.get("SWAYSOCK", ""))
        try:
            exe = os.readlink(f"/proc/{m.group(1)}/exe") if m else "sway"
        except OSError:
            exe = "sway"
        return out(f"{GLib.shell_quote(exe)} --version") or "sway"

    def pane_about(self):
        page = self.page("About")
        import platform
        g = Group()
        try:
            os_name = re.search(r'PRETTY_NAME="([^"]+)"', open("/etc/os-release").read()).group(1)
        except (OSError, AttributeError):
            os_name = "Linux"
        cpu = re.search(r"model name\s*:\s*(.+)", open("/proc/cpuinfo").read())
        mem_kb = int(re.search(r"MemTotal:\s*(\d+)", open("/proc/meminfo").read()).group(1))
        model = out("cat /sys/class/dmi/id/product_version") or out("cat /sys/class/dmi/id/product_name")
        for k, v in (("Name", platform.node()), ("Model", model), ("Chip", cpu.group(1).strip() if cpu else "?"),
                     ("Memory", f"{round(mem_kb / 1024 / 1024)} GB"), ("System", os_name),
                     ("Kernel", platform.release()), ("Desktop", self._compositor_version())):
            g.row(k, lbl(v, "row-sub"))
        self.add(page, g)
        st = Group("Storage")
        total, used, free = shutil.disk_usage("/")
        bar = Gtk.ProgressBar(fraction=used / total)
        bar.get_style_context().add_class("storage-bar")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.pack_start(lbl(f"{free / 1e9:.0f} GB available of {total / 1e9:.0f} GB"), False, False, 0)
        box.pack_start(bar, False, False, 0)
        st.widget(box)
        st.row("Disk Utility", button("Open", lambda: run("gnome-disks")) if shutil.which("gnome-disks") else None)
        self.add(page, st)
        up = Group("Software Update")
        up.row("Debian packages", button("Update Now", lambda: run(
            prefs.in_terminal("Software Update", "sh -c 'sudo apt update && sudo apt full-upgrade; echo; "
            "read -p \"Press Enter to close\" x'")), "pill-btn accent-btn"),
            "Installs security and app updates (asks for your password)")
        up.row("Firmware (Lenovo)", button("Check", lambda: run(
            prefs.in_terminal("Firmware Update", "sh -c 'fwupdmgr get-updates; echo; echo To install: sudo fwupdmgr update; "
            "read -p \"Press Enter to close\" x'"))))
        up.row("Zen Browser", None, "Updates itself: Zen menu › Help › About Zen")
        self.add(page, up)
        return page


PANES = [
    # id, title, icon, colour, keywords
    ("wifi", "Wi-Fi", "network-wireless-symbolic", "blue", "network internet wireless password"),
    ("bluetooth", "Bluetooth", "bluetooth-active-symbolic", "blue", "headphones mouse keyboard pair"),
    None,
    ("notifications", "Notifications", "preferences-system-notifications-symbolic", "red", "do not disturb focus dnd"),
    ("sound", "Sound", "audio-volume-high-symbolic", "pink", "volume speaker microphone output input"),
    None,
    ("appearance", "Appearance", "applications-graphics-symbolic", "gray",
     "dark light mode theme text size transparency accent colour color icons cursor pointer font"),
    ("taskbar", "Taskbar & Menu Bar", "view-app-grid-symbolic", "gray", "dock pinned icon clock"),
    ("displays", "Displays", "video-display-symbolic", "blue", "brightness scaling resolution night shift"),
    ("wallpaper", "Wallpaper", "preferences-desktop-wallpaper-symbolic", "teal", "background desktop picture"),
    None,
    ("lock", "Lock Screen & Touch ID", "system-lock-screen-symbolic", "gray", "password fingerprint idle sleep"),
    ("users", "Users & Groups", "system-users-symbolic", "gray", "account picture avatar password"),
    ("login", "Login Items", "system-run-symbolic", "gray", "startup autostart open at login launch"),
    None,
    ("battery", "Battery", "battery-good-symbolic", "green", "power energy charge health sleep lid"),
    ("keyboard", "Keyboard", "input-keyboard-symbolic", "gray", "layout shortcuts repeat azerty"),
    ("trackpad", "Trackpad", "input-touchpad-symbolic", "gray", "tap scroll speed trackpoint mouse"),
    ("screenshots", "Screenshots", "camera-photo-symbolic", "gray", "screen capture print clipboard"),
    ("datetime", "Date & Time", "preferences-system-time-symbolic", "indigo", "clock timezone 24-hour"),
    ("defaults", "Default Apps", "applications-system-symbolic", "orange", "browser zen open with music terminal email"),
    None,
    ("about", "About", "computer-symbolic", "gray", "storage software update version model"),
]


class SettingsWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="System Settings")
        self.set_default_size(880, 640)
        self.panes = Panes(self)
        self.current = None

        root = Gtk.Box()
        self.add(root)
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        side.get_style_context().add_class("sidebar")
        side.set_size_request(240, -1)
        root.pack_start(side, False, False, 0)

        self.search = Gtk.SearchEntry(placeholder_text="Search")
        self.search.get_style_context().add_class("search")
        self.search.connect("search-changed", lambda *_: self.listbox.invalidate_filter())
        side.pack_start(self.search, False, False, 0)

        self.user_card = Gtk.Button()
        self.user_card.set_relief(Gtk.ReliefStyle.NONE)
        self.user_card.get_style_context().add_class("user-card")
        self.user_card.connect("clicked", lambda *_: self.show_pane("users"))
        side.pack_start(self.user_card, False, False, 0)
        self.refresh_user()

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.listbox = Gtk.ListBox()
        self.listbox.set_filter_func(self._filter)
        self.listbox.set_header_func(self._header)
        self.listbox.connect("row-selected", lambda _l, row: row and self.show_pane(row.pane_id, select=False))
        scroller.add(self.listbox)
        side.pack_start(scroller, True, True, 0)
        gap_before = False
        for entry in PANES:
            if entry is None:
                gap_before = True
                continue
            pid, title, icon_name, colour, keywords = entry
            row = Gtk.ListBoxRow()
            row.pane_id, row.keywords, row.gap = pid, f"{title} {keywords}".lower(), gap_before
            gap_before = False
            box = Gtk.Box(spacing=10)
            box.pack_start(self.tile(icon_name, colour), False, False, 0)
            box.pack_start(lbl(title), False, False, 0)
            row.add(box)
            self.listbox.add(row)

        self.content = Gtk.ScrolledWindow()
        self.content.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        root.pack_start(self.content, True, True, 0)

    def tile(self, icon_name, colour):
        box = Gtk.Box()
        box.get_style_context().add_class("tile")
        box.get_style_context().add_class(f"tile-{colour}")
        box.set_size_request(24, 24)
        img = icon(icon_name, 14)
        box.set_center_widget(img)
        box.set_valign(Gtk.Align.CENTER)
        box.set_halign(Gtk.Align.START)
        return box

    def refresh_user(self):
        for c in self.user_card.get_children():
            self.user_card.remove(c)
        box = Gtk.Box(spacing=10)
        img = Gtk.Image()
        self.panes._load_avatar(img, 40)
        box.pack_start(img, False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        text.set_valign(Gtk.Align.CENTER)
        text.pack_start(lbl(os.environ.get("USER", "user"), "user-name"), False, False, 0)
        text.pack_start(lbl("Account settings", "user-sub"), False, False, 0)
        box.pack_start(text, False, False, 0)
        self.user_card.add(box)
        self.user_card.show_all()

    def _filter(self, row):
        q = self.search.get_text().strip().lower()
        return not q or all(word in row.keywords for word in q.split())

    def _header(self, row, before):
        if row.gap and before is not None and not self.search.get_text():
            sep = Gtk.Box()
            sep.set_size_request(-1, 12)
            row.set_header(sep)
        else:
            row.set_header(None)

    def show_pane(self, pid, select=True):
        builder = getattr(self.panes, f"pane_{pid}", None)
        if not builder:
            return
        self.current = pid
        if select:
            for row in self.listbox.get_children():
                if row.pane_id == pid:
                    self.listbox.select_row(row)
                    return  # row-selected calls back into show_pane
        child = self.content.get_child()
        if child:
            self.content.remove(child)
        self.panes.s = prefs.load()
        widget = builder()
        self.content.add(widget)
        self.content.show_all()

    def refresh(self):
        if self.current:
            self.show_pane(self.current, select=False)
        return False

    def message(self, title, detail):
        d = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.WARNING,
                              buttons=Gtk.ButtonsType.OK, text=title)
        d.format_secondary_text(detail[:400])
        d.run()
        d.destroy()


class SettingsApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.win = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        self.css = Gtk.CssProvider()
        self.load_css()
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), self.css,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def load_css(self):
        self.css.load_from_data(prefs.accent_css(CSS.decode()).encode())

    def do_command_line(self, cmdline):
        args = cmdline.get_arguments()[1:]
        if not self.win:
            self.win = SettingsWindow(self)
            self.win.show_all()
        pane = args[0] if args else (self.win.current or "wifi")
        self.win.show_pane(pane)
        self.win.present()
        return 0


if __name__ == "__main__":
    GLib.set_prgname(APP_ID)  # becomes the Wayland app_id (window rules, menu-bar name)
    GLib.set_application_name("System Settings")
    sys.exit(SettingsApp().run(sys.argv))
