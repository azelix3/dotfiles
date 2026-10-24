"""Apple menu, About This Mac, Force Quit and shutdown confirmations."""
import getpass
import os
import platform
import re

from gi.repository import Gdk, Gtk, Pango

from common import Overlay, glass, icon_image, iter_windows, output, run, window_ident

CONFIRM = {
    "restart": ("Are you sure you want to restart your computer now?", "Restart", "systemctl reboot"),
    "shutdown": ("Are you sure you want to shut down your computer now?", "Shut Down", "systemctl poweroff"),
    "logout": ("Are you sure you want to quit all applications and log out now?", "Log Out", "swaymsg exit"),
}


class AppleMenu(Overlay):
    def __init__(self, app):
        super().__init__(app, "macshell-apple-menu", halign=Gtk.Align.START, margins=(32, 0, 0, 6))
        glass(self.panel, "menu-panel")
        self.glow, self.corner_radius = True, 12
        self.panel.set_size_request(250, -1)
        user = getpass.getuser()
        entries = [
            ("About This Computer", lambda: app.dialog.about()),
            None,
            ("System Settings…", lambda: run("~/.local/bin/macshell settings")),
            ("Launchpad", lambda: app.run_internal("launchpad")),
            None,
            ("Task Manager", lambda: run("~/.local/bin/macshell taskmanager"), "⌃⇧⎋"),
            ("Force Quit…", lambda: app.dialog.force_quit(), "⌥⌘⎋"),
            None,
            ("Sleep", lambda: run("systemctl suspend")),
            ("Restart…", lambda: app.dialog.confirm("restart")),
            ("Shut Down…", lambda: app.dialog.confirm("shutdown")),
            None,
            ("Lock Screen", lambda: run("~/.local/bin/macshell lock"), "⌃⌘Q"),
            (f"Log Out {user}…", lambda: app.dialog.confirm("logout"), "⇧⌘Q"),
        ]
        for e in entries:
            if e is None:
                sep = Gtk.Box()
                sep.get_style_context().add_class("menu-sep")
                self.panel.pack_start(sep, False, False, 0)
                continue
            label, fn, *accel = e
            b = Gtk.Button()
            b.set_relief(Gtk.ReliefStyle.NONE)
            b.get_style_context().add_class("menu-item")
            row = Gtk.Box()
            row.pack_start(Gtk.Label(label=label, xalign=0), True, True, 0)
            if accel:
                a = Gtk.Label(label=accel[0])
                a.get_style_context().add_class("menu-accel")
                row.pack_end(a, False, False, 0)
            b.add(row)
            b.connect("clicked", lambda _b, f=fn: (self.hide(), f()))
            self.panel.pack_start(b, False, False, 0)


class Dialog(Overlay):
    """Centered modal glass card reused for About, Force Quit and confirmations."""

    def __init__(self, app, ipc, apps):
        super().__init__(app, "macshell-dialog", valign=Gtk.Align.CENTER, dim=0.25)
        self.ipc, self.apps = ipc, apps
        glass(self.panel, "dialog-panel")
        self.glow, self.corner_radius = True, 24

    def _reset(self, width=300):
        for c in self.panel.get_children():
            self.panel.remove(c)
        self.panel.set_size_request(width, -1)
        self.panel.set_spacing(8)

    def _label(self, text, cls=None, wrap=False):
        lbl = Gtk.Label(label=text, justify=Gtk.Justification.CENTER)
        lbl.set_line_wrap(wrap)
        lbl.set_max_width_chars(34)
        if cls:
            lbl.get_style_context().add_class(cls)
        self.panel.pack_start(lbl, False, False, 0)
        return lbl

    def _buttons(self, *specs):
        row = Gtk.Box(spacing=8, homogeneous=True)
        row.set_margin_top(10)
        for label, fn, default in specs:
            b = Gtk.Button(label=label)
            b.get_style_context().add_class("dialog-btn")
            if default:
                b.get_style_context().add_class("default")
            b.connect("clicked", lambda _b, f=fn: (self.close_panel(), f and f()))
            row.pack_start(b, True, True, 0)
            if default:
                self._default = b
        self.panel.pack_start(row, False, False, 0)

    def confirm(self, kind):
        text, verb, cmd = CONFIRM[kind]
        self._reset()
        self.panel.pack_start(icon_image("dialog-warning", 64), False, False, 4)
        self._label(text, "dialog-title", wrap=True)
        self._buttons(("Cancel", None, False), (verb, lambda: run(cmd), True))
        self.open_panel()
        self._default.grab_focus()

    def about(self):
        self._reset(340)
        self.panel.pack_start(icon_image("computer", 110), False, False, 6)
        self._label(platform.node(), "dialog-hero")
        os_name = "Linux"
        try:
            with open("/etc/os-release") as f:
                os_name = re.search(r'PRETTY_NAME="([^"]+)"', f.read()).group(1)
        except (OSError, AttributeError):
            pass
        self._label(os_name, "dialog-sub")
        cpu = re.search(r"model name\s*:\s*(.+)", open("/proc/cpuinfo").read())
        mem_kb = int(re.search(r"MemTotal:\s*(\d+)", open("/proc/meminfo").read()).group(1))
        mon = Gdk.Display.get_default().get_monitor(0).get_geometry()
        grid = Gtk.Grid(column_spacing=12, row_spacing=4)
        grid.set_halign(Gtk.Align.CENTER)
        grid.set_margin_top(10)
        rows = [("Chip", cpu.group(1).strip() if cpu else platform.machine()),
                ("Memory", f"{round(mem_kb / 1024 / 1024)} GB"),
                ("Kernel", platform.release()),
                ("Display", f"{mon.width} × {mon.height}"),
                ("Desktop", output("sway --version") or "sway")]
        for i, (k, v) in enumerate(rows):
            kl = Gtk.Label(label=k, xalign=1)
            kl.get_style_context().add_class("dialog-key")
            vl = Gtk.Label(label=v, xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=30)
            grid.attach(kl, 0, i, 1, 1)
            grid.attach(vl, 1, i, 1, 1)
        self.panel.pack_start(grid, False, False, 0)
        self._buttons(("OK", None, True))
        self.open_panel()

    def force_quit(self):
        self._reset(360)
        self._label("Force Quit Applications", "dialog-title")
        self._label("If an app doesn't respond for a while, select its name and click Force Quit.",
                    "dialog-sub", wrap=True)
        lb = Gtk.ListBox()
        lb.get_style_context().add_class("dialog-list")
        procs = {}
        for win, _ in iter_windows(self.ipc.tree()):
            info = self.apps.for_window(win)
            name = info.get_display_name() if info else window_ident(win)
            procs.setdefault(win["pid"], (name, self.apps.icon(info) if info else "application-x-executable"))
        for pid, (name, icon) in sorted(procs.items(), key=lambda kv: kv[1][0].lower()):
            row = Gtk.ListBoxRow()
            row.pid = pid
            box = Gtk.Box(spacing=8)
            box.pack_start(icon_image(icon, 22), False, False, 0)
            box.pack_start(Gtk.Label(label=name, xalign=0), True, True, 0)
            row.add(box)
            lb.add(row)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_min_content_height(180)
        scroll.add(lb)
        self.panel.pack_start(scroll, False, False, 6)

        def kill():
            row = lb.get_selected_row()
            if row:
                try:
                    os.kill(row.pid, 9)
                except OSError:
                    pass
        self._buttons(("Cancel", None, False), ("Force Quit", kill, True))
        self.open_panel()
