"""Launchpad: full-screen paged grid of applications with type-to-search."""
from gi.repository import Gdk, GLib, Gtk, Pango

from common import Overlay, glass, icon_image, launch_app
from spotlight import score

COLS, ROWS = 7, 5


class Launchpad(Overlay):
    def __init__(self, app, ipc, apps):
        super().__init__(app, "macshell-launchpad", valign=Gtk.Align.FILL, halign=Gtk.Align.FILL, dim=0.72)
        self.ipc, self.apps = ipc, apps
        self.page = 0
        self.filtered = []

        search = glass(Gtk.Box(spacing=6), "launchpad-search")
        search.set_halign(Gtk.Align.CENTER)
        search.set_margin_top(48)
        search.pack_start(icon_image("edit-find-symbolic", 14), False, False, 0)
        self.entry = Gtk.Entry()
        self.entry.set_placeholder_text("Search")
        self.entry.set_width_chars(20)
        self.entry.get_style_context().add_class("launchpad-entry")
        self.entry.connect("changed", lambda *_: self.filter())
        self.entry.connect("activate", lambda *_: self.filtered and self.launch(self.filtered[0]))
        search.pack_start(self.entry, False, False, 0)
        self.panel.pack_start(search, False, False, 0)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.stack.set_transition_duration(260)
        self.stack.set_vexpand(True)
        self.stack.set_margin_start(120)
        self.stack.set_margin_end(120)
        self.stack.set_margin_top(36)
        self.panel.pack_start(self.stack, True, True, 0)

        self.dots = Gtk.Box(spacing=10)
        self.dots.set_halign(Gtk.Align.CENTER)
        self.dots.set_margin_bottom(110)
        self.panel.pack_start(self.dots, False, False, 0)

        self.add_events(Gdk.EventMask.SCROLL_MASK | Gdk.EventMask.SMOOTH_SCROLL_MASK)
        self.connect("scroll-event", self._on_scroll)
        self._scroll_acc = 0

    def _on_press(self, w, ev):
        # The panel fills the screen: clicking anywhere that is not an app closes Launchpad.
        if ev.button == 1:
            self.close_panel()
            return True
        return False

    def on_show(self):
        self.entry.set_text("")
        self.filter()
        GLib.idle_add(self.entry.grab_focus)

    def on_key(self, ev):
        if ev.keyval in (Gdk.KEY_Right, Gdk.KEY_Page_Down):
            self.goto(self.page + 1)
            return True
        if ev.keyval in (Gdk.KEY_Left, Gdk.KEY_Page_Up) and not self.entry.get_text():
            self.goto(self.page - 1)
            return True
        return False

    def _on_scroll(self, _w, ev):
        ok, dx, dy = ev.get_scroll_deltas()
        if ev.direction in (Gdk.ScrollDirection.DOWN, Gdk.ScrollDirection.RIGHT):
            self.goto(self.page + 1)
        elif ev.direction in (Gdk.ScrollDirection.UP, Gdk.ScrollDirection.LEFT):
            self.goto(self.page - 1)
        elif ok:
            self._scroll_acc += dx + dy
            if abs(self._scroll_acc) > 3:
                self.goto(self.page + (1 if self._scroll_acc > 0 else -1))
                self._scroll_acc = 0
        return True

    def filter(self):
        q = self.entry.get_text().strip().lower()
        if q:
            scored = [(score(q, a.get_display_name()), a) for a in self.apps.visible]
            self.filtered = [a for s, a in sorted(scored, key=lambda t: -t[0]) if s]
        else:
            self.filtered = list(self.apps.visible)
        self.build_pages()

    def build_pages(self):
        for child in self.stack.get_children():
            self.stack.remove(child)
        per_page = COLS * ROWS
        pages = [self.filtered[i:i + per_page] for i in range(0, len(self.filtered), per_page)] or [[]]
        for n, apps in enumerate(pages):
            grid = Gtk.Grid()
            grid.set_column_homogeneous(True)
            grid.set_row_homogeneous(True)
            grid.set_valign(Gtk.Align.START)
            grid.set_row_spacing(26)
            for i, a in enumerate(apps):
                grid.attach(self._tile(a), i % COLS, i // COLS, 1, 1)
            # pad short pages so tiles keep their size
            for i in range(len(apps), per_page if len(pages) > 1 else max(len(apps), COLS)):
                grid.attach(Gtk.Box(), i % COLS, i // COLS, 1, 1)
            self.stack.add_named(grid, str(n))
        self.stack.show_all()
        self.page = 0
        self.stack.set_visible_child_name("0")
        self._update_dots(len(pages))

    def _tile(self, a):
        btn = Gtk.Button()
        btn.set_relief(Gtk.ReliefStyle.NONE)
        btn.get_style_context().add_class("launchpad-tile")
        btn.set_tooltip_text(a.get_description() or a.get_display_name())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.pack_start(icon_image(self.apps.icon(a), 84), False, False, 0)
        label = Gtk.Label(label=a.get_display_name())
        label.set_ellipsize(Pango.EllipsizeMode.END)
        label.set_max_width_chars(14)
        box.pack_start(label, False, False, 0)
        btn.add(box)
        btn.connect("clicked", lambda *_: self.launch(a))
        return btn

    def _update_dots(self, n):
        for child in self.dots.get_children():
            self.dots.remove(child)
        if n < 2:
            return
        for i in range(n):
            dot = Gtk.Button()
            dot.get_style_context().add_class("launchpad-dot")
            if i == self.page:
                dot.get_style_context().add_class("active")
            dot.connect("clicked", lambda _b, i=i: self.goto(i))
            self.dots.pack_start(dot, False, False, 0)
        self.dots.show_all()

    def goto(self, page):
        n = len(self.stack.get_children())
        page = max(0, min(n - 1, page))
        if page == self.page:
            return
        self.page = page
        self.stack.set_visible_child_name(str(page))
        for i, dot in enumerate(self.dots.get_children()):
            ctx = dot.get_style_context()
            (ctx.add_class if i == page else ctx.remove_class)("active")

    def launch(self, a):
        self.close_panel()
        launch_app(self.ipc, a)
