"""Full-width taskbar: Launchpad + pinned/running apps on the left; Now Playing, audio visualizer and
Trash on the right."""
import json
import os

from gi.repository import Gdk, Gio, GLib, Gtk, GtkLayerShell

from common import HERE, first_icon, icon_image, iter_windows, launch_app, make_transparent, run, window_ident
from media import Favourite, NowPlaying
from visualizer import Visualizer

CONFIG = os.path.join(HERE, "dock.json")
DEFAULTS = {
    "pinned": ["thunar.desktop", "firefox-esr.desktop", "foot.desktop",
               "org.pulseaudio.pavucontrol.desktop"],
    "icon_size": 28,
    "hidden_apps": ["foot-server.desktop", "footclient.desktop"],
}
TRASH = os.path.expanduser("~/.local/share/Trash/files")
HEIGHT = 46


def load_config():
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG) as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


class TaskItem(Gtk.Button):
    def __init__(self, bar, key, name, icon, appinfo=None, special=None):
        super().__init__()
        self.bar, self.key, self.name, self.appinfo, self.special = bar, key, name, appinfo, special
        self.windows = []
        self.set_relief(Gtk.ReliefStyle.NONE)
        self.set_tooltip_text(name)
        self.get_style_context().add_class("tb-item")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.set_valign(Gtk.Align.CENTER)
        self.image = icon_image(icon, bar.icon_size)
        box.pack_start(self.image, False, False, 0)
        self.indicator = Gtk.Box()
        self.indicator.set_halign(Gtk.Align.CENTER)
        self.indicator.get_style_context().add_class("tb-indicator")
        box.pack_start(self.indicator, False, False, 0)
        self.add(box)
        self.connect("clicked", lambda *_: bar.activate(self))
        self.connect("button-release-event", self._on_release)
        self._launch_timer = 0

    def _on_release(self, _w, ev):
        if ev.button == 2 and self.appinfo:
            self.bar.launch(self)
            return True
        if ev.button == 3:
            self.bar.context_menu(self, ev)
            return True
        return False

    def set_windows(self, windows):
        self.windows = windows
        ctx = self.indicator.get_style_context()
        focused = any(w.get("focused") for w in windows)
        for cls, on in (("running", bool(windows)), ("focused", focused)):
            (ctx.add_class if on else ctx.remove_class)(cls)
        item_ctx = self.get_style_context()
        (item_ctx.add_class if focused else item_ctx.remove_class)("focused")
        if windows:
            self.set_launching(False)

    def set_launching(self, on):
        ctx = self.indicator.get_style_context()
        (ctx.add_class if on else ctx.remove_class)("launching")
        if self._launch_timer:
            GLib.source_remove(self._launch_timer)
            self._launch_timer = 0
        if on:
            self._launch_timer = GLib.timeout_add(4000, self._launch_done)

    def _launch_done(self):
        self._launch_timer = 0
        self.indicator.get_style_context().remove_class("launching")
        return False


class Taskbar(Gtk.Window):
    def __init__(self, app, ipc, apps):
        super().__init__(application=app)
        self.app, self.ipc, self.apps = app, ipc, apps
        self.cfg = load_config()
        self.icon_size = int(self.cfg["icon_size"])
        self.minimized = {}  # con_id -> where it lived (see _remember_place)
        self.items = []
        self._windows = []

        make_transparent(self)
        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "macshell-taskbar")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.TOP)
        for edge in (GtkLayerShell.Edge.BOTTOM, GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
            GtkLayerShell.set_anchor(self, edge, True)
        GtkLayerShell.set_exclusive_zone(self, HEIGHT)
        self.set_size_request(-1, HEIGHT)

        outer = Gtk.Box(spacing=0)
        outer.get_style_context().add_class("taskbar")
        self.add(outer)
        self.left = Gtk.Box(spacing=2)
        self.left.set_valign(Gtk.Align.CENTER)
        outer.pack_start(self.left, False, False, 0)

        right = Gtk.Box(spacing=6)
        right.set_valign(Gtk.Align.CENTER)
        outer.pack_end(right, False, False, 0)
        self.now_playing = NowPlaying(
            lambda what: self.show_app(Favourite.desktop_id) if what == "open"
            else app.run_internal("media:" + what))
        right.pack_start(self.now_playing, False, False, 0)
        self.visualizer = Visualizer()
        right.pack_start(self.visualizer, False, False, 0)
        right.pack_start(self._separator(), False, False, 0)
        self.trash = TaskItem(self, "trash", "Trash", self._trash_icon(), special="trash")
        right.pack_start(self.trash, False, False, 0)

        os.makedirs(TRASH, exist_ok=True)
        self.trash_monitor = Gio.File.new_for_path(TRASH).monitor_directory(Gio.FileMonitorFlags.NONE, None)
        self.trash_monitor.connect("changed", lambda *_: self._refresh_trash_icon())

        self.connect("draw", self._clear)
        self.show_all()
        self._refresh_pending = False
        ipc.subscribe(["window", "workspace"], self._on_sway_event)
        self.refresh()

    def _clear(self, _w, cr):
        cr.set_operator(1)  # SOURCE: start from a fully transparent surface
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(2)
        return False

    # ------------------------------------------------------------------ content

    def _key(self, win):
        info = self.apps.for_window(win)
        return info.get_id() if info else "win:" + window_ident(win)

    def _pinned(self):
        return [p for p in self.cfg["pinned"] if self.apps.get(p)]

    def rebuild(self, windows):
        for child in self.left.get_children():
            self.left.remove(child)
        self.items = []
        groups = {}
        for win in windows:
            groups.setdefault(self._key(win), []).append(win)

        launchpad = TaskItem(self, "launchpad", "Launchpad",
                             Gio.FileIcon.new(Gio.File.new_for_path(os.path.join(HERE, "launchpad.svg"))),
                             special="launchpad")
        self.left.pack_start(launchpad, False, False, 0)
        self.items.append(launchpad)
        self.left.pack_start(self._separator(), False, False, 0)
        pinned = self._pinned()
        for desktop_id in pinned:
            info = self.apps.get(desktop_id)
            self._add(TaskItem(self, desktop_id, info.get_display_name(), self.apps.icon(info), info),
                      groups.get(desktop_id, []))
        for key, wins in groups.items():
            if key in pinned:
                continue
            info = self.apps.get(key)
            if info:
                item = TaskItem(self, key, info.get_display_name(), self.apps.icon(info), info)
            else:
                ident = window_ident(wins[0])
                item = TaskItem(self, key, ident, first_icon(ident.lower(), "application-x-executable"))
            self._add(item, wins)
        self.left.show_all()

    def _add(self, item, wins):
        item.set_windows(wins)
        self.left.pack_start(item, False, False, 0)
        self.items.append(item)

    def _separator(self):
        sep = Gtk.Box()
        sep.get_style_context().add_class("tb-sep")
        sep.set_size_request(1, 22)
        sep.set_valign(Gtk.Align.CENTER)
        return sep

    def _trash_icon(self):
        try:
            full = any(True for _ in os.scandir(TRASH))
        except OSError:
            full = False
        name = "user-trash-full" if full else "user-trash"
        # The dark icon theme's trash is grey and vanishes on the dark bar; prefer the colour one
        colour = os.path.expanduser(f"~/.local/share/icons/WhiteSur/places/scalable/{name}.svg")
        return Gio.FileIcon.new(Gio.File.new_for_path(colour)) if os.path.exists(colour) else name

    def _refresh_trash_icon(self):
        icon = self._trash_icon()
        if isinstance(icon, str):
            self.trash.image.set_from_icon_name(icon, Gtk.IconSize.DIALOG)
        else:
            self.trash.image.set_from_gicon(icon, Gtk.IconSize.DIALOG)
        self.trash.image.set_pixel_size(self.icon_size)

    def _on_sway_event(self, _kind, _data):
        if not self._refresh_pending:
            self._refresh_pending = True
            GLib.timeout_add(60, self.refresh)

    def refresh(self):
        self._refresh_pending = False
        try:
            tree = self.ipc.tree()
        except OSError:
            return False
        windows = []
        for win, ws in iter_windows(tree):
            win["_minimized"] = ws == "__i3_scratch"
            windows.append(win)
        live = {w["id"] for w in windows}
        self.minimized = {k: v for k, v in self.minimized.items() if k in live}
        self._windows = windows
        keys = ["launchpad"] + self._pinned()
        for win in windows:
            if self._key(win) not in keys:
                keys.append(self._key(win))
        # Only rebuild widgets when the set of apps changes; otherwise update indicators in place
        if keys != [it.key for it in self.items]:
            self.rebuild(windows)
        else:
            groups = {}
            for win in windows:
                groups.setdefault(self._key(win), []).append(win)
            for it in self.items:
                if not it.special:
                    it.set_windows(groups.get(it.key, []))
        return False

    # ------------------------------------------------------------------ actions

    def launch(self, item):
        launch_app(self.ipc, item.appinfo)
        item.set_launching(True)

    def activate(self, item):
        if item.special == "launchpad":
            self.app.run_internal("launchpad")
            return
        if item.special == "trash":
            run(f"xdg-open {GLib.shell_quote(TRASH)}")
            return
        wins = item.windows
        if not wins:
            if item.appinfo:
                self.launch(item)
            return
        focused = [w for w in wins if w.get("focused")]
        visible = [w for w in wins if not w["_minimized"]]
        if focused:
            if len(visible) == 1:
                self.minimize(focused[0])
            else:
                idx = visible.index(focused[0]) if focused[0] in visible else -1
                self.focus(visible[(idx + 1) % len(visible)])
        elif visible:
            self.focus(visible[0])
        else:
            for w in wins:
                self.restore(w)

    def show_app(self, desktop_id):
        """Bring an app to the front (restoring it if minimized), or launch it if it isn't running."""
        item = next((i for i in self.items if i.key == desktop_id), None)
        if item and item.windows:
            self.focus(next((w for w in item.windows if not w["_minimized"]), item.windows[0]))
            return
        info = self.apps.get(desktop_id)
        if info:
            launch_app(self.ipc, info)
            if item:
                item.set_launching(True)

    def focus(self, win):
        if win["_minimized"]:
            self.restore(win)
        else:
            self.ipc.command(f"[con_id={win['id']}] focus")

    @staticmethod
    def _path_to(node, con_id, trail=()):
        """Nodes from the root down to con_id (inclusive), or None."""
        trail = trail + (node,)
        if node.get("id") == con_id:
            return list(trail)
        for child in node.get("nodes", []) + node.get("floating_nodes", []):
            hit = Taskbar._path_to(child, con_id, trail)
            if hit:
                return hit
        return None

    def _remember_place(self, con_id):
        """Where the window lives, so restoring puts it back there (not wherever focus is)."""
        path = self._path_to(self.ipc.tree() or {}, con_id)
        if not path or len(path) < 2:
            return {}
        node, parent = path[-1], path[-2]
        ws = next((n.get("name") for n in reversed(path) if n.get("type") == "workspace"), None)
        if node.get("type") == "floating_con":
            r = node["rect"]
            return {"floating": True, "ws": ws, "x": r["x"], "y": r["y"], "w": r["width"], "h": r["height"]}
        siblings = parent.get("nodes", [])
        place = {"floating": False, "ws": ws, "layout": parent.get("layout")}
        if node in siblings and len(siblings) > 1:
            i = siblings.index(node)
            before = i + 1 < len(siblings)          # we sat before our neighbour (else after it)
            place["sibling"] = siblings[i + 1 if before else i - 1]["id"]
            place["before"] = before
            axis = "width" if parent.get("layout") == "splith" else "height"

            # every neighbour's size too: re-inserting a window makes sway re-share the space
            deco = lambda n: (n.get("deco_rect") or {}).get("height", 0) if axis == "height" else 0
            place["sizes"] = [(n["id"], n["rect"][axis] + deco(n)) for n in siblings]
        return place

    def minimize(self, win):
        self.minimized[win["id"]] = self._remember_place(win["id"])
        self.ipc.command(f"[con_id={win['id']}] move scratchpad")

    def restore(self, win):
        place = self.minimized.pop(win["id"], None) or {}
        cid = win["id"]
        cmds = [f"[con_id={cid}] scratchpad show"]
        if place.get("floating"):
            cmds.append(f"[con_id={cid}] move position {place['x']} {place['y']}")
            cmds.append(f"[con_id={cid}] resize set {place['w']} px {place['h']} px")
        else:
            cmds.append(f"[con_id={cid}] floating disable")
            tree = self.ipc.tree() or {}
            sib = place.get("sibling")
            sib_path = self._path_to(tree, sib) if sib else None
            alive = sib_path and not any(n.get("name") == "__i3_scratch" for n in sib_path)
            layout = place.get("layout")
            if alive and layout in ("splith", "splitv"):
                mark = f"_macshell_restore_{cid}"
                cmds.append(f"[con_id={sib}] mark --add {mark}")
                if sib_path[-2].get("layout") != layout:
                    # the split we lived in was undone while we were away: recreate it
                    cmds.append(f"[con_id={sib}] split {'h' if layout == 'splith' else 'v'}")
                cmds.append(f"[con_id={cid}] move to mark {mark}")       # lands right after the neighbour
                cmds.append(f"[con_id={sib}] unmark {mark}")
                if place.get("before"):
                    cmds.append(f"[con_id={cid}] swap container with con_id {sib}")
                self.ipc.command("; ".join(cmds))
                self._restore_sizes(place, layout)
                cmds = []
            elif place.get("ws"):
                cmds.append(f"[con_id={cid}] move to workspace {json.dumps(place['ws'])}")
        self.ipc.command("; ".join(cmds + [f"[con_id={cid}] focus"]))

    def _restore_sizes(self, place, layout):
        """Put every divider of the row/column back where it was, first to last. Moving only the
        edge between a window and the next one never disturbs the windows already done."""
        axis, edge = ("width", "right") if layout == "splith" else ("height", "down")
        for other, want in place.get("sizes", [])[:-1]:  # the last one takes what is left
            path = self._path_to(self.ipc.tree() or {}, other)
            if not path:
                continue
            n = path[-1]
            have = n["rect"][axis] + ((n.get("deco_rect") or {}).get("height", 0) if axis == "height" else 0)
            delta = want - have
            if delta:
                self.ipc.command(f"[con_id={other}] resize {'grow' if delta > 0 else 'shrink'} {edge} {abs(delta)} px")

    def save_pins(self):
        cfg = load_config()
        cfg["pinned"] = self.cfg["pinned"]
        with open(CONFIG, "w") as f:
            json.dump(cfg, f, indent=2)
        self.rebuild(self._windows)

    def context_menu(self, item, ev):
        menu = Gtk.Menu()

        def add(label, fn):
            mi = Gtk.MenuItem(label=label)
            mi.connect("activate", lambda *_: fn())
            menu.append(mi)

        if item.special == "trash":
            add("Open", lambda: self.activate(item))
            add("Empty Trash", lambda: run("gio trash --empty"))
        elif item.special:
            return
        else:
            for w in item.windows:
                title = (w.get("name") or item.name)[:48]
                add(("✓ " if w.get("focused") else "    ") + title, lambda w=w: self.focus(w))
            if item.windows:
                menu.append(Gtk.SeparatorMenuItem())
            if item.appinfo:
                add("New Window" if item.windows else "Open", lambda: self.launch(item))
                pinned = item.key in self.cfg["pinned"]

                def toggle_pin():
                    (self.cfg["pinned"].remove if pinned else self.cfg["pinned"].append)(item.key)
                    self.save_pins()
                add("Unpin from Taskbar" if pinned else "Pin to Taskbar", toggle_pin)
            if item.windows:
                menu.append(Gtk.SeparatorMenuItem())
                showing = [w for w in item.windows if not w["_minimized"]]
                if showing:
                    add("Minimize", lambda: [self.minimize(w) for w in showing])
                else:
                    add("Restore", lambda: [self.restore(w) for w in item.windows])
                add("Close Window" if len(item.windows) == 1 else "Close All Windows",
                    lambda: [self.ipc.command(f"[con_id={w['id']}] kill") for w in item.windows])
        menu.get_style_context().add_class("dock-menu")
        menu.show_all()
        menu.attach_to_widget(item, None)
        menu.popup_at_widget(item, Gdk.Gravity.NORTH, Gdk.Gravity.SOUTH, ev)
