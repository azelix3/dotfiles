#!/usr/bin/env python3
"""macshell: a macOS-style shell for sway (taskbar, Spotlight, Launchpad, Control Center, Apple menu).

    macshell daemon          start the shell (taskbar) - run once from the sway config
    macshell spotlight [q]   toggle Spotlight (or open it searching q)
    macshell launchpad       toggle Launchpad
    macshell claude [q]      toggle the Ask Claude panel / ask it q right away
    macshell control         toggle Control Center     macshell apple       toggle Apple menu
    macshell forcequit       Force Quit dialog         macshell appname     print focused app name (waybar)
    macshell lock [-f]       lock the screen (-f: return once locked)
    macshell settings [pane] open System Settings      macshell restart     restart the shell
    macshell taskmanager [processes|performance]   open Task Manager
    macshell photobooth [photo|video]              open Photo Booth (camera)
    (Alt+Tab, via macshell-send) switcher:next | switcher:prev
    macshell osd volume|mic|brightness   show the level pop-up
    macshell battery | mixer | network   battery details / volume mixer / Wi-Fi
    macshell claude:voice    Ask Claude, listening (the Super key)
    macshell notifications   Notification Center       macshell dnd:on|off|toggle  Do Not Disturb
    (keys, via macshell-send) brightness:up|down  volume:up|down|mute  kbd:up|down|toggle
    macshell session         start login helpers (idle lock, night shift, clipboard, USB, polkit)
    macshell screenshot:full | screenshot:area | screenshot:window
    macshell clipboard       Clipboard History (Spotlight, clipboard filter)
    macshell terminal [cmd]  open the terminal chosen in System Settings › Default Apps
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

APP_ID = "dev.macshell.Shell"
OBJECT_PATH = "/dev/macshell/Shell"
TOGGLES = ("spotlight", "launchpad", "control", "notifications", "battery", "mixer", "network", "apple", "claude", "forcequit", "about",
           "screenshot:full", "screenshot:area", "screenshot:window", "clipboard", "confirm:restart", "confirm:shutdown", "confirm:logout")


def remote(action):
    """Ask an already-running instance to run an action. Returns False if none is running."""
    from gi.repository import Gio, GLib
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call_sync(APP_ID, OBJECT_PATH, "org.gtk.Actions", "Activate",
                      GLib.Variant("(sava{sv})", ("run", [GLib.Variant("s", action)], {})),
                      None, Gio.DBusCallFlags.NO_AUTO_START, 1000, None)
        return True
    except GLib.Error:
        return False


def print_app_names():
    """Long-running waybar helper: prints the focused app's display name on every focus change."""
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib
    from common import AppIndex, SwayIPC, focused_window, window_ident

    ipc, apps = SwayIPC(), AppIndex()
    last = [None]

    def emit(*_):
        try:
            win = focused_window(ipc.tree())
        except OSError:
            return False
        if win:
            info = apps.for_window(win)
            name = info.get_display_name() if info else window_ident(win)
        else:
            name = "Finder"
        if name != last[0]:
            last[0] = name
            print(GLib.markup_escape_text(name), flush=True)
        return False

    emit()
    ipc.subscribe(["window", "workspace"], emit)
    GLib.MainLoop().run()


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "daemon"
    if cmd == "spotlight" and len(sys.argv) > 2:
        cmd = "search:" + " ".join(sys.argv[2:])
    if cmd == "osd" and len(sys.argv) > 2:
        cmd = "osd:" + sys.argv[2]
    if cmd == "claude" and len(sys.argv) > 2:
        cmd = "ask:" + " ".join(sys.argv[2:])
    if cmd == "appname":
        return print_app_names()
    if cmd == "lock":
        # Own lock screen when gtk-session-lock is installed, otherwise swaylock
        import gi
        try:
            gi.require_version("GtkSessionLock", "0.1")
            from gi.repository import GtkSessionLock
            GtkSessionLock.is_supported()  # actually loads libgtk-session-lock, not just the bindings
            os.execvp(sys.executable, [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                                     "lockscreen.py")] + sys.argv[2:])
        except (ValueError, ImportError, gi.repository.GLib.Error):
            os.execvp("swaylock", ["swaylock"] + [a for a in sys.argv[2:] if a == "-f"])
    here = os.path.dirname(os.path.abspath(__file__))
    if cmd == "settings":
        os.execvp(sys.executable, [sys.executable, os.path.join(here, "settings.py")] + sys.argv[2:])
    if cmd == "taskmanager":
        os.execvp(sys.executable, [sys.executable, os.path.join(here, "taskmanager.py")] + sys.argv[2:])
    if cmd in ("photobooth", "camera"):
        os.execvp(sys.executable, [sys.executable, os.path.join(here, "photobooth.py")] + sys.argv[2:])
    if cmd == "terminal":
        import shlex
        import prefs
        argv = prefs.desktop_argv(prefs.load()["terminal"]) or ["foot"]
        if len(sys.argv) > 2:  # run a command in it
            argv = shlex.split(prefs.in_terminal("Terminal", " ".join(shlex.quote(a) for a in sys.argv[2:])))
        os.execvp(argv[0], argv)
    if cmd == "session":
        import prefs
        prefs.start_session_helpers()
        return
    if cmd == "restart":
        import subprocess
        import time
        remote("quit")
        for _ in range(30):  # wait until the old instance has released its bus name
            if not remote("noop"):
                break
            time.sleep(0.1)
        subprocess.run(["swaymsg", "exec", os.path.join(os.path.expanduser("~"), ".local", "bin", "macshell") + " daemon"],
                       capture_output=True)
        return
    if (cmd in TOGGLES or cmd.startswith(("search:", "ask:", "osd:", "dnd:", "claude:", "minimize:", "media:", "switcher:"))) and remote(cmd):
        return
    if cmd not in TOGGLES and cmd != "daemon" and not cmd.startswith(("search:", "ask:", "osd:", "dnd:", "claude:", "minimize:", "media:", "switcher:")):
        print(__doc__)
        sys.exit(1)

    import threading
    import time
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, Gio, GLib, Gtk

    from applemenu import AppleMenu, Dialog
    from common import HERE, SwayIPC, AppIndex, compositor_blurs, run
    from claudepanel import ClaudePanel
    from controlcenter import ControlCenter
    from launchpad import Launchpad
    from notifications import Notifications
    from battery import BatteryPanel
    from brightness import Brightness
    from media import MediaFeed
    from mixer import Mixer
    from network import NetworkPanel
    from kbd import KeyboardLight
    from osd import OSD
    from spotlight import Spotlight
    from switcher import Switcher
    from taskbar import Taskbar
    from traffic import TrafficLights

    class Shell(Gtk.Application):
        def __init__(self):
            super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
            self.pending = cmd if cmd != "daemon" else None
            act = Gio.SimpleAction.new("run", GLib.VariantType.new("s"))
            act.connect("activate", lambda _a, v: self.run_internal(v.get_string()))
            self.add_action(act)

        def do_startup(self):
            Gtk.Application.do_startup(self)
            settings = Gtk.Settings.get_default()
            settings.set_property("gtk-application-prefer-dark-theme", True)
            import prefs
            css = Gtk.CssProvider()
            with open(os.path.join(HERE, "style.css")) as f:  # accent colour from System Settings
                css.load_from_data(prefs.accent_css(f.read()).encode())
            Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css,
                                                     Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            # Real blur available: lighter, see-through glass here and in swaync's panels
            self.blur = compositor_blurs() and not prefs.load()["reduce_transparency"]
            if self.blur:
                glass_css = Gtk.CssProvider()
                glass_css.load_from_path(os.path.join(HERE, "glass.css"))
                Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), glass_css,
                                                         Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
            swaync_mode = os.path.expanduser("~/.config/swaync/mode.css")
            want = "glass.css" if self.blur else "solid.css"
            if os.path.islink(swaync_mode) and os.readlink(swaync_mode) != want:
                os.remove(swaync_mode)
                os.symlink(want, swaync_mode)
                run("swaync-client -rs")
            self.ipc, self.apps = SwayIPC(), AppIndex()
            self.brightness = Brightness()
            self.taskbar = Taskbar(self, self.ipc, self.apps)
            # SwayFX with the macshell patch draws traffic lights in its own title bars (they move and
            # animate with the window); only plain sway needs the overlay buttons
            self.traffic = None if os.environ.get("SWAYFX_NATIVE_TRAFFIC_LIGHTS") else TrafficLights(self, self.ipc)
            self.osd = OSD(self)
            self.kbd = KeyboardLight(lambda level: self.osd.show_level("kbd", level))
            self._battery_warned = 100
            GLib.timeout_add_seconds(60, self.check_battery)
            self.spotlight = Spotlight(self, self.ipc, self.apps)
            self.switcher = Switcher(self, self.ipc, self.apps)  # Alt+Tab
            self.launchpad = Launchpad(self, self.ipc, self.apps)
            if self.blur:
                self.launchpad.dim = 0.30
            self.control = ControlCenter(self)
            self.claude = ClaudePanel(self)
            self.notifications = Notifications(self)
            self.battery = BatteryPanel(self)
            self.mixer = Mixer(self)
            self.network = NetworkPanel(self)
            self.media = MediaFeed(self.taskbar.now_playing.update)  # Now Playing on the taskbar
            threading.Thread(target=self._trackpoint_focus, daemon=True).start()
            self.apple = AppleMenu(self)
            self.dialog = Dialog(self, self.ipc, self.apps)
            self.hold()

        def do_activate(self):
            if self.pending:
                self.run_internal(self.pending)
                self.pending = None

        def panels(self):
            return [self.spotlight, self.launchpad, self.control, self.apple, self.dialog, self.claude,
                    self.notifications.panel, self.battery, self.mixer, self.network]

        def show_only(self, panel):
            for p in self.panels():
                if p is not panel and p.get_visible():
                    p.close_panel()
            panel.toggle()

        TRACKPOINT_CMD = __import__("re").compile(r"(focus|move) (left|right|up|down)|resize (left|right|up|down) \d{1,3}")
        OPPOSITE = {"left": "right", "right": "left", "up": "down", "down": "up"}

        def _trackpoint_run(self, cmd):
            if cmd.startswith("resize "):
                _r, direction, px = cmd.split()
                cmd = self._resize_toward(direction, int(px))
            if cmd:
                self.ipc.command(cmd)
            return False

        def _resize_toward(self, direction, px):
            """The window edge follows the push: the edge on that side if there is a neighbour there
            (pushing right moves the divider right), otherwise the opposite edge comes along."""
            now = time.monotonic()
            if now - getattr(self, "_tp_tree_at", 0) > 0.3:  # layout doesn't change mid-resize
                self._tp_tree, self._tp_tree_at = self.ipc.tree() or {}, now

            def path_to_focus(node, trail):
                if node.get("focused") and not node.get("nodes"):
                    return trail + [node]
                for child in node.get("nodes", []) + node.get("floating_nodes", []):
                    hit = path_to_focus(child, trail + [node])
                    if hit:
                        return hit
                return None
            path = path_to_focus(self._tp_tree, [])
            if not path:
                return None
            if any(n.get("type") == "floating_con" for n in path):
                axis = "width" if direction in ("left", "right") else "height"
                return f"resize {'grow' if direction in ('right', 'down') else 'shrink'} {axis} {px} px"
            layout = "splith" if direction in ("left", "right") else "splitv"

            def neighbour(side):
                for parent, child in zip(path[-2::-1], path[:0:-1]):
                    if parent.get("type") not in ("con", "workspace"):
                        break  # never past the workspace (outputs are not neighbours)
                    kids = parent.get("nodes", [])
                    if parent.get("layout") == layout and child in kids:
                        i = kids.index(child)
                        if (side in ("right", "down") and i < len(kids) - 1) or (side in ("left", "up") and i > 0):
                            return True
                return False
            if neighbour(direction):
                return f"resize grow {direction} {px} px"
            if neighbour(self.OPPOSITE[direction]):
                return f"resize shrink {self.OPPOSITE[direction]} {px} px"
            return None

        def _trackpoint_focus(self):
            """Directions from the TrackPoint service (pushes on the stick) -> sway focus."""
            import select
            fifo = "/run/macshell/trackpoint"
            while True:
                try:
                    # read+write: we never see end-of-file between pushes
                    fd = os.open(fifo, os.O_RDWR)
                except OSError:
                    time.sleep(3)  # service not running (yet)
                    continue
                buf = b""
                try:
                    while True:
                        if not select.select([fd], [], [], 2)[0]:
                            # quiet: if the service restarted it made a new pipe, so follow it
                            if os.stat(fifo).st_ino != os.fstat(fd).st_ino:
                                break
                            continue
                        buf += os.read(fd, 256)
                        *lines, buf = buf.split(b"\n")
                        for cmd in (l.decode(errors="ignore").strip() for l in lines):
                            if self.TRACKPOINT_CMD.fullmatch(cmd):  # only these few commands, nothing else
                                GLib.idle_add(self._trackpoint_run, cmd)
                except OSError:
                    time.sleep(1)
                finally:
                    os.close(fd)

        def check_battery(self):
            """macOS-style low battery warnings at 10% and 5% while discharging."""
            try:
                level = int(open("/sys/class/power_supply/BAT0/capacity").read())
                status = open("/sys/class/power_supply/BAT0/status").read().strip()
            except (OSError, ValueError):
                return True
            if status != "Discharging":
                self._battery_warned = 100
            elif level <= 5 and self._battery_warned > 5:
                self._battery_warned = 5
                run("notify-send -u critical -i battery-empty 'Battery critically low' "
                    "'Plug in now: the laptop will shut down soon.'")
            elif level <= 10 and self._battery_warned > 10:
                self._battery_warned = 10
                run(f"notify-send -u critical -i battery-caution 'Low Battery' '{level}% remaining. Plug in soon.'")
            return True

        VOLUME_STEP = 5
        # s between steps while a key is held (sway repeats it 40x a second); brightness glides quicker
        REPEAT_GAP = {"volume": 0.12, "brightness": 0.07}
        POP = os.path.join(HERE, "sounds", "volume.wav")

        def change_volume(self, how):
            """Volume keys: set the level ourselves so the OSD shows it at once, then the macOS 'pop'."""
            import re
            from common import output
            got = output("wpctl get-volume @DEFAULT_AUDIO_SINK@")
            m = re.search(r"([\d.]+)", got)
            vol, muted = (float(m.group(1)) * 100 if m else 0.0), "MUTED" in got
            last = getattr(self, "_vol_last", None)
            if last and time.monotonic() - last[0] < 1.0:
                vol, muted = last[1], last[2]  # quick presses: wpctl may not have applied the previous one yet
            if how == "mute":
                muted = not muted
                run(f"wpctl set-mute @DEFAULT_AUDIO_SINK@ {int(muted)}")
            else:
                steps = round(vol / self.VOLUME_STEP) + (1 if how == "up" else -1)
                vol = max(0.0, min(100.0, steps * self.VOLUME_STEP))
                muted = False
                import prefs
                pop = f" && pw-play {GLib.shell_quote(self.POP)}" if prefs.load()["volume_feedback"] else ""
                run(f"wpctl set-mute @DEFAULT_AUDIO_SINK@ 0; wpctl set-volume @DEFAULT_AUDIO_SINK@ {vol / 100:.4f}" + pop)
            self._vol_last = (time.monotonic(), vol, muted)
            level = round(vol)
            if self.control.get_visible():
                self.control.state["vol"], self.control.state["mute"] = level, muted
                self.control.sound.set_value(0 if muted else level, external=True)
            else:
                self.osd.show_level("volume", level, muted)

        def held_too_fast(self, group):
            """Thin out key repeat so holding a key glides at a calm pace; separate presses always count."""
            now = time.monotonic()
            last = getattr(self, "_key_last", {})
            self._key_last = last
            if now - last.get(group, 0.0) < self.REPEAT_GAP[group]:
                return True
            last[group] = now
            return False

        def run_internal(self, action):
            if action == "spotlight":
                self.show_only(self.spotlight)
            elif action == "clipboard":
                if self.spotlight.get_visible() and self.spotlight.filter == "clipboard":
                    self.spotlight.close_panel()
                else:
                    for p in self.panels():
                        if p.get_visible():
                            p.close_panel()
                    self.spotlight.start_filter = "clipboard"
                    self.spotlight.open_panel()
            elif action.startswith("search:"):
                for p in self.panels():
                    if p is not self.spotlight and p.get_visible():
                        p.close_panel()
                self.spotlight.open_with(action.split(":", 1)[1])
            elif action == "launchpad":
                self.show_only(self.launchpad)
            elif action == "control":
                self.show_only(self.control)
            elif action.startswith("ask:"):
                if not self.claude.get_visible():
                    self.show_only(self.claude)
                self.claude.entry.set_text(action.split(":", 1)[1])
                self.claude.submit()
            elif action == "claude":
                self.show_only(self.claude)
            elif action in ("brightness:up", "brightness:down", "volume:up", "volume:down") \
                    and self.held_too_fast(action.split(":")[0]):
                pass
            elif action in ("brightness:up", "brightness:down"):
                level = self.brightness.step(1 if action.endswith("up") else -1)
                if self.control.get_visible():
                    self.control.display.set_value(level, external=True)
                else:
                    self.osd.show_level("brightness", level)
            elif action in ("volume:up", "volume:down", "volume:mute"):
                self.change_volume(action.split(":")[1])
            elif action.startswith("kbd:") and self.kbd.available:
                self.osd.show_level("kbd", self.kbd.step(action.split(":")[1]))
            elif action.startswith("osd:"):
                kind = action.split(":", 1)[1]
                if self.control.get_visible() and kind in ("volume", "brightness"):
                    self.control.external(kind)  # the open Control Center's slider shows it instead
                else:
                    self.osd.show_level(kind)
            elif action.startswith("minimize:") and action.split(":", 1)[1].isdigit():
                # the title bar's yellow button (SwayFX native traffic lights)
                con_id = int(action.split(":", 1)[1])

                def find(node):
                    if node.get("id") == con_id:
                        return node
                    for child in node.get("nodes", []) + node.get("floating_nodes", []):
                        hit = find(child)
                        if hit:
                            return hit
                    return None
                win = find(self.ipc.tree() or {})
                if win:
                    self.taskbar.minimize(win)
            elif action in ("switcher:next", "switcher:prev"):
                self.switcher.step(1 if action.endswith("next") else -1)
            elif action.startswith("media:"):
                self.media.command(action.split(":", 1)[1])
            elif action == "battery":
                self.show_only(self.battery)
            elif action == "mixer":
                self.show_only(self.mixer)
            elif action == "network":
                self.show_only(self.network)
            elif action == "claude:voice":
                # Super key: open Ask Claude and listen; again while listening = done; again = close
                if not self.claude.get_visible():
                    self.show_only(self.claude)
                    self.claude.listen(auto=True)
                elif self.claude.listening:
                    self.claude._voice_finish()
                else:
                    self.claude.close_panel()
            elif action == "notifications":
                self.notifications.toggle_panel()
            elif action == "notifications:clear":
                self.notifications.clear()
            elif action.startswith("dnd:"):
                how = action.split(":", 1)[1]
                self.notifications.set_dnd(not self.notifications.dnd if how == "toggle" else how == "on")
                if self.control.get_visible():
                    self.control.refresh()
            elif action == "quit":
                self.quit()
            elif action == "apple":
                self.show_only(self.apple)
            elif action == "forcequit":
                self.dialog.force_quit()
            elif action == "about":
                self.dialog.about()
            elif action.startswith("confirm:"):
                self.dialog.confirm(action.split(":", 1)[1])
            elif action.startswith("screenshot:"):
                self.screenshot(action.split(":", 1)[1])

        def screenshot(self, kind):
            """full | area (drag a rectangle) | window (the focused window, title bar included)."""
            import prefs
            s = prefs.load()
            folder = os.path.expanduser(s["screenshot_dir"])
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, time.strftime("Screenshot %Y-%m-%d at %H.%M.%S.png"))
            q = GLib.shell_quote(path)
            region = ""
            if kind == "area":
                region = '-g "$(slurp)"'
            elif kind == "window":
                from common import focused_window
                win = focused_window(self.ipc.tree())
                if not win:
                    return
                r, deco = win["rect"], win.get("deco_rect") or {}
                top = r["y"] - deco.get("height", 0)
                region = f"-g '{r['x']},{top} {r['width']}x{r['height'] + r['y'] - top}'"
            then = []
            if s["screenshot_clipboard"]:
                then.append(f"wl-copy --type image/png < {q}")
            if s["screenshot_notify"]:
                where = s["screenshot_dir"].replace("~/", "", 1)
                where += " · copied" if s["screenshot_clipboard"] else ""
                then.append(f"(notify-send -i {q} 'Screenshot' {GLib.shell_quote('Saved to ' + where)} 2>/dev/null || true)")
            # small delay so our own panel has faded out before capture
            run(f"sleep 0.25; grim {region} {q}" + "".join(" && " + t for t in then))

    Shell().run([sys.argv[0]])


if __name__ == "__main__":
    main()
