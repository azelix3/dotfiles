"""macOS traffic-light buttons (close / minimize / full screen) drawn over sway's title bars.

Sway title bars can't hold buttons, so each visible window gets a tiny layer-shell surface
placed exactly over the left end of its title bar.
"""
import math

from gi.repository import Gdk, GLib, Gtk, GtkLayerShell

from common import make_transparent

DIAM, GAP, LEFT = 12, 8, 12
KINDS = ("close", "minimize", "zoom")
COLORS = {"close": (1.0, 0.373, 0.341), "minimize": (0.996, 0.737, 0.180), "zoom": (0.157, 0.784, 0.251)}
INACTIVE = (0.33, 0.33, 0.36)
WIDTH = LEFT + 3 * DIAM + 2 * GAP + 6


class Lights(Gtk.Window):
    """The three buttons for one window."""

    def __init__(self, app, on_click):
        super().__init__(application=app)
        self.on_click = on_click
        self.win = None
        self.focused = False
        self.hover = False
        self.geometry = None
        make_transparent(self)
        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "macshell-traffic")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.TOP)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.LEFT, True)
        GtkLayerShell.set_exclusive_zone(self, -1)  # margins relative to the output edge, ignoring bars
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)
        self.area = Gtk.DrawingArea()
        self.area.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.ENTER_NOTIFY_MASK
                             | Gdk.EventMask.LEAVE_NOTIFY_MASK)
        self.area.connect("draw", self._draw)
        self.area.connect("button-press-event", self._press)
        self.area.connect("enter-notify-event", lambda *_: self._set_hover(True))
        self.area.connect("leave-notify-event", lambda *_: self._set_hover(False))
        self.add(self.area)

    def place(self, win, monitor, x, y, height, focused):
        self.win = win
        if self.focused != focused:
            self.focused = focused
            self.area.queue_draw()
        geometry = (monitor, x, y, height)
        if geometry == self.geometry:
            return
        self.geometry = geometry
        if monitor:
            GtkLayerShell.set_monitor(self, monitor)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, x)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, y)
        self.set_size_request(WIDTH, height)
        self.resize(WIDTH, height)
        self.show_all()

    def _set_hover(self, on):
        self.hover = on
        self.area.queue_draw()
        return False

    def _press(self, _w, ev):
        if ev.button != 1:
            return False
        for i, kind in enumerate(KINDS):
            cx = LEFT + DIAM / 2 + i * (DIAM + GAP)
            if abs(ev.x - cx) <= DIAM / 2 + GAP / 2:
                self.on_click(kind, self.win)
                return True
        return False

    def _draw(self, area, cr):
        cr.set_operator(1)  # SOURCE: clear to transparent
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(2)
        cy = area.get_allocated_height() / 2
        lit = self.focused or self.hover
        for i, kind in enumerate(KINDS):
            cx = LEFT + DIAM / 2 + i * (DIAM + GAP)
            cr.arc(cx, cy, DIAM / 2, 0, 2 * math.pi)
            cr.set_source_rgb(*(COLORS[kind] if lit else INACTIVE))
            cr.fill_preserve()
            cr.set_source_rgba(0, 0, 0, 0.18)
            cr.set_line_width(0.8)
            cr.stroke()
            if self.hover:
                self._glyph(cr, kind, cx, cy)
        return False

    @staticmethod
    def _glyph(cr, kind, cx, cy):
        cr.set_source_rgba(0.25, 0.05, 0.02, 0.75)
        cr.set_line_width(1.4)
        cr.set_line_cap(1)  # round
        r = 2.8
        if kind == "close":
            cr.move_to(cx - r, cy - r)
            cr.line_to(cx + r, cy + r)
            cr.move_to(cx + r, cy - r)
            cr.line_to(cx - r, cy + r)
            cr.stroke()
        elif kind == "minimize":
            cr.move_to(cx - r - 0.6, cy)
            cr.line_to(cx + r + 0.6, cy)
            cr.stroke()
        else:
            # full-screen arrows: two small triangles pointing to opposite corners
            s = 3.6
            cr.move_to(cx - s, cy - s)
            cr.line_to(cx + 1.2, cy - s)
            cr.line_to(cx - s, cy + 1.2)
            cr.close_path()
            cr.move_to(cx + s, cy + s)
            cr.line_to(cx - 1.2, cy + s)
            cr.line_to(cx + s, cy - 1.2)
            cr.close_path()
            cr.fill()


def _overlaps(a, b):
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


class TrafficLights:
    def __init__(self, app, ipc):
        self.app, self.ipc = app, ipc
        self.lights = {}  # con_id -> Lights
        self._pending = False
        ipc.subscribe(["window", "workspace", "output"], self._on_event)
        # Sway doesn't announce resizes of tiled windows, so also re-check periodically
        GLib.timeout_add(600, self._poll)
        self.refresh()

    def _on_event(self, *_):
        if not self._pending:
            self._pending = True
            GLib.timeout_add(30, self.refresh)

    def _poll(self):
        self.refresh()
        return True

    def _visible_windows(self, tree):
        """(window, output_rect, title_rect) for windows whose title bar is actually on screen."""
        try:
            visible_ws = {w["name"] for w in self.ipc.request(self.ipc.GET_WORKSPACES) if w.get("visible")}
        except OSError:
            return []
        found, floating = [], []

        def walk(node, out_rect, layout, is_floating):
            for child in node.get("nodes", []):
                yield from visit(child, out_rect, node.get("layout"), is_floating)
            for child in node.get("floating_nodes", []):
                yield from visit(child, out_rect, node.get("layout"), True)

        def visit(node, out_rect, parent_layout, is_floating):
            if node.get("type") == "output":
                out_rect = node["rect"]
            if node.get("type") == "workspace":
                if node.get("name") not in visible_ws:
                    return
                if any(w.get("fullscreen_mode") for w in _leaves(node)):
                    return  # a full-screen window covers everything here
            if node.get("pid") and not node.get("nodes"):
                deco = node.get("deco_rect") or {}
                h = deco.get("height", 0)
                r = node["rect"]
                if (node.get("visible") and node.get("border") == "normal" and h > 0
                        and parent_layout not in ("tabbed", "stacked")):
                    title = (r["x"], r["y"] - h, r["width"], h)
                    yield node, out_rect, title, is_floating
                return
            yield from walk(node, out_rect, node.get("layout"), is_floating)

        def _leaves(node):
            for c in node.get("nodes", []) + node.get("floating_nodes", []):
                if c.get("pid"):
                    yield c
                else:
                    yield from _leaves(c)

        for item in visit(tree, None, None, False):
            found.append(item)
            if item[3]:
                floating.append(item)
        result = []
        for win, out_rect, title, is_floating in found:
            buttons = (title[0], title[1], WIDTH, title[3])
            if not is_floating and any(_overlaps(buttons, (f[0]["rect"]["x"], f[2][1], f[0]["rect"]["width"],
                                                           f[0]["rect"]["height"] + f[2][3])) for f in floating):
                continue  # hidden under a floating window
            result.append((win, out_rect, title))
        return result

    def refresh(self):
        self._pending = False
        try:
            tree = self.ipc.tree()
        except OSError:
            return False
        display = Gdk.Display.get_default()
        seen = set()
        for win, out_rect, title in self._visible_windows(tree):
            con_id = win["id"]
            seen.add(con_id)
            lights = self.lights.get(con_id)
            if lights is None:
                lights = self.lights[con_id] = Lights(self.app, self.on_click)
            ox, oy = (out_rect["x"], out_rect["y"]) if out_rect else (0, 0)
            monitor = display.get_monitor_at_point(ox + 1, oy + 1)
            lights.place(win, monitor, title[0] - ox, title[1] - oy, title[3], bool(win.get("focused")))
        for con_id in list(self.lights):
            if con_id not in seen:
                self.lights.pop(con_id).destroy()
        return False

    def on_click(self, kind, win):
        con = f"[con_id={win['id']}]"
        if kind == "close":
            self.ipc.command(f"{con} kill")
        elif kind == "minimize":
            win["_minimized"] = False
            self.app.taskbar.minimize(win)
        else:
            self.ipc.command(f"{con} fullscreen toggle")
        GLib.timeout_add(80, self.refresh)
