"""Alt+Tab window switcher: the 5 most recently used windows, from every workspace.

Sway binds Alt+Tab / Alt+Shift+Tab to `switcher:next` / `switcher:prev`. The first press opens the
panel (with the keyboard, so we see Alt being released) on the previous window; each further press
moves the selection; letting go of Alt focuses the selected window (sway switches workspace for us).
A quick Alt+Tab tap flips to the previous window without the panel ever showing: it only fades in
after SHOW_DELAY ms. Escape or a click outside cancels; clicking a window picks it.

Recency comes from sway's window focus events, so it spans workspaces."""
from gi.repository import Gdk, GLib, Gtk, GtkLayerShell, Pango

from common import Overlay, glass, iter_windows, window_ident

MAX_WINDOWS = 5
SHOW_DELAY = 110    # ms before the panel appears (quick taps never show it)
ICON = 64


class Switcher(Overlay):
    def __init__(self, app, ipc, apps):
        super().__init__(app, "macshell-switcher", valign=Gtk.Align.CENTER,
                         keyboard=GtkLayerShell.KeyboardMode.EXCLUSIVE)
        self.ipc, self.apps = ipc, apps
        self._slide = 0
        self.corner_radius = 26
        glass(self.panel, "switcher-panel")
        self.row = Gtk.Box(spacing=6)
        self.row.set_halign(Gtk.Align.CENTER)
        self.panel.pack_start(self.row, False, False, 0)
        self.caption = Gtk.Label()
        self.caption.get_style_context().add_class("switcher-caption")
        self.caption.set_ellipsize(Pango.EllipsizeMode.END)
        self.caption.set_max_width_chars(60)
        self.panel.pack_start(self.caption, False, False, 0)

        self.mru = []          # con ids, most recent first
        self.windows = []      # what the open switcher shows
        self.tiles = []
        self.index = 0
        self._show_timer = 0
        self._poll = 0
        self._seed()
        ipc.subscribe(["window"], self._on_window)
        self.connect("key-release-event", self._on_release)
        self.connect("focus-in-event", lambda *_: self._start_polling() and False)
        self.connect("hide", lambda *_: self._stop())

    # ------------------------------------------------------------------ recency

    def _seed(self):
        """Start-up order: the focused window, then sway's own focus order inside each workspace."""
        tree = self.ipc.tree() or {}
        order = []

        def walk(node):
            kids = {c["id"]: c for c in node.get("nodes", []) + node.get("floating_nodes", [])}
            for cid in node.get("focus", []):
                if cid in kids:
                    child = kids[cid]
                    if child.get("pid") and not child.get("nodes"):
                        order.append(cid)
                    else:
                        walk(child)
        walk(tree)
        focused = [w["id"] for w, _ in iter_windows(tree) if w.get("focused")]
        self.mru = focused + [c for c in order if c not in focused]

    def _on_window(self, _kind, data):
        change, con = data.get("change"), data.get("container") or {}
        cid = con.get("id")
        if cid is None:
            return False
        if change == "focus":
            if cid in self.mru:
                self.mru.remove(cid)
            self.mru.insert(0, cid)
        elif change == "close" and cid in self.mru:
            self.mru.remove(cid)
        return False

    # ------------------------------------------------------------------ actions

    def step(self, delta):
        if not self.get_visible():
            self._open(delta)
        elif self.windows:
            self._select((self.index + delta) % len(self.windows))

    def _open(self, delta):
        tree = self.ipc.tree() or {}
        live = {}
        for win, ws in iter_windows(tree):
            win["_ws"] = ws
            live[win["id"]] = win
        ids = [c for c in self.mru if c in live] + [c for c in live if c not in self.mru]
        self.windows = [live[c] for c in ids[:MAX_WINDOWS]]
        if not self.windows:
            return
        self._build()
        start = (1 if delta > 0 else -1) if len(self.windows) > 1 else 0
        self._select(start % len(self.windows))
        # on screen right away (for the keyboard), but see-through until SHOW_DELAY
        self._set_progress(0.0)
        self.show_all()
        self.present()
        self._show_timer = GLib.timeout_add(SHOW_DELAY, self._reveal)
        # Alt is checked once we have the keyboard (the modifier state is stale until then); the
        # fallback timer covers a focus-in that never comes
        self._poll = GLib.timeout_add(300, self._start_polling)

    def _reveal(self):
        self._show_timer = 0
        if self.get_visible():
            self._animate(1.0, ms=140)
        return False

    def _start_polling(self):
        if self.get_visible() and self._poll is not None:
            if self._poll and GLib.MainContext.default().find_source_by_id(self._poll):
                GLib.source_remove(self._poll)
            self._poll = None   # polling: the 40 ms timer below owns the checks now
            GLib.timeout_add(30, self._check_alt)
        return False

    def _check_alt(self):
        """Alt let go before (or without) a key-release reaching us: pick the selection."""
        if not self.get_visible() or self._poll is not None:
            return False
        state = Gdk.Keymap.get_for_display(Gdk.Display.get_default()).get_modifier_state()
        if not state & Gdk.ModifierType.MOD1_MASK:
            self.commit()
            return False
        GLib.timeout_add(40, self._check_alt)
        return False

    def _on_release(self, _w, ev):
        if ev.keyval in (Gdk.KEY_Alt_L, Gdk.KEY_Alt_R, Gdk.KEY_Meta_L, Gdk.KEY_Meta_R):
            self.commit()
            return True
        return False

    def on_key(self, ev):
        # Tab normally arrives as the sway binding; these cover the panel having the keyboard
        if ev.keyval in (Gdk.KEY_Tab, Gdk.KEY_Right):
            self.step(1)
        elif ev.keyval in (Gdk.KEY_ISO_Left_Tab, Gdk.KEY_Left):
            self.step(-1)
        elif ev.keyval == Gdk.KEY_Return:
            self.commit()
        return True

    def commit(self):
        if not self.get_visible():
            return
        win = self.windows[self.index] if self.windows else None
        self._stop()
        self.hide()
        if win:
            if win.get("_ws") == "__i3_scratch":   # minimized: restore it where it was
                win["_minimized"] = True
                self.app.taskbar.focus(win)
            else:
                self.ipc.command(f"[con_id={win['id']}] focus")

    def _stop(self):
        for attr in ("_show_timer", "_poll"):
            sid = getattr(self, attr)
            if sid and GLib.MainContext.default().find_source_by_id(sid):
                GLib.source_remove(sid)
            setattr(self, attr, 0)

    # ------------------------------------------------------------------ UI

    def _build(self):
        for child in self.row.get_children():
            self.row.remove(child)
        self.tiles = []
        for i, win in enumerate(self.windows):
            info = self.apps.for_window(win)
            name = info.get_display_name() if info else window_ident(win)
            tile = Gtk.EventBox()
            tile.set_visible_window(False)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            box.get_style_context().add_class("switcher-tile")
            icon = Gtk.Image()
            gicon = self.apps.icon(info) if info else None
            if gicon:
                icon.set_from_gicon(gicon, Gtk.IconSize.DIALOG)
            else:
                icon.set_from_icon_name(window_ident(win).lower() or "application-x-executable", Gtk.IconSize.DIALOG)
            icon.set_pixel_size(ICON)
            box.pack_start(icon, False, False, 0)
            label = Gtk.Label(label=name)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            label.set_max_width_chars(12)
            label.get_style_context().add_class("switcher-name")
            box.pack_start(label, False, False, 0)
            ws = win.get("_ws")
            where = "Minimized" if ws == "__i3_scratch" else f"Desktop {ws}" if ws else ""
            sub = Gtk.Label(label=where)
            sub.get_style_context().add_class("switcher-ws")
            box.pack_start(sub, False, False, 0)
            tile.add(box)
            tile.connect("button-release-event", lambda _w, _e, i=i: (self._select(i), self.commit()))
            self.row.pack_start(tile, False, False, 0)
            self.tiles.append(box)

    def _select(self, i):
        self.index = i
        for j, box in enumerate(self.tiles):
            ctx = box.get_style_context()
            (ctx.add_class if j == i else ctx.remove_class)("selected")
        if self.windows:
            self.caption.set_text(self.windows[i].get("name") or "")
        return False
