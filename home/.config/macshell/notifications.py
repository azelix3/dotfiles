"""Notifications: macshell is the desktop's notification server (org.freedesktop.Notifications).

New notifications slide in from the right as glass banners under the menu bar. The Notification
Center is a Control-Center-style panel (same glass, cursor light, hover shading and staggered
entrance) that slides in from the right edge and is only as tall as its notifications. Do Not
Disturb lives in ~/.cache/macshell/dnd ("1" = on) so System Settings can read it too."""
import json
import math
import os
import re
import time

from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, GtkLayerShell, Pango

from common import Overlay, glass, icon_image, make_transparent, paint_glow, run
from controlcenter import flat_button

CACHE = os.path.expanduser("~/.cache/macshell")
DND_FILE = os.path.join(CACHE, "dnd")
STORE = os.path.join(CACHE, "notifications.json")
TIMEOUT = (4, 6, 0)   # banner seconds for low / normal / critical (0 = until dismissed)
MAX_BANNERS = 3
KEEP = 50             # notifications kept in the Notification Center
WIDTH = 360
PATH = "/org/freedesktop/Notifications"
NAME = "org.freedesktop.Notifications"

IFACE = """<node><interface name="org.freedesktop.Notifications">
  <method name="GetCapabilities"><arg direction="out" type="as"/></method>
  <method name="Notify">
    <arg direction="in" type="s"/><arg direction="in" type="u"/><arg direction="in" type="s"/>
    <arg direction="in" type="s"/><arg direction="in" type="s"/><arg direction="in" type="as"/>
    <arg direction="in" type="a{sv}"/><arg direction="in" type="i"/><arg direction="out" type="u"/>
  </method>
  <method name="CloseNotification"><arg direction="in" type="u"/></method>
  <method name="GetServerInformation">
    <arg direction="out" type="s"/><arg direction="out" type="s"/>
    <arg direction="out" type="s"/><arg direction="out" type="s"/>
  </method>
  <signal name="NotificationClosed"><arg type="u"/><arg type="u"/></signal>
  <signal name="ActionInvoked"><arg type="u"/><arg type="s"/></signal>
</interface></node>"""

EXPIRED, DISMISSED, CLOSED = 1, 2, 3


def ease_out(t):
    return 1 - (1 - t) ** 3


def animate(widget, ms, step, then=None):
    """Drive step(t) for t in 0..1 off the widget's frame clock."""
    t0 = [None]

    def tick(_w, clock):
        now = clock.get_frame_time()
        if t0[0] is None:
            t0[0] = now
        t = min(1.0, (now - t0[0]) / (ms * 1000))
        step(t)
        if t >= 1.0:
            if then:
                then()
            return False
        return True
    if widget.get_mapped():
        return widget.add_tick_callback(tick)
    step(1.0)
    if then:
        then()
    return 0


def to_markup(body):
    """Notification bodies may carry a little HTML: keep what Pango understands, escape the rest."""
    body = re.sub(r"<br\s*/?>", "\n", body or "")
    body = re.sub(r"<img[^>]*>|</?a\b[^>]*>", "", body)
    try:
        Pango.parse_markup(body, -1, "\0")
        return body.strip()
    except GLib.Error:
        return GLib.markup_escape_text(body.strip())


def relative(ts):
    d = time.time() - ts
    if d < 60:
        return "now"
    if d < 3600:
        return f"{int(d // 60)}m ago"
    if d < 86400 and time.localtime(ts).tm_mday == time.localtime().tm_mday:
        return time.strftime("%H:%M", time.localtime(ts))
    return time.strftime("%b %-d", time.localtime(ts))


class Note:
    FIELDS = ("id", "app", "icon", "image_path", "summary", "body", "urgency", "time", "desktop")

    def __init__(self, **kw):
        self.id = kw.get("id", 0)
        self.app = kw.get("app", "")
        self.icon = kw.get("icon", "")
        self.image_path = kw.get("image_path", "")
        self.image = None           # pixbuf from image-data (not persisted)
        self.summary = kw.get("summary", "")
        self.body = kw.get("body", "")
        self.actions = []           # [(key, label)]; gone after a restart, the app can't hear us then
        self.urgency = kw.get("urgency", 1)
        self.time = kw.get("time", time.time())
        self.desktop = kw.get("desktop", "")
        self.transient = False

    def dump(self):
        return {k: getattr(self, k) for k in self.FIELDS}


class RoundPicture(Gtk.DrawingArea):
    """A picture (avatar, cover art) cropped to a rounded square."""

    def __init__(self, pixbuf, size):
        super().__init__()
        self.pixbuf = pixbuf
        self.set_size_request(size, size)
        self.connect("draw", self._draw)

    def _draw(self, w, cr):
        s = w.get_allocated_width()
        pw, ph = self.pixbuf.get_width(), self.pixbuf.get_height()
        r = s * 0.22
        cr.new_sub_path()
        cr.arc(s - r, r, r, -math.pi / 2, 0)
        cr.arc(s - r, s - r, r, 0, math.pi / 2)
        cr.arc(r, s - r, r, math.pi / 2, math.pi)
        cr.arc(r, r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()
        cr.clip()
        k = max(s / pw, s / ph)
        cr.scale(k, k)
        Gdk.cairo_set_source_pixbuf(cr, self.pixbuf, (s / k - pw) / 2, (s / k - ph) / 2)
        cr.paint()
        return False


def picture(note, size=36):
    pix = note.image
    path = note.image_path or note.icon
    if pix is None and path.startswith(("/", "file://")):
        try:
            pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(path.replace("file://", "", 1), size * 3, size * 3, True)
        except GLib.Error:
            pix = None
    if pix is not None:
        return RoundPicture(pix, size)
    theme = Gtk.IconTheme.get_default()
    for name in (note.image_path, note.icon):
        if name and not name.startswith(("/", "file://")) and theme.has_icon(name):
            return icon_image(name, size)
    for entry in (note.desktop, note.app.lower(), note.app.lower().replace(" ", "-")):
        if not entry:
            continue
        try:
            info = Gio.DesktopAppInfo.new(entry + ".desktop")
        except TypeError:
            info = None
        if info and info.get_icon():
            return icon_image(info.get_icon(), size)
    return icon_image("preferences-system-notifications", size)


class Card(Gtk.Revealer):
    """One notification: icon, title, time (a close button while hovered), body and action buttons.

    The Revealer collapses the card's height when it leaves, so the ones below glide up."""

    def __init__(self, center, note, banner=False):
        super().__init__(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN, transition_duration=220)
        self.center, self.banner = center, banner
        self.events = Gtk.EventBox(visible_window=False)
        self.events.add_events(Gdk.EventMask.ENTER_NOTIFY_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK
                               | Gdk.EventMask.BUTTON_RELEASE_MASK)
        self.tile = glass(Gtk.Box(spacing=10), *(("notif-banner",) if banner else ("cc-tile", "notif-card")))
        self.tile.set_size_request(WIDTH - (0 if banner else 24), -1)
        self.tile.set_margin_bottom(8)
        self.events.add(self.tile)
        self.add(self.events)
        self.events.connect("enter-notify-event", self._enter)
        self.events.connect("leave-notify-event", self._leave)
        self.events.connect("button-release-event", self._click)
        self.leaving = False
        self.hovered = False
        self.timer = 0
        self.fill(note)

    def fill(self, note):
        self.note = note
        for child in self.tile.get_children():
            self.tile.remove(child)
        pic = picture(note)
        pic.set_valign(Gtk.Align.START)
        self.tile.pack_start(pic, False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        head = Gtk.Box(spacing=6)
        title = Gtk.Label(label=note.summary or note.app or "Notification", xalign=0)
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.get_style_context().add_class("cc-title")
        head.pack_start(title, True, True, 0)
        self.corner = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=120)
        self.time = Gtk.Label(label=relative(note.time), xalign=1)
        self.time.get_style_context().add_class("notif-time")
        close = flat_button("notif-close", icon_image("window-close-symbolic", 10))
        close.set_valign(Gtk.Align.CENTER)
        close.connect("clicked", lambda *_: self.center.dismiss(self.note.id))
        self.corner.add_named(self.time, "time")
        self.corner.add_named(close, "close")
        self.corner.set_hhomogeneous(False)
        head.pack_end(self.corner, False, False, 0)
        text.pack_start(head, False, False, 0)
        if note.body:
            body = Gtk.Label(xalign=0)
            body.set_markup(to_markup(note.body))
            body.set_line_wrap(True)
            body.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            body.set_lines(3 if self.banner else 4)
            body.set_ellipsize(Pango.EllipsizeMode.END)
            body.set_max_width_chars(34)
            body.get_style_context().add_class("notif-body")
            text.pack_start(body, False, False, 0)
        buttons = [(k, label) for k, label in note.actions if k != "default" and label]
        if buttons:
            row = Gtk.Box(spacing=6, homogeneous=True)
            row.set_margin_top(6)
            for key, label in buttons[:3]:
                b = flat_button("cc-seg", label=label)
                b.connect("clicked", lambda _b, k=key: self.center.invoke(self.note.id, k))
                row.pack_start(b, True, True, 0)
            text.pack_start(row, False, False, 0)
        self.tile.pack_start(text, True, True, 0)
        self.tile.show_all()

    def _enter(self, _w, ev):
        self.corner.set_visible_child_name("close")
        if self.banner:
            self._hover(True)
            if self.timer:
                GLib.source_remove(self.timer)
                self.timer = 0
        return False

    def _hover(self, on):
        """Banners light up like Control Center tiles (in the panel, the Overlay does this)."""
        self.hovered = on
        ctx = self.tile.get_style_context()
        (ctx.add_class if on else ctx.remove_class)("hover")
        self.center.banners.wake()

    def _leave(self, _w, ev):
        if ev.detail == Gdk.NotifyType.INFERIOR:
            return False  # moved onto the close button, still inside
        self.corner.set_visible_child_name("time")
        if self.banner:
            self._hover(False)
        if self.banner and not self.leaving and TIMEOUT[self.note.urgency]:
            self.center.banners.arm(self, 2)  # hovering paused it; leave a moment to read
        return False

    def _click(self, _w, ev):
        if ev.button == 1:
            self.center.activate(self.note.id)
        return False


class Banners(Gtk.Window):
    """Stack of banners at the top right. Each one slides in from the right edge."""

    SLIDE = 48

    def __init__(self, center):
        super().__init__(application=center.app)
        self.center = center
        make_transparent(self)
        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "macshell-notifications")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.RIGHT, True)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, 6)
        # the window reaches SLIDE px past the screen edge: banners start out there and glide in
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.RIGHT, 8 - self.SLIDE)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)
        self.connect("draw", self._clear)
        self.connect_after("draw", self._draw_fx)
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(self.box)
        self.cards = {}
        self._fx = 0
        self._glow = 0.0
        self._mouse = None

    # ------------------------------------------------------------------ cursor light (as in the Control Center)

    def wake(self):
        if not self._fx and self.get_mapped():
            self._fx = self.add_tick_callback(self._fx_frame)

    def _fx_frame(self, _w, _clock):
        hovered = any(c.hovered and not c.leaving for c in self.cards.values())
        win = self.get_window()
        if hovered and win:
            pointer = Gdk.Display.get_default().get_default_seat().get_pointer()
            _win, mx, my, _mask = win.get_device_position(pointer)
            self._mouse = (mx, my)
        self._glow += ((1.0 if hovered else 0.0) - self._glow) * 0.18
        self.queue_draw()
        if not hovered and self._glow < 0.01:
            self._glow, self._fx = 0.0, 0
            return False
        return True

    def _draw_fx(self, _w, cr):
        if self._mouse is None or self._glow < 0.01:
            return False
        for card in list(self.cards.values()):
            c = card.tile.translate_coordinates(self, 0, 0)
            if c:
                rect = (c[0], c[1], card.tile.get_allocated_width(), card.tile.get_allocated_height())
                paint_glow(cr, rect, self._mouse, self._glow * card.tile.get_opacity(), 20)
        return False

    def _clear(self, _w, cr):
        cr.set_operator(1)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(2)
        return False

    def _place(self, card, x):
        """x = how far (px) the banner still is from its resting place, towards the right."""
        x = round(x)
        card.tile.set_margin_start(x)
        card.tile.set_margin_end(self.SLIDE - x)

    def push(self, note):
        card = self.cards.get(note.id)
        if card and not card.leaving:
            card.fill(note)
            self.arm(card)
            return
        card = Card(self.center, note, banner=True)
        self.cards[note.id] = card
        self._place(card, self.SLIDE)
        # never fully transparent: the compositor stops sending frames to an invisible surface,
        # which would freeze the animations before they start
        card.tile.set_opacity(0.02)
        self.box.pack_start(card, False, False, 0)
        self.box.reorder_child(card, 0)
        if not self.get_visible():
            # first banner: open at full height (nothing below it to push down)
            card.set_transition_duration(0)
            card.set_reveal_child(True)
            card.set_transition_duration(220)
        self.show_all()
        card.set_reveal_child(True)

        def step(t):
            e = ease_out(t)
            self._place(card, self.SLIDE * (1 - e))
            card.tile.set_opacity(max(0.02, e))
        animate(card, 320, step)
        live = [c for c in self.box.get_children() if not c.leaving]
        for old in live[MAX_BANNERS:]:
            self.retire(old.note.id)
        self.arm(card)

    def arm(self, card, seconds=None):
        if card.timer:
            GLib.source_remove(card.timer)
            card.timer = 0
        seconds = seconds or TIMEOUT[card.note.urgency]
        if seconds:
            card.timer = GLib.timeout_add_seconds(seconds, lambda: self.retire(card.note.id) or False)

    def retire(self, nid, slide=True):
        """Banner leaves (the notification itself stays in the Notification Center)."""
        card = self.cards.pop(nid, None)
        if card is None or card.leaving:
            return
        card.leaving = True
        card.hovered = False
        if card.timer:
            GLib.source_remove(card.timer)
            card.timer = 0

        def collapse():
            card.set_reveal_child(False)
            GLib.timeout_add(240, lambda: (card.destroy(), self._maybe_hide()) and False)

        def step(t):
            e = t * t
            if slide:
                self._place(card, self.SLIDE * e)
            card.tile.set_opacity(1 - e)
        animate(card, 200, step, collapse)

    def _maybe_hide(self):
        if not self.box.get_children():
            self.hide()

    def clear(self):
        for nid in list(self.cards):
            self.retire(nid)


class NotificationCenter(Overlay):
    """The panel: header with Clear All, then the notifications, newest first.

    The panel sits in a Gtk.Layout so it can start beyond the screen edge and slide in."""

    SLIDE_X = 60

    def __init__(self, center):
        super().__init__(center.app, "macshell-notification-center", halign=Gtk.Align.START,
                         keyboard=GtkLayerShell.KeyboardMode.ON_DEMAND)
        self.center = center
        self.glow, self.stagger, self.corner_radius = True, True, 26
        self._slide = 0  # we slide sideways ourselves
        self.remove(self.panel)
        self.layout = Gtk.Layout()
        self.layout.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.layout.get_style_context().add_class("nc-layout")
        self.layout.put(self.panel, 0, 36)
        self.add(self.layout)
        glass(self.panel, "cc-panel", "nc-panel")
        self.panel.set_spacing(8)

        head = Gtk.Box(spacing=8)
        title = Gtk.Label(label="Notifications", xalign=0)
        title.get_style_context().add_class("nc-title")
        head.pack_start(title, True, True, 0)
        self.clear_btn = flat_button("cc-seg", label="Clear All")
        self.clear_btn.get_style_context().add_class("nc-clear")
        self.clear_btn.connect("clicked", lambda *_: self.center.clear())
        head.pack_end(self.clear_btn, False, False, 0)
        self.clear_btn.set_no_show_all(True)
        self.head = head
        self.panel.pack_start(head, False, False, 0)

        self.empty = glass(Gtk.Box(), "cc-tile", "nc-empty")
        self.empty.set_size_request(WIDTH - 24, -1)
        msg = Gtk.Label(label="No Notifications")
        msg.get_style_context().add_class("cc-sub")
        self.empty.set_center_widget(msg)
        self.panel.pack_start(self.empty, False, False, 0)

        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroll.set_propagate_natural_height(True)
        self.list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.scroll.add(self.list)
        self.panel.pack_start(self.scroll, False, False, 0)
        self.cards = {}
        self._max_h = 400
        self._follow_until = 0
        for w in (self.empty, self.scroll):
            w.show_all()
            w.set_no_show_all(True)

    # ------------------------------------------------------------------ content

    def on_show(self):
        for card in self.list.get_children():
            card.destroy()
        self.cards = {}
        for note in self.center.notes:
            card = Card(self.center, note)
            card.set_transition_duration(0)
            card.set_reveal_child(True)
            card.set_transition_duration(220)
            self.list.pack_start(card, False, False, 0)
            self.cards[note.id] = card
        geo = self.get_display().get_monitor(0).get_geometry() if self.get_display().get_n_monitors() else None
        if geo:
            self._max_h = max(200, geo.height - 36 - 64 - 60)
        self.scroll.set_min_content_height(-1)
        self.scroll.set_max_content_height(self._max_h)
        self._sync()
        self._fit()

    def _sync(self):
        has = bool(self.cards)
        self.empty.set_visible(not has)
        self.scroll.set_visible(has)
        self.clear_btn.set_visible(has)
        self.list.show_all()
        self.hover_targets = [c.tile for c in self.cards.values()] + ([] if has else [self.empty])

    def _fit(self):
        """The Layout gives the panel only its minimum size, so make the list ask for its full height
        (up to the screen), and keep doing so while cards glide in or out."""
        nat = self.list.get_preferred_height()[1]
        self.scroll.set_min_content_height(max(1, min(nat, self._max_h)))

    def _follow(self, ms=500):
        self._follow_until = GLib.get_monotonic_time() + ms * 1000

        def tick(*_):
            self._fit()
            return GLib.get_monotonic_time() < self._follow_until
        self.list.add_tick_callback(tick)

    def stagger_rows(self):
        cards = [c for c in self.list.get_children()][:8]
        return [self.head] + (cards if cards else [self.empty])

    def insert(self, note):
        """A notification arrived (or was replaced) while the panel is open."""
        card = self.cards.get(note.id)
        if card:
            card.fill(note)
            return
        card = Card(self.center, note)
        self.cards[note.id] = card
        self.list.pack_start(card, False, False, 0)
        self.list.reorder_child(card, 0)
        self._sync()
        card.set_reveal_child(True)
        self._follow()

    def drop(self, nid, delay=0):
        card = self.cards.pop(nid, None)
        if card is None:
            return

        def go():
            def step(t):
                e = t * t
                card.tile.set_opacity(1 - e)
                card.tile.set_margin_start(round(40 * e))
            animate(card, 160, step, lambda: (card.set_reveal_child(False), self._follow()))
            GLib.timeout_add(160 + 240, lambda: (card.destroy(), self._sync()) and False)
            return False
        if delay:
            GLib.timeout_add(delay, go)
        else:
            go()

    # ------------------------------------------------------------------ motion

    def _set_progress(self, p):
        super()._set_progress(p)
        width = self.layout.get_allocated_width()
        if width <= 1:
            geo = self.get_display().get_monitor(0).get_geometry()
            width = geo.width
        pw = max(self.panel.get_allocated_width(), self.panel.get_preferred_width()[1])
        x = width - pw - 8 + self.SLIDE_X * (1 - p)
        self.layout.move(self.panel, round(x), 36)


class Notifications:
    """Owns the D-Bus name, the list of notifications, Do Not Disturb, banners and the panel."""

    def __init__(self, app):
        self.app = app
        self.notes = []
        self.next_id = 1
        self.conn = None
        self._load()
        self.banners = Banners(self)
        self.panel = NotificationCenter(self)
        os.makedirs(CACHE, exist_ok=True)
        run("pkill -x swaync")  # we are the notification server now
        Gio.bus_own_name(Gio.BusType.SESSION, NAME,
                         Gio.BusNameOwnerFlags.ALLOW_REPLACEMENT | Gio.BusNameOwnerFlags.REPLACE,
                         self._bus_acquired, None, None)
        GLib.timeout_add_seconds(30, self._tick)
        # Opening or focusing any window closes the Notification Center, like clicking elsewhere
        app.ipc.subscribe(["window"], self._on_window)

    # ------------------------------------------------------------------ D-Bus

    def _bus_acquired(self, conn, _name):
        self.conn = conn
        node = Gio.DBusNodeInfo.new_for_xml(IFACE)
        conn.register_object(PATH, node.interfaces[0], self._call, None, None)

    def _call(self, _conn, _sender, _path, _iface, method, params, inv):
        if method == "GetCapabilities":
            inv.return_value(GLib.Variant("(as)", (["body", "body-markup", "actions", "icon-static",
                                                     "persistence"],)))
        elif method == "GetServerInformation":
            inv.return_value(GLib.Variant("(ssss)", ("macshell", "macshell", "1.0", "1.2")))
        elif method == "CloseNotification":
            nid = params.get_child_value(0).get_uint32()
            inv.return_value(None)
            self.remove(nid, CLOSED)
        elif method == "Notify":
            inv.return_value(GLib.Variant("(u)", (self._notify(params),)))
        else:
            inv.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)

    def _notify(self, params):
        # never params.unpack(): it turns image-data (6.5 MB for a Tidal cover) into a Python
        # list of ints, which blocks the main loop for ~10 s
        app, replaces, icon, summary, body, actions, _hints, timeout = (
            params.get_child_value(i).unpack() if i != 6 else None for i in range(8))
        hints = params.get_child_value(6)

        def hint(*names):
            for n in names:
                v = hints.lookup_value(n, None)
                if v is not None:
                    return v
            return None
        old = next((n for n in self.notes if n.id == replaces), None) if replaces else None
        if old is None and self._is_player(app, hint("desktop-entry")):
            # music players post one notification per track: keep only the latest ("now playing")
            key = self._norm(app)
            old = next((n for n in self.notes if self._norm(n.app) == key), None)
            for extra in [n for n in self.notes if self._norm(n.app) == key and n is not old]:
                self.remove(extra.id, CLOSED)
        note = Note(id=old.id if old else self._new_id(), app=app, icon=icon or "",
                    summary=summary, body=body)
        note.actions = list(zip(actions[::2], actions[1::2]))
        urgency = hint("urgency")
        note.urgency = min(2, urgency.unpack()) if urgency is not None else 1
        for key in ("image-path", "image_path"):
            v = hint(key)
            if v is not None:
                note.image_path = v.unpack()
        de = hint("desktop-entry")
        note.desktop = de.unpack() if de is not None else ""
        tr = hint("transient")
        note.transient = bool(tr.unpack()) if tr is not None else False
        img = hint("image-data", "image_data", "icon_data")
        if img is not None and img.n_children() == 7:
            try:
                w, h, stride, alpha, bps = (img.get_child_value(i).unpack() for i in range(5))
                pix = GdkPixbuf.Pixbuf.new_from_bytes(img.get_child_value(6).get_data_as_bytes(),
                                                      GdkPixbuf.Colorspace.RGB, alpha, bps, w, h, stride)
                # shrink once (as picture() does for files) so drawing it stays cheap
                k = min(1.0, 108 / max(w, h))
                note.image = pix.scale_simple(max(1, round(w * k)), max(1, round(h * k)),
                                              GdkPixbuf.InterpType.BILINEAR) if k < 1 else pix
            except (GLib.Error, TypeError, ValueError):
                note.image = None
        if old:
            self.notes[self.notes.index(old)] = note
        elif not note.transient:
            self.notes.insert(0, note)
            for gone in self.notes[KEEP:]:
                self.remove(gone.id, EXPIRED)
        self._save()

        if self.panel.get_visible():
            if not note.transient:
                self.panel.insert(note)
        elif not self.dnd or note.urgency == 2:
            self.banners.push(note)
            if timeout > 0 and note.urgency < 2:
                card = self.banners.cards.get(note.id)
                if card:
                    self.banners.arm(card, max(2, round(timeout / 1000)))
        return note.id

    PLAYER_WORDS = ("tidal", "spotify", "music", "player", "rhythmbox", "lollypop", "amberol", "cider",
                    "deezer", "elisa", "strawberry", "clementine", "audacious", "quodlibet", "mpd", "vlc")

    @staticmethod
    def _norm(name):
        return "".join(c for c in (name or "").lower() if c.isalnum())

    def _is_player(self, app, desktop_hint):
        """Is this app a media player? Matches the running MPRIS players, or a known player name."""
        names = [self._norm(app)]
        if desktop_hint is not None:
            names.append(self._norm(desktop_hint.unpack()))
        now = time.monotonic()
        if now - getattr(self, "_players_at", -99) > 10:
            from common import output
            self._players = [self._norm(p.split(".")[0]) for p in output("playerctl -l 2>/dev/null", 1).split()]
            self._players_at = now
        for n in filter(None, names):
            if any(p and (p in n or n in p) for p in self._players) or any(w in n for w in self.PLAYER_WORDS):
                return True
        return False

    def _new_id(self):
        nid = self.next_id
        self.next_id += 1
        return nid

    def _emit(self, signal, sig, args):
        if self.conn:
            self.conn.emit_signal(None, PATH, NAME, signal, GLib.Variant(sig, args))

    # ------------------------------------------------------------------ user actions

    def remove(self, nid, reason=DISMISSED, delay=0):
        self.notes = [n for n in self.notes if n.id != nid]
        self.banners.retire(nid)
        self.panel.drop(nid, delay)
        self._emit("NotificationClosed", "(uu)", (nid, reason))
        self._save()

    def dismiss(self, nid):
        self.remove(nid, DISMISSED)

    def invoke(self, nid, key):
        self._emit("ActionInvoked", "(us)", (nid, key))
        self.remove(nid, DISMISSED)

    def activate(self, nid):
        """Click on a notification: its default action if it has one, else bring its app forward."""
        note = next((n for n in self.notes if n.id == nid), None) or \
            next((c.note for c in self.banners.cards.values() if c.note.id == nid), None)
        if note is None:
            return
        if any(k == "default" for k, _ in note.actions):
            self.invoke(nid, "default")
        else:
            app_id = note.desktop or note.app
            if app_id:
                q = GLib.shell_quote(f'[app_id="(?i)^{re.escape(app_id)}$"] focus')
                run(f"swaymsg {q}")
            self.remove(nid, DISMISSED)
        if self.panel.get_visible():
            self.panel.close_panel()

    def clear(self):
        for i, note in enumerate(list(self.notes)):
            self.remove(note.id, DISMISSED, delay=i * 35 if i < 10 else 350)

    def toggle_panel(self):
        if not self.panel.get_visible():
            self.banners.clear()  # banners make way for the panel, like macOS
        self.app.show_only(self.panel)

    @property
    def dnd(self):
        try:
            with open(DND_FILE) as f:
                return f.read().strip() == "1"
        except OSError:
            return False

    def set_dnd(self, on):
        with open(DND_FILE, "w") as f:
            f.write("1" if on else "0")
        if on:
            self.banners.clear()

    # ------------------------------------------------------------------ housekeeping

    _focused = None

    def _on_window(self, _kind, data):
        if not isinstance(data, dict):
            return False
        change, con = data.get("change"), (data.get("container") or {}).get("id")
        # sway re-sends focus for the same window when our panel takes the keyboard: only a
        # different window (or a new one) means the user went somewhere else
        moved = change == "new" or (change == "focus" and self._focused is not None and con != self._focused)
        if change == "focus":
            self._focused = con
        if moved and self.panel.get_visible():
            self.panel.close_panel()
        return False

    def _tick(self):
        cards = list(self.banners.cards.values()) + (list(self.panel.cards.values()) if self.panel.get_visible() else [])
        for card in cards:
            card.time.set_text(relative(card.note.time))
        return True

    def _load(self):
        try:
            with open(STORE) as f:
                self.notes = [Note(**{k: d[k] for k in Note.FIELDS if k in d}) for d in json.load(f)][:KEEP]
        except (OSError, ValueError, TypeError):
            self.notes = []
        self.next_id = max((n.id for n in self.notes), default=0) + 1

    def _save(self):
        try:
            os.makedirs(CACHE, exist_ok=True)
            with open(STORE + ".tmp", "w") as f:
                json.dump([n.dump() for n in self.notes], f)
            os.replace(STORE + ".tmp", STORE)
        except OSError:
            pass
