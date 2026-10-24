"""Shared helpers for macshell: sway IPC, desktop-app index, overlay windows."""
import json
import os
import socket
import struct
import subprocess
import threading

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
from gi.repository import Gdk, Gio, GLib, Gtk, GtkLayerShell  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


# --------------------------------------------------------------------------- sway IPC

class SwayIPC:
    MAGIC = b"i3-ipc"
    RUN_COMMAND, GET_WORKSPACES, SUBSCRIBE, GET_OUTPUTS, GET_TREE = 0, 1, 2, 3, 4

    def __init__(self):
        self.path = os.environ.get("SWAYSOCK") or subprocess.run(
            ["sway", "--get-socketpath"], capture_output=True, text=True).stdout.strip()

    def _connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(self.path)
        return s

    def _send(self, s, kind, payload=""):
        data = payload.encode()
        s.sendall(self.MAGIC + struct.pack("=II", len(data), kind) + data)

    @staticmethod
    def _read(s, n):
        buf = b""
        while len(buf) < n:
            chunk = s.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("sway IPC closed")
            buf += chunk
        return buf

    def _recv(self, s):
        hdr = self._read(s, 14)
        length, kind = struct.unpack("=II", hdr[6:])
        return kind, json.loads(self._read(s, length))

    def request(self, kind, payload=""):
        with self._connect() as s:
            self._send(s, kind, payload)
            return self._recv(s)[1]

    def command(self, cmd):
        try:
            return self.request(self.RUN_COMMAND, cmd)
        except OSError:
            return None

    def tree(self):
        return self.request(self.GET_TREE)

    def subscribe(self, events, callback):
        """Calls callback(event_type, payload) on the GTK main loop for each event."""
        def loop():
            while True:
                try:
                    with self._connect() as s:
                        self._send(s, self.SUBSCRIBE, json.dumps(events))
                        self._recv(s)
                        while True:
                            kind, data = self._recv(s)
                            GLib.idle_add(callback, kind, data)
                except OSError:
                    import time
                    time.sleep(1)
        threading.Thread(target=loop, daemon=True).start()


def iter_windows(tree):
    """Yield (window_node, workspace_name) for every view in the tree, scratchpad included."""
    def walk(node, ws):
        if node.get("type") == "workspace":
            ws = node.get("name")
        for child in node.get("nodes", []) + node.get("floating_nodes", []):
            if child.get("pid") and child.get("type") in ("con", "floating_con") and not child.get("nodes"):
                yield child, ws
            else:
                yield from walk(child, ws)
    yield from walk(tree, None)


def focused_window(tree):
    for win, _ in iter_windows(tree):
        if win.get("focused"):
            return win
    return None


def compositor_blurs():
    """True when running under SwayFX (installed by us under ~/.local/opt/swayfx), which blurs behind panels."""
    import re
    m = re.search(r"\.(\d+)\.sock$", os.environ.get("SWAYSOCK", ""))
    try:
        return m is not None and "swayfx" in os.readlink(f"/proc/{m.group(1)}/exe")
    except OSError:
        return False


# --------------------------------------------------------------------------- apps

class AppIndex:
    """Maps sway windows to .desktop entries and lists launchable apps."""

    def __init__(self):
        self.reload()
        monitor = Gio.AppInfoMonitor.get()
        monitor.connect("changed", lambda *_: self.reload())

    def reload(self):
        self.all = [a for a in Gio.AppInfo.get_all() if isinstance(a, Gio.DesktopAppInfo)]
        try:
            with open(os.path.join(HERE, "dock.json")) as f:
                hidden = set(json.load(f).get("hidden_apps", []))
        except (OSError, ValueError):
            hidden = {"foot-server.desktop", "footclient.desktop"}
        self.visible = sorted((a for a in self.all if a.should_show() and a.get_id() not in hidden),
                              key=lambda a: a.get_display_name().lower())
        self.by_id = {a.get_id(): a for a in self.all}
        self._icons = {}
        self.by_key = {}
        for a in self.all:
            app_id = a.get_id()[:-len(".desktop")]
            keys = [app_id, app_id.split(".")[-1], a.get_startup_wm_class() or "",
                    os.path.basename(a.get_executable() or "")]
            for k in filter(None, keys):
                cur = self.by_key.get(k.lower())
                # Prefer visible entries (e.g. foot over foot-server)
                if cur is None or (a.should_show() and not cur.should_show()):
                    self.by_key[k.lower()] = a

    def icon(self, appinfo):
        """Mac-style icon only when the theme has one drawn for this exact app, else the app's own icon.

        Icon themes map related apps onto one Mac icon (e.g. every Thunar tool becomes Finder),
        so a theme icon is accepted only when its file name matches the app itself.
        """
        key = appinfo.get_id()
        if key not in self._icons:
            self._icons[key] = _resolve_icon(appinfo)
        return self._icons[key]

    def get(self, desktop_id):
        return self.by_id.get(desktop_id)

    def for_window(self, win):
        ident = win.get("app_id") or (win.get("window_properties") or {}).get("class") or ""
        if not ident:
            return None
        exact = self.by_id.get(ident + ".desktop") or self.by_id.get(ident.lower() + ".desktop")
        if exact and exact.should_show():
            return exact
        for k in (ident, ident.lower(), ident.split(".")[-1].lower(), ident.lower().replace(" ", "-")):
            if k.lower() in self.by_key:
                return self.by_key[k.lower()]
        return None


MAC_ICONS = os.path.expanduser("~/.local/share/icons/WhiteSur/apps/scalable")
_plain_themes = []


def _plain_icon_themes():
    """hicolor (icons apps ship themselves), then classic GNOME/Adwaita for generic names."""
    if not _plain_themes:
        for name in ("hicolor", "gnome", "Adwaita"):
            theme = Gtk.IconTheme()
            theme.set_custom_theme(name)
            _plain_themes.append(theme)
    return _plain_themes


def _file_icon(path):
    return Gio.FileIcon.new(Gio.File.new_for_path(path))


# Plain fallback per desktop category, for apps that ship no icon of their own
CATEGORY_ICONS = [("Audio", "audio-speakers"), ("Video", "video-display"), ("Network", "network-workgroup"),
                  ("WebBrowser", "web-browser"), ("TerminalEmulator", "utilities-terminal"),
                  ("TextEditor", "accessories-text-editor"), ("Settings", "preferences-system"),
                  ("Development", "applications-development"), ("Game", "applications-games")]
GENERIC_PREFIXES = ("multimedia-", "preferences-", "applications-", "accessories-", "utilities-", "system-")


def _generic_alias(path, appinfo):
    """True when the theme icon is only a link to a generic one (e.g. pavucontrol -> Apple Music)."""
    if not os.path.islink(path):
        return False
    target = os.path.basename(os.path.realpath(path))[:-len(".svg")]
    if target == "system-file-manager" and "FileManager" in (appinfo.get_categories() or ""):
        return False  # the file manager is the Finder stand-in
    return target.startswith(GENERIC_PREFIXES)


def _resolve_icon(appinfo):
    app_id = appinfo.get_id()[:-len(".desktop")]
    gicon = appinfo.get_icon()
    name = gicon.to_string() if gicon else ""
    if name.startswith("/"):
        return gicon
    stems = [app_id, app_id.split(".")[-1]]
    if name and (app_id.lower() in name.lower()
                 or name.lower().split(".")[-1] == app_id.lower().split(".")[-1]):
        stems.append(name)
    for stem in stems:
        path = os.path.join(MAC_ICONS, stem + ".svg")
        if os.path.exists(path) and not _generic_alias(path, appinfo):
            return _file_icon(path)
    categories = appinfo.get_categories() or ""
    by_category = next((icon for cat, icon in CATEGORY_ICONS if cat in categories), None)
    for theme in _plain_icon_themes():
        for n in filter(None, (name, by_category, "application-x-executable")):
            info = theme.lookup_icon(n, 64, 0)
            if info and info.get_filename() and os.path.exists(info.get_filename()):
                return _file_icon(info.get_filename())
    return gicon


def window_ident(win):
    return win.get("app_id") or (win.get("window_properties") or {}).get("class") or "unknown"


def launch_app(ipc, appinfo):
    """Launch through sway so the app is not a child of macshell and lands on the current workspace."""
    app_id = appinfo.get_id()[:-len(".desktop")]
    ipc.command("exec gtk-launch " + GLib.shell_quote(app_id))


def run(cmd):
    """Fire-and-forget shell command."""
    subprocess.Popen(["sh", "-c", cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def _die_with_parent():
    import ctypes
    import signal
    ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG


def follow(argv):
    """Start a long-running watcher (pactl subscribe, …) whose stdout we read line by line.
    The kernel kills it when the shell dies, so restarts don't leave orphans behind: idle
    `pactl subscribe` orphans once filled pipewire-pulse's 64 client slots and broke all audio control."""
    return subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                            preexec_fn=_die_with_parent)


def output(cmd, timeout=2):
    try:
        return subprocess.run(["sh", "-c", cmd], capture_output=True, text=True,
                              timeout=timeout).stdout.strip()
    except (subprocess.TimeoutExpired, OSError):
        return ""


def icon_image(gicon_or_name, size):
    if isinstance(gicon_or_name, str) and gicon_or_name.startswith("/"):
        gicon_or_name = Gio.FileIcon.new(Gio.File.new_for_path(gicon_or_name))
    if isinstance(gicon_or_name, str):
        img = Gtk.Image.new_from_icon_name(gicon_or_name, Gtk.IconSize.DIALOG)
    elif gicon_or_name is not None:
        img = Gtk.Image.new_from_gicon(gicon_or_name, Gtk.IconSize.DIALOG)
    else:
        img = Gtk.Image.new_from_icon_name("application-x-executable", Gtk.IconSize.DIALOG)
    img.set_pixel_size(size)
    return img


def first_icon(*names):
    theme = Gtk.IconTheme.get_default()
    for n in names:
        if theme.has_icon(n):
            return n
    return names[-1]


# --------------------------------------------------------------------------- windows

def make_transparent(win):
    visual = win.get_screen().get_rgba_visual()
    if visual:
        win.set_visual(visual)
    win.set_app_paintable(True)


class Overlay(Gtk.Window):
    """Full-screen transparent layer surface holding one panel.

    Clicking outside the panel or pressing Escape hides it. Subclasses fill
    self.panel and may override on_show().
    """

    SLIDE = 14         # px a panel travels while dropping in
    GLOW_RADIUS = 150  # px of the cursor light on the glass
    GLOW_REACH = 90    # px outside the panel at which the light starts to appear

    def __init__(self, app, namespace, halign=Gtk.Align.CENTER, valign=Gtk.Align.START,
                 margins=(0, 0, 0, 0), dim=0.0, keyboard=GtkLayerShell.KeyboardMode.EXCLUSIVE):
        super().__init__(application=app)
        self.app = app
        self.dim = dim
        make_transparent(self)
        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, namespace)
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        for edge in (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.BOTTOM,
                     GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
            GtkLayerShell.set_anchor(self, edge, True)
        GtkLayerShell.set_exclusive_zone(self, -1)
        GtkLayerShell.set_keyboard_mode(self, keyboard)

        self.panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.panel.set_halign(halign)
        self.panel.set_valign(valign)
        top, right, bottom, left = margins
        self.panel.set_margin_top(top)
        self.panel.set_margin_end(right)
        self.panel.set_margin_bottom(bottom)
        self.panel.set_margin_start(left)
        self.add(self.panel)

        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.connect("draw", self._draw)
        self.connect("button-press-event", self._on_press)
        self.connect("key-press-event", self._on_key)
        self.connect("delete-event", lambda *_: self.hide() or True)
        self._anim_tick = 0
        self._progress = 0.0
        self._base_top = top
        self._slide = 0 if valign == Gtk.Align.FILL else self.SLIDE

        # Effects, opted into by subclasses: cursor light on the glass, hover shading, staggered entrance
        self.glow = False
        self.corner_radius = 20
        self.hover_targets = []
        self.stagger = False
        self._fx_tick = 0
        self._mouse = None
        self._glow_alpha = 0.0
        self._glow_box = None
        self.connect_after("draw", self._draw_fx)

    def _draw(self, _w, cr):
        cr.set_source_rgba(0, 0, 0, self.dim * self.panel.get_opacity())
        cr.set_operator(1)  # cairo.OPERATOR_SOURCE
        cr.paint()
        cr.set_operator(2)  # OVER
        return False

    def _on_press(self, _w, ev):
        alloc = self.panel.get_allocation()
        if not (alloc.x <= ev.x <= alloc.x + alloc.width and alloc.y <= ev.y <= alloc.y + alloc.height):
            self.close_panel()
            return True
        return False

    def _on_key(self, _w, ev):
        if ev.keyval == Gdk.KEY_Escape:
            self.close_panel()
            return True
        return self.on_key(ev)

    def on_key(self, ev):
        return False

    def on_show(self):
        pass

    def stagger_rows(self):
        """The sections that fade in one after another (default: the panel's visible children)."""
        return [c for c in self.panel.get_children() if c.get_visible()]

    def toggle(self):
        if self.get_visible():
            self.close_panel()
        else:
            self.open_panel()

    def open_panel(self):
        self.on_show()
        self._set_progress(0.0)
        self.show_all()
        self.present()
        self._animate(1.0, ms=200)
        if (self.glow or self.hover_targets) and not self._fx_tick:
            self._glow_alpha, self._mouse = 0.0, None
            self._fx_tick = self.add_tick_callback(self._fx_frame)

    def close_panel(self):
        if self.get_visible():
            self._animate(0.0, then=self.hide, ms=130)

    def _set_progress(self, p):
        """0 = hidden (transparent, raised by SLIDE px), 1 = fully shown in place."""
        self._progress = p
        self.panel.set_opacity(p)
        if self.stagger:
            # sections fade in one after another (and leave together)
            rows = self.stagger_rows()
            delay = min(0.07, 0.45 / max(len(rows), 1))
            span = max(1.0 - delay * (len(rows) - 1), 0.2)
            for i, row in enumerate(rows):
                row.set_opacity(min(1.0, max(0.0, (p - i * delay) / span)))
        if self._slide:
            self.panel.set_margin_top(max(0, round(self._base_top - self._slide * (1 - p))))
        self.queue_draw()

    # ------------------------------------------------------------------ cursor light + hover

    def _panel_rect(self):
        coords = self.panel.translate_coordinates(self, 0, 0)
        if not coords:
            return None
        return coords[0], coords[1], self.panel.get_allocated_width(), self.panel.get_allocated_height()

    def _fx_frame(self, _widget, _clock):
        if not self.get_visible():
            self._fx_tick = 0
            if self._glow_box:
                self.queue_draw()
            return False
        win = self.get_window()
        pointer = Gdk.Display.get_default().get_default_seat().get_pointer()
        _w, mx, my, _mask = win.get_device_position(pointer)
        rect = self._panel_rect()
        if rect is None:
            return True
        x, y, w, h = rect
        # distance from the cursor to the panel (0 inside)
        dx = max(x - mx, 0, mx - (x + w))
        dy = max(y - my, 0, my - (y + h))
        target = max(0.0, 1.0 - (dx * dx + dy * dy) ** 0.5 / self.GLOW_REACH) if self.glow else 0.0
        self._glow_alpha += (target - self._glow_alpha) * 0.18
        moved = self._mouse != (mx, my)
        self._mouse = (mx, my)
        if self.glow and (moved or abs(target - self._glow_alpha) > 0.003):
            r = self.GLOW_RADIUS
            box = (int(mx - r - 2), int(my - r - 2), int(2 * r + 4), int(2 * r + 4))
            for b in (self._glow_box, box):
                if b:
                    self.queue_draw_area(*b)
            # the rim light runs along the whole border, so repaint the panel outline too
            self.queue_draw_area(int(x) - 2, int(y) - 2, int(w) + 4, int(h) + 4)
            self._glow_box = box
        for target_widget in self.hover_targets:
            if not target_widget.get_visible():
                continue
            c = target_widget.translate_coordinates(self, 0, 0)
            inside = bool(c) and c[0] <= mx < c[0] + target_widget.get_allocated_width() \
                and c[1] <= my < c[1] + target_widget.get_allocated_height()
            ctx = target_widget.get_style_context()
            if inside != ctx.has_class("hover"):
                (ctx.add_class if inside else ctx.remove_class)("hover")
        return True

    def _rounded(self, cr, x, y, w, h, r):
        import math
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()

    def _draw_fx(self, _w, cr):
        """Drawn above the panel: a soft light under the cursor, kept inside the glass, plus a rim highlight."""
        if not self.glow or self._mouse is None or self._glow_alpha < 0.01:
            return False
        rect = self._panel_rect()
        if rect is None:
            return False
        paint_glow(cr, rect, self._mouse, self._glow_alpha * self.panel.get_opacity(),
                   self.corner_radius, self.GLOW_RADIUS)
        return False

    def _animate(self, target, then=None, ms=180):
        """Frame-clock driven: ease-out when appearing, quicker ease-in when leaving."""
        if self._anim_tick:
            self.remove_tick_callback(self._anim_tick)
        start, t0 = self._progress, [None]
        appearing = target > start

        def tick(_widget, clock):
            now = clock.get_frame_time()
            if t0[0] is None:
                t0[0] = now
            t = min(1.0, (now - t0[0]) / (ms * 1000))
            eased = 1 - (1 - t) ** 3 if appearing else t * t
            self._set_progress(start + (target - start) * eased)
            if t >= 1.0:
                self._anim_tick = 0
                if then:
                    then()
                return False
            return True
        self._anim_tick = self.add_tick_callback(tick)


def paint_glow(cr, rect, mouse, alpha, corner, radius=150):
    """Liquid Glass light: a soft glow under the cursor kept inside the glass, plus a rim highlight
    where the edge is nearest the cursor. rect = (x, y, w, h) of the glass in cr's coordinates."""
    import cairo
    import math

    def rounded(x, y, w, h, r):
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()
    x, y, w, h = rect
    mx, my = mouse
    cr.save()
    rounded(x, y, w, h, corner)
    cr.clip()
    light = cairo.RadialGradient(mx, my, 0, mx, my, radius)
    light.add_color_stop_rgba(0.0, 1, 1, 1, 0.08 * alpha)
    light.add_color_stop_rgba(0.45, 1, 1, 1, 0.03 * alpha)
    light.add_color_stop_rgba(1.0, 1, 1, 1, 0.0)
    cr.set_source(light)
    cr.paint()
    cr.restore()
    rim = cairo.RadialGradient(mx, my, 0, mx, my, radius * 1.2)
    rim.add_color_stop_rgba(0.0, 1, 1, 1, 0.30 * alpha)
    rim.add_color_stop_rgba(1.0, 1, 1, 1, 0.0)
    rounded(x + 0.5, y + 0.5, w - 1, h - 1, corner)
    cr.set_source(rim)
    cr.set_line_width(1.2)
    cr.stroke()


def glass(widget, *classes):
    ctx = widget.get_style_context()
    ctx.add_class("glass")
    for c in classes:
        ctx.add_class(c)
    return widget
