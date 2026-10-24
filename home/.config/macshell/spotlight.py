"""Spotlight: apps, files & folders, calculator, system actions, web search."""
import ast
import math
import operator
import os
import re
import shutil
import subprocess
import threading
import urllib.parse

from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from common import Overlay, glass, icon_image, launch_app, run

HOME = os.path.expanduser("~")
SKIP_DIRS = {"node_modules", "__pycache__", "venv", ".venv", "site-packages", "target", "build", "dist"}
MAX_FILES = 60000

# (title, keywords, icon, shell command or action name)
ACTIONS = [
    ("Lock Screen", "lock", "system-lock-screen", "~/.local/bin/macshell lock"),
    ("Sleep", "sleep suspend", "system-suspend", "systemctl suspend"),
    ("Restart…", "restart reboot", "system-reboot", "@confirm:restart"),
    ("Shut Down…", "shut down shutdown power off", "system-shutdown", "@confirm:shutdown"),
    ("Log Out…", "log out logout exit sway", "system-log-out", "@confirm:logout"),
    ("Launchpad", "launchpad apps all applications", os.path.join(os.path.dirname(os.path.abspath(__file__)), "launchpad.svg"), "@launchpad"),
    ("Notification Center", "notification center notifications", "preferences-system-notifications", "macshell-send notifications"),
    ("Control Center", "control center wifi bluetooth volume brightness", "preferences-system", "@control"),
    ("Do Not Disturb", "focus dnd do not disturb", "notification-disabled-symbolic", "macshell-send dnd:toggle"),
    ("Take Screenshot", "screenshot screen capture", "applets-screenshooter", "@screenshot:full"),
    ("Screenshot Selection", "screenshot area region selection", "applets-screenshooter", "@screenshot:area"),
    ("Empty Trash", "empty trash bin", "user-trash-full", "gio trash --empty"),
    ("Reload Sway", "reload sway config", "view-refresh", "swaymsg reload"),
    ("System Settings", "settings preferences control panel", "preferences-system", "~/.local/bin/macshell settings ".strip()),
    ("Wi-Fi Settings", "wifi wi-fi network internet password", "preferences-system-network", "~/.local/bin/macshell settings wifi".strip()),
    ("Bluetooth Settings", "bluetooth headphones pair", "bluetooth", "~/.local/bin/macshell settings bluetooth".strip()),
    ("Sound Settings", "sound audio volume output input microphone", "multimedia-volume-control", "~/.local/bin/macshell settings sound".strip()),
    ("Displays", "display brightness scaling night shift resolution", "video-display", "~/.local/bin/macshell settings displays".strip()),
    ("Wallpaper", "wallpaper background desktop picture", "preferences-desktop-wallpaper", "~/.local/bin/macshell settings wallpaper".strip()),
    ("Appearance", "dark mode light theme text size transparency", "preferences-desktop-theme", "~/.local/bin/macshell settings appearance".strip()),
    ("Battery Settings", "battery energy charge limit health", "battery", "~/.local/bin/macshell settings battery".strip()),
    ("Keyboard Settings", "keyboard layout azerty repeat shortcuts", "input-keyboard", "~/.local/bin/macshell settings keyboard".strip()),
    ("Trackpad Settings", "trackpad touchpad tap scroll speed", "input-touchpad", "~/.local/bin/macshell settings trackpad".strip()),
    ("Lock Screen & Touch ID", "lock fingerprint touch id idle password", "system-lock-screen", "~/.local/bin/macshell settings lock".strip()),
    ("Date & Time", "date time timezone clock 24-hour", "preferences-system-time", "~/.local/bin/macshell settings datetime".strip()),
    ("Default Apps", "default browser apps open with", "preferences-desktop-default-applications", "~/.local/bin/macshell settings defaults".strip()),
    ("Software Update", "update upgrade about storage", "system-software-update", "~/.local/bin/macshell settings about".strip()),
]

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.Mod: operator.mod, ast.FloorDiv: operator.floordiv,
        ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS = {n: getattr(math, n) for n in ("sqrt", "sin", "cos", "tan", "log", "log10", "log2", "exp",
                                       "floor", "ceil", "factorial", "radians", "degrees")}
_FUNCS.update(abs=abs, round=round)
_CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau}


def calculate(expr):
    expr = expr.strip().replace("^", "**").replace("×", "*").replace("÷", "/").replace(",", ".")
    expr = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"(\1/100)", expr)
    if not re.search(r"[\d)]\s*[-+*/%]|^\s*[a-z]+\(", expr) or not re.search(r"\d", expr):
        return None

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            left, right = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 1000:
                raise ValueError
            return _OPS[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.operand))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS:
            return _FUNCS[node.func.id](*[ev(a) for a in node.args])
        if isinstance(node, ast.Name) and node.id in _CONSTS:
            return _CONSTS[node.id]
        raise ValueError
    try:
        value = ev(ast.parse(expr, mode="eval"))
    except (SyntaxError, ValueError, TypeError, ZeroDivisionError, OverflowError, RecursionError):
        return None
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e15:
            return f"{int(value):,}".replace(",", " ")
        return f"{value:.10g}"
    return f"{value:,}".replace(",", " ")


def score(query, text):
    """Higher is better; 0 means no match."""
    t = text.lower()
    if not t:
        return 0
    if t == query:
        return 100
    if t.startswith(query):
        return 80 - min(len(t) - len(query), 20) * 0.5
    words = re.split(r"[\s\-_.]+", t)
    if any(w.startswith(query) for w in words):
        return 60
    initials = "".join(w[:1] for w in words if w)
    if len(query) > 1 and initials.startswith(query):
        return 55
    if query in t:
        return 40
    # subsequence (fuzzy)
    i = 0
    for ch in t:
        if i < len(query) and ch == query[i]:
            i += 1
    return 15 if i == len(query) and len(query) > 2 else 0


class FileIndex:
    def __init__(self):
        self.entries = []  # (basename_lower, path, is_dir)
        self._lock = threading.Lock()
        self._running = False

    def refresh(self):
        if self._running:
            return
        self._running = True
        threading.Thread(target=self._scan, daemon=True).start()

    def _scan(self):
        found = []
        for root, dirs, files in os.walk(HOME):
            depth = root[len(HOME):].count(os.sep)
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS and depth < 6]
            for d in dirs:
                found.append((d.lower(), os.path.join(root, d), True))
            for f in files:
                if not f.startswith("."):
                    found.append((f.lower(), os.path.join(root, f), False))
            if len(found) > MAX_FILES:
                break
        with self._lock:
            self.entries = found
        self._running = False

    def search(self, query, limit):
        with self._lock:
            entries = self.entries
        hits = []
        for name, path, is_dir in entries:
            if query in name:
                s = 100 if name == query else 70 if name.startswith(query) else 40
                hits.append((s - path.count(os.sep), path, is_dir))
        hits.sort(key=lambda h: -h[0])
        return hits[:limit]


class Result:
    def __init__(self, section, title, subtitle, icon, action, score=0):
        self.section, self.title, self.subtitle, self.icon, self.action, self.score = \
            section, title, subtitle, icon, action, score


class Spotlight(Overlay):
    FILTERS = [("all", "Everything", "edit-find-symbolic"),
               ("apps", "Applications", "view-app-grid-symbolic"),
               ("files", "Files", "folder-symbolic"),
               ("actions", "Actions", "system-run-symbolic"),
               ("clipboard", "Clipboard History", "edit-paste-symbolic")]

    def __init__(self, app, ipc, apps):
        screen_h = Gdk.Display.get_default().get_monitor(0).get_geometry().height
        super().__init__(app, "macshell-spotlight", margins=(int(screen_h * 0.2), 0, 0, 0))
        self.ipc, self.apps = ipc, apps
        self.files = FileIndex()
        self.files.refresh()
        self.results = []
        self.filter = "all"

        self.panel.set_size_request(700, -1)
        top = Gtk.Box(spacing=14)
        self.panel.pack_start(top, False, False, 0)

        bar = glass(Gtk.Box(spacing=10), "spotlight-bar")
        bar.pack_start(icon_image("edit-find-symbolic", 22), False, False, 0)
        self.entry = Gtk.Entry()
        self.entry.set_placeholder_text("Spotlight Search")
        self.entry.set_hexpand(True)
        self.entry.set_width_chars(8)
        self.entry.get_style_context().add_class("spotlight-entry")
        self.entry.connect("changed", lambda *_: self.update())
        self.entry.connect("activate", lambda *_: self.run_selected())
        bar.pack_start(self.entry, True, True, 0)
        self.hint = Gtk.Label()
        self.hint.get_style_context().add_class("spotlight-hint")
        bar.pack_end(self.hint, False, False, 0)
        top.pack_start(bar, True, True, 0)

        self.chips = {}
        chips = Gtk.Box(spacing=8)
        top.pack_end(chips, False, False, 0)
        for key, tip, icon in self.FILTERS[1:]:
            chip = glass(Gtk.Button(), "spotlight-chip")
            chip.add(icon_image(icon, 18))
            chip.set_tooltip_text(f"{tip}  (⌘{self.FILTERS.index((key, tip, icon))})")
            chip.connect("clicked", lambda _b, k=key: self.set_filter(k))
            chip.set_valign(Gtk.Align.CENTER)
            self.chips[key] = chip
            chips.pack_start(chip, False, False, 0)

        self.list_frame = glass(Gtk.Box(orientation=Gtk.Orientation.VERTICAL), "spotlight-results")
        self.list_frame.set_margin_top(10)
        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroll.set_propagate_natural_height(True)
        self.scroll.set_max_content_height(470)
        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.BROWSE)
        self.listbox.set_header_func(self._header)
        self.listbox.connect("row-activated", lambda _l, row: self.run(row.result))
        self.listbox.connect("row-selected", lambda *_: self._update_hint())
        self.scroll.add(self.listbox)
        self.list_frame.pack_start(self.scroll, True, True, 0)
        self.panel.pack_start(self.list_frame, False, False, 0)

    # ------------------------------------------------------------------ window

    def open_with(self, text):
        if not self.get_visible():
            self.open_panel()
        self.entry.set_text(text)
        self.entry.set_position(-1)

    start_filter = "all"  # `macshell clipboard` opens straight into Clipboard History

    def on_show(self):
        self.entry.set_text("")
        self.set_filter(self.start_filter, update=False)
        self.start_filter = "all"
        self.update()
        self.files.refresh()
        GLib.idle_add(self.entry.grab_focus)

    def open_panel(self):
        super().open_panel()
        self.list_frame.set_visible(bool(self.results))

    def on_key(self, ev):
        ctrl = ev.state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.MOD4_MASK)
        if ev.keyval in (Gdk.KEY_Down, Gdk.KEY_Up, Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab):
            self.move(-1 if ev.keyval in (Gdk.KEY_Up, Gdk.KEY_ISO_Left_Tab) else 1)
            return True
        if ctrl and Gdk.KEY_1 <= ev.keyval <= Gdk.KEY_4:
            self.set_filter(self.FILTERS[ev.keyval - Gdk.KEY_0][0])
            return True
        if ctrl and ev.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            row = self.listbox.get_selected_row()
            if row and row.result.action[0] in ("file", "app"):
                path = row.result.action[1] if row.result.action[0] == "file" else None
                if path:
                    run(f"xdg-open {GLib.shell_quote(os.path.dirname(path))}")
                    self.close_panel()
            return True
        if ev.keyval == Gdk.KEY_BackSpace and not self.entry.get_text() and self.filter != "all":
            self.set_filter("all")
            return True
        return False

    def move(self, delta):
        rows = self.listbox.get_children()
        if not rows:
            return
        cur = self.listbox.get_selected_row()
        idx = (rows.index(cur) + delta) % len(rows) if cur in rows else 0
        self.listbox.select_row(rows[idx])
        rows[idx].grab_focus()
        self.entry.grab_focus_without_selecting()

    def set_filter(self, key, update=True):
        self.filter = key
        for k, chip in self.chips.items():
            ctx = chip.get_style_context()
            (ctx.add_class if k == key else ctx.remove_class)("active")
        placeholders = {"all": "Spotlight Search", "apps": "Search Applications",
                        "files": "Search Files", "actions": "Search Actions",
                        "clipboard": "Search Clipboard History"}
        self.entry.set_placeholder_text(placeholders[key])
        if update:
            self.update()

    # ------------------------------------------------------------------ search

    def search(self, q):
        results = []
        ql = q.lower().strip()
        f = self.filter
        if f == "clipboard":
            return self._clipboard(ql)
        if not ql:
            if f == "apps":
                return [self._app_result(a, 0) for a in self.apps.visible]
            if f == "actions":
                return [Result("Actions", t, "Action", i, ("cmd", c)) for t, _k, i, c in ACTIONS]
            return []

        if f == "all":
            value = calculate(q)
            if value is not None:
                results.append(Result("Calculator", value, q.strip() + " =", "accessories-calculator",
                                      ("copy", value.replace(" ", "")), 200))
            if re.match(r"^(https?://|www\.)\S+$|^[\w-]+(\.[\w-]+)+(/\S*)?$", q.strip()) and " " not in q.strip():
                url = q.strip() if q.startswith("http") else "https://" + q.strip()
                results.append(Result("Websites", url, "Open in browser", "web-browser", ("url", url), 150))

        if f in ("all", "apps"):
            apps = []
            for a in self.apps.visible:
                s = max(score(ql, a.get_display_name()),
                        score(ql, a.get_generic_name() or "") * 0.6,
                        max([score(ql, k) * 0.5 for k in (a.get_keywords() or [])] or [0]),
                        score(ql, os.path.basename(a.get_executable() or "")) * 0.5)
                if s:
                    apps.append(self._app_result(a, s))
            apps.sort(key=lambda r: -r.score)
            results += apps[:8 if f == "apps" else 5]

        if f in ("all", "actions"):
            acts = []
            for title, keywords, icon, cmd in ACTIONS:
                s = max(score(ql, title), max(score(ql, k) for k in keywords.split()) * 0.8)
                if s:
                    acts.append(Result("Actions", title, "Action", icon, ("cmd", cmd), s * 0.9))
            acts.sort(key=lambda r: -r.score)
            results += acts[:3 if f == "all" else 10]

        if f in ("all", "files") and len(ql) >= 2:
            for s, path, is_dir in self.files.search(ql, 6 if f == "all" else 30):
                sub = "~" + os.path.dirname(path)[len(HOME):] if path.startswith(HOME) else os.path.dirname(path)
                if is_dir:
                    icon = "folder"
                else:
                    ctype, _ = Gio.content_type_guess(path, None)
                    icon = Gio.content_type_get_icon(ctype)
                results.append(Result("Folders" if is_dir else "Documents", os.path.basename(path), sub,
                                      icon, ("file", path), s * 0.5))

        if f == "all":
            results.append(Result("Search the Web", f"Search the web for “{q.strip()}”", "DuckDuckGo",
                                  "web-browser", ("url", "https://duckduckgo.com/?q=" + urllib.parse.quote(q.strip())), -1))

        # Top Hit: best scoring result goes first under its own heading
        if f == "all" and results:
            best = max(results, key=lambda r: r.score)
            if best.score > 0:
                results.remove(best)
                best.section = "Top Hit"
                results.insert(0, best)
        return results

    def _clipboard(self, ql):
        """Recent copies from cliphist (newest first), filtered by the query."""
        if not shutil.which("cliphist"):
            return [Result("Clipboard", "Clipboard history isn't set up yet", "Run daily-driver-setup.sh",
                           "dialog-information", ("none", None))]
        try:
            listing = subprocess.run(["cliphist", "list"], capture_output=True, text=True, timeout=3).stdout
        except (OSError, subprocess.TimeoutExpired):
            listing = ""
        results = []
        for line in listing.splitlines():
            _id, _, preview = line.partition("\t")
            if ql and ql not in preview.lower():
                continue
            image = preview.startswith("[[ binary data")
            results.append(Result("Clipboard", " ".join(preview.split())[:90] or "(empty)",
                                  "Image" if image else "Text",
                                  "image-x-generic" if image else "edit-paste-symbolic", ("clip", line)))
            if len(results) >= 60:
                break
        return results or [Result("Clipboard", "Nothing copied yet", "", "edit-paste-symbolic", ("none", None))]

    def _app_result(self, a, s):
        return Result("Applications", a.get_display_name(), "Application", self.apps.icon(a), ("app", a), s)

    def update(self):
        self.results = self.search(self.entry.get_text())
        for child in self.listbox.get_children():
            self.listbox.remove(child)
        for r in self.results:
            self.listbox.add(self._row(r))
        self.listbox.show_all()
        self.list_frame.set_visible(bool(self.results))
        first = self.listbox.get_row_at_index(0)
        if first:
            self.listbox.select_row(first)
        self.scroll.get_vadjustment().set_value(0)
        self._update_hint()

    def _update_hint(self):
        row = self.listbox.get_selected_row()
        hints = {"clip": "Copy", "none": "", "app": "Open", "file": "Open  ·  ⌃↵ Show in Folder", "copy": "Copy", "url": "Open", "cmd": "Run"}
        self.hint.set_text(hints.get(row.result.action[0], "") + "  ↵" if row else "")

    def _row(self, r):
        row = Gtk.ListBoxRow()
        row.result = r
        row.get_style_context().add_class("spotlight-row")
        box = Gtk.Box(spacing=12)
        top_hit = r.section in ("Top Hit", "Calculator")
        box.pack_start(icon_image(r.icon, 44 if top_hit else 28), False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        text.set_valign(Gtk.Align.CENTER)
        title = Gtk.Label(label=r.title, xalign=0)
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.get_style_context().add_class("spotlight-title-big" if top_hit else "spotlight-title")
        text.pack_start(title, False, False, 0)
        if top_hit:
            sub = Gtk.Label(label=r.subtitle, xalign=0)
            sub.get_style_context().add_class("spotlight-sub")
            text.pack_start(sub, False, False, 0)
        box.pack_start(text, True, True, 0)
        if not top_hit:
            sub = Gtk.Label(label=r.subtitle, xalign=1)
            sub.set_ellipsize(Pango.EllipsizeMode.START)
            sub.set_max_width_chars(34)
            sub.get_style_context().add_class("spotlight-sub")
            box.pack_end(sub, False, False, 0)
        row.add(box)
        return row

    def _header(self, row, before):
        if before is None or before.result.section != row.result.section:
            label = Gtk.Label(label=row.result.section, xalign=0)
            label.get_style_context().add_class("spotlight-section")
            row.set_header(label)
        else:
            row.set_header(None)

    # ------------------------------------------------------------------ run

    def run_selected(self):
        row = self.listbox.get_selected_row()
        if row:
            self.run(row.result)

    def run(self, r):
        kind, arg = r.action
        self.close_panel()
        if kind == "app":
            launch_app(self.ipc, arg)
        elif kind == "file":
            run(f"xdg-open {GLib.shell_quote(arg)}")
        elif kind == "url":
            run(f"xdg-open {GLib.shell_quote(arg)}")
        elif kind == "clip":
            subprocess.Popen(["sh", "-c", "cliphist decode | wl-copy"], stdin=subprocess.PIPE,
                             text=True).communicate(arg)
        elif kind == "copy":
            clip = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            clip.set_text(arg, -1)
            clip.store()
        elif kind == "cmd":
            if arg.startswith("@"):
                self.app.run_internal(arg[1:])
            else:
                run(arg)
