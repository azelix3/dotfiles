"""macOS-style lock screen: clock on top, profile picture + name + password field below.

Locks with ext-session-lock (via gtk-session-lock), checks the password with PAM
(service "macshell-lock") and accepts a fingerprint through fprintd at the same time.

    lockscreen.py            lock now (stays in the foreground until unlocked)
    lockscreen.py -f         lock, then return once the screen is locked (for swayidle)
    lockscreen.py --boot     first lock after login: fade in from black, slower (with or without -f)
    lockscreen.py --preview  show the design in an ordinary window; Escape closes it

Animated both ways: the background fades in from black and the clock / password field glide in;
on unlock they fade out and reveal.py takes over with the same blurred background, waits for the
desktop to be up and then fades, so the desktop comes into focus instead of popping in.
"""
import os
import sys

if __name__ == "__main__" and "-f" in sys.argv and "--preview" not in sys.argv:
    # Like swaylock -f: start the real lock screen as a separate process and return once the
    # screen is locked. Done before importing GTK: forking a process that already loaded GTK
    # (and its threads) breaks D-Bus in the child, which disabled fingerprint unlock.
    import subprocess
    r, w = os.pipe()
    try:
        with open(f"/proc/{os.getppid()}/cmdline", "rb") as f:
            caller = f.read().replace(b"\0", b" ").decode(errors="replace").strip()[:120]
    except OSError:
        caller = "?"
    env = dict(os.environ, MACSHELL_LOCK_NOTIFY_FD=str(w), MACSHELL_LOCK_CALLER=caller)
    subprocess.Popen([sys.executable, os.path.abspath(__file__)] + [a for a in sys.argv[1:] if a != "-f"], env=env, pass_fds=(w,), start_new_session=True)
    os.close(w)
    sys.exit(0 if os.read(r, 1) == b"1" else 1)

import getpass  # noqa: E402
import math  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

import gi  # noqa: E402
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
BACKGROUND = os.path.join(HERE, "lockscreen.png")
FACE = os.path.expanduser("~/.face")
FP_LOG = os.path.expanduser("~/.cache/macshell/fingerprint.log")


def fp_log(msg):
    """Trace of the reader's life on the lock screen (kept small)."""
    try:
        if os.path.getsize(FP_LOG) > 200_000:
            os.replace(FP_LOG, FP_LOG + ".1")
    except OSError:
        pass
    try:
        with open(FP_LOG, "a") as f:
            f.write(f"{time.strftime('%F %T')} [{os.getpid()}] {msg}\n")
    except OSError:
        pass
PAM_SERVICE = "macshell-lock"
REVEAL = os.path.join(HERE, "reveal.py")
#                 black fade (s)  clock in (start, length)  login in (start, length)
INTRO = {"boot": (1.0,            (0.35, 0.8),               (0.6, 0.8)),
         "lock": (0.35,           (0.1, 0.45),               (0.2, 0.45))}
OUTRO = 0.3       # clock / login fade out on unlock (s)
SLIDE = 28        # how far they glide (px)


def ease(t):
    """Ease-out cubic on 0..1 (clamped)."""
    t = min(1.0, max(0.0, t))
    return 1 - (1 - t) ** 3

CSS = b"""
* { font-family: "Inter", sans-serif; color: #ffffff; }
.lock-date { font-size: 22px; font-weight: 600; color: rgba(255, 255, 255, 0.85); }
.lock-time { font-size: 112px; font-weight: 700; color: rgba(255, 255, 255, 0.90); }
.lock-name { font-size: 17px; font-weight: 600; }
.lock-placeholder { font-size: 14px; color: rgba(255, 255, 255, 0.60); }
.lock-hint { font-size: 12.5px; color: rgba(255, 255, 255, 0.70); }
.lock-hint.error { color: #ffb4ad; }
.lock-entry-box {
    background-color: rgba(255, 255, 255, 0.18);
    border: 1px solid rgba(255, 255, 255, 0.28);
    border-top-color: rgba(255, 255, 255, 0.42);
    border-radius: 99px;
    padding: 0 4px 0 14px;
    min-height: 34px;
}
.lock-entry {
    background: none;
    border: none;
    box-shadow: none;
    outline: none;
    color: #ffffff;
    caret-color: #ffffff;
    font-size: 14px;
    min-height: 32px;
    padding: 0;
}
.lock-go {
    min-width: 26px;
    min-height: 26px;
    padding: 0;
    border-radius: 99px;
    border: none;
    background-image: none;
    background-color: rgba(255, 255, 255, 0.28);
    box-shadow: none;
}
.lock-go:hover { background-color: rgba(255, 255, 255, 0.40); }
"""


def display_name():
    """Name shown under the avatar: the login name (the account's full name is not used)."""
    return getpass.getuser()


# --------------------------------------------------------------------------- auth

def check_password(password):
    """True if PAM accepts the password (runs in a worker thread; failures take ~2 s by design)."""
    import PAM
    user = getpass.getuser()

    def conv(_auth, queries, _data):
        replies = []
        for _query, kind in queries:
            if kind == PAM.PAM_PROMPT_ECHO_OFF:
                replies.append((password, 0))
            elif kind == PAM.PAM_PROMPT_ECHO_ON:
                replies.append((user, 0))
            else:
                replies.append(("", 0))
        return replies

    service = PAM_SERVICE if os.path.exists(f"/etc/pam.d/{PAM_SERVICE}") else "login"
    auth = PAM.pam()
    auth.start(service)
    auth.set_item(PAM.PAM_USER, user)
    auth.set_item(PAM.PAM_CONV, conv)
    try:
        auth.authenticate()
        auth.acct_mgmt()
        return True
    except PAM.error:
        return False


class Fingerprint:
    """Keeps an fprintd verification running; calls on_match() / on_status(text).

    Survives suspend: closing the lid locks right before the machine sleeps, and the USB sensor is
    reset on wake, which kills the verification session. So the sensor is released when logind
    announces sleep and claimed afresh on wake; any error/disconnect also re-opens it (with retries).
    A watchdog checks fprintd's finger-needed (= the sensor's light is on): a verification that is
    "running" but not waiting for a finger (stale claim after wake, missed wake signal) is re-opened."""

    RETRY_MS = (300, 800, 1500, 3000, 5000)
    WATCH_MS = 3000

    def __init__(self, on_match, on_status):
        self.on_match, self.on_status = on_match, on_status
        self.device = None
        self.available = False
        self._signal_id = 0
        self._retry = 0
        self._retry_src = 0
        self._sleeping = False
        self._idle_ticks = 0
        self._watch_src = 0
        self._no_fingers = False
        try:
            self.bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        except GLib.Error:
            return
        self.bus.signal_subscribe("org.freedesktop.login1", "org.freedesktop.login1.Manager", "PrepareForSleep",
                                  "/org/freedesktop/login1", None, Gio.DBusSignalFlags.NONE, self._on_sleep)
        self.available = self._open()
        fp_log(f"lock started, reader {'armed' if self.available else 'not available'}")
        self._watch_src = GLib.timeout_add(self.WATCH_MS, self._watch)

    def _finger_needed(self):
        try:
            r = self.bus.call_sync("net.reactivated.Fprint", self.device.get_object_path(),
                                   "org.freedesktop.DBus.Properties", "Get",
                                   GLib.Variant("(ss)", ("net.reactivated.Fprint.Device", "finger-needed")),
                                   None, Gio.DBusCallFlags.NONE, 2000, None)
            return bool(r.unpack()[0])
        except GLib.Error as err:
            fp_log(f"finger-needed query failed: {err.message}")
            return False

    def _watch(self):
        if self._sleeping or self._retry_src:
            self._idle_ticks = 0
            return True
        if self.device is None:
            if not self._no_fingers:  # e.g. busy at start (another locker had it): keep trying
                fp_log("watchdog: no reader claimed, re-opening")
                self._reopen_later()
            return True
        if self._finger_needed():
            self._idle_ticks = 0
            return True
        self._idle_ticks += 1  # a scan in progress also clears it briefly, so need two in a row
        if self._idle_ticks >= 2:
            fp_log("watchdog: verifying but sensor not waiting for a finger, re-opening")
            self._idle_ticks = 0
            self._retry = 0
            self._reopen_later()
        return True

    def _open(self):
        """Find the reader, check there are fingers, claim it and start verifying. False if impossible now."""
        self._close()
        try:
            manager = Gio.DBusProxy.new_sync(self.bus, Gio.DBusProxyFlags.NONE, None, "net.reactivated.Fprint",
                                             "/net/reactivated/Fprint/Manager", "net.reactivated.Fprint.Manager", None)
            path = manager.call_sync("GetDefaultDevice", None, Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]
            self.device = Gio.DBusProxy.new_sync(self.bus, Gio.DBusProxyFlags.NONE, None, "net.reactivated.Fprint",
                                                 path, "net.reactivated.Fprint.Device", None)
            user = getpass.getuser()
            fingers = self._call("ListEnrolledFingers", GLib.Variant("(s)", (user,)))
            if not fingers or not fingers[0]:
                fp_log("no enrolled fingers")
                self._no_fingers = True
                self.device = None
                return False
            self._call("Claim", GLib.Variant("(s)", (user,)))
            self._signal_id = self.device.connect("g-signal", self._on_signal)
            self._call("VerifyStart", GLib.Variant("(s)", ("any",)))
        except GLib.Error as err:
            fp_log(f"open failed: {err.message}")
            self._close()
            return False
        fp_log("claimed, verifying")
        self._retry = 0
        self.available = True
        return True

    def _close(self):
        if self.device is None:
            return
        if self._signal_id:
            self.device.disconnect(self._signal_id)
            self._signal_id = 0
        for method in ("VerifyStop", "Release"):
            try:
                self._call(method)
            except GLib.Error:
                pass
        self.device = None

    def _call(self, method, args=None):
        result = self.device.call_sync(method, args, Gio.DBusCallFlags.NONE, 5000, None)
        return result.unpack() if result else None

    def _reopen_later(self):
        """Re-open with back-off (the reader takes a moment to come back after wake / USB reset)."""
        if self._retry_src or self._sleeping:
            return
        delay = self.RETRY_MS[min(self._retry, len(self.RETRY_MS) - 1)]
        self._retry += 1

        def go():
            self._retry_src = 0
            if not self._sleeping and not self._open():
                self._reopen_later()
            return False
        self._retry_src = GLib.timeout_add(delay, go)

    def _on_sleep(self, _bus, _sender, _path, _iface, _signal, params):
        going = params.unpack()[0]
        fp_log("PrepareForSleep " + ("(going to sleep): releasing" if going else "(woke up): re-opening"))
        self._sleeping = going
        if going:
            if self._retry_src:
                GLib.source_remove(self._retry_src)
                self._retry_src = 0
            self._close()  # let the sensor suspend cleanly
        else:
            self._retry = 0
            self._reopen_later()

    def _restart(self):
        try:
            self._call("VerifyStop")
        except GLib.Error:
            pass
        try:
            self._call("VerifyStart", GLib.Variant("(s)", ("any",)))
        except GLib.Error as err:
            fp_log(f"VerifyStart failed: {err.message}")
            self._reopen_later()  # claim lost (device reset / fprintd restarted)
        return False

    def _on_signal(self, _proxy, _sender, signal, params):
        if signal != "VerifyStatus":
            return
        result, done = params.unpack()
        fp_log(f"VerifyStatus {result} done={done}")
        if result == "verify-match":
            self.on_match()
            return
        if result == "verify-no-match":
            self.on_status("Fingerprint not recognised", True)
        elif result in ("verify-retry-scan", "verify-swipe-too-short", "verify-finger-not-centered",
                        "verify-remove-and-retry"):
            self.on_status("Try again", True)
        elif result in ("verify-disconnected", "verify-unknown-error"):
            self._reopen_later()
            return
        if done:
            GLib.timeout_add(400, self._restart)

    def release(self):
        self._sleeping = True  # no more re-opening
        fp_log("lock ended, releasing")
        if self._watch_src:
            GLib.source_remove(self._watch_src)
            self._watch_src = 0
        if self._retry_src:
            GLib.source_remove(self._retry_src)
            self._retry_src = 0
        self._close()
        self.available = False


# --------------------------------------------------------------------------- UI

class Avatar(Gtk.DrawingArea):
    SIZE = 84

    def __init__(self):
        super().__init__()
        self.set_size_request(self.SIZE, self.SIZE)
        self.set_halign(Gtk.Align.CENTER)
        self.pixbuf = None
        if os.path.exists(FACE):
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file(FACE)
                side = min(pb.get_width(), pb.get_height())
                pb = pb.new_subpixbuf((pb.get_width() - side) // 2, (pb.get_height() - side) // 2, side, side)
                self.pixbuf = pb.scale_simple(self.SIZE, self.SIZE, GdkPixbuf.InterpType.BILINEAR)
            except GLib.Error:
                self.pixbuf = None
        self.connect("draw", self._draw)

    def _draw(self, _w, cr):
        s = self.SIZE
        cr.arc(s / 2, s / 2, s / 2, 0, 2 * math.pi)
        cr.clip()
        if self.pixbuf:
            Gdk.cairo_set_source_pixbuf(cr, self.pixbuf, 0, 0)
            cr.paint()
        else:
            # macOS-style monogram: grey gradient disc with the first initial
            import cairo
            g = cairo.LinearGradient(0, 0, 0, s)
            g.add_color_stop_rgb(0, 0.66, 0.67, 0.70)
            g.add_color_stop_rgb(1, 0.45, 0.46, 0.50)
            cr.set_source(g)
            cr.paint()
            layout = self.create_pango_layout(display_name()[:1].upper())
            layout.set_font_description(Pango.FontDescription("Inter Semi-Bold 36"))
            w, h = layout.get_pixel_size()
            cr.move_to((s - w) / 2, (s - h) / 2)
            cr.set_source_rgb(1, 1, 1)
            from gi.repository import PangoCairo
            PangoCairo.show_layout(cr, layout)
        cr.reset_clip()
        cr.new_path()  # drop the text's current point so no line is drawn to the ring
        cr.arc(s / 2, s / 2, s / 2 - 0.5, 0, 2 * math.pi)
        cr.set_source_rgba(1, 1, 1, 0.35)
        cr.set_line_width(1)
        cr.stroke()
        return False


class LockWindow(Gtk.Window):
    def __init__(self, screen, with_auth):
        super().__init__()
        self.screen = screen
        self.bg = None
        self.dark = 1.0   # black over the background, faded out by the intro
        self.connect("draw", self._draw_bg)
        self.set_app_paintable(True)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(root)
        top = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        top.set_margin_top(70)
        self.top, self.bottom = top, None
        self.date = Gtk.Label()
        self.date.get_style_context().add_class("lock-date")
        self.time = Gtk.Label()
        self.time.get_style_context().add_class("lock-time")
        top.pack_start(self.date, False, False, 0)
        top.pack_start(self.time, False, False, 0)
        root.pack_start(top, False, False, 0)
        self.tick()
        GLib.timeout_add_seconds(1, self.tick)

        if with_auth:
            bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            bottom.set_halign(Gtk.Align.CENTER)
            bottom.set_valign(Gtk.Align.END)
            bottom.set_margin_bottom(110)
            self.bottom = bottom
            bottom.pack_start(Avatar(), False, False, 0)
            name = Gtk.Label(label=display_name())
            name.get_style_context().add_class("lock-name")
            bottom.pack_start(name, False, False, 0)

            self.entry_box = Gtk.Box(spacing=6)
            self.entry_box.get_style_context().add_class("lock-entry-box")
            self.entry_box.set_size_request(240, -1)
            self.entry_box.set_halign(Gtk.Align.CENTER)
            self.entry = Gtk.Entry()
            self.entry.set_visibility(False)
            self.entry.set_invisible_char("●")
            self.entry.set_hexpand(True)
            self.entry.get_style_context().add_class("lock-entry")
            self.entry.connect("activate", lambda *_: screen.submit())
            self.entry.connect("changed", lambda *_: self.go.set_visible(bool(self.entry.get_text())))
            # GTK hides placeholders on focused entries, and this one always has focus
            field = Gtk.Overlay()
            field.add(self.entry)
            self.placeholder = Gtk.Label(label="Enter Password", xalign=0)
            self.placeholder.get_style_context().add_class("lock-placeholder")
            field.add_overlay(self.placeholder)
            field.set_overlay_pass_through(self.placeholder, True)
            self.entry.connect("changed", lambda *_: self.placeholder.set_visible(not self.entry.get_text()))
            self.entry_box.pack_start(field, True, True, 0)
            self.go = Gtk.Button()
            self.go.get_style_context().add_class("lock-go")
            self.go.add(Gtk.Image.new_from_icon_name("go-next-symbolic", Gtk.IconSize.MENU))
            self.go.set_valign(Gtk.Align.CENTER)
            self.go.connect("clicked", lambda *_: screen.submit())
            self.entry_box.pack_start(self.go, False, False, 0)
            self.entry_box.set_margin_top(6)
            bottom.pack_start(self.entry_box, False, False, 0)

            self.hint = Gtk.Label()
            self.hint.get_style_context().add_class("lock-hint")
            bottom.pack_start(self.hint, False, False, 0)
            root.pack_end(bottom, True, True, 0)

        self.connect("key-press-event", self._on_key)

    def _on_key(self, _w, ev):
        if ev.keyval == Gdk.KEY_Escape:
            if self.screen.preview:
                Gtk.main_quit()
            elif hasattr(self, "entry"):
                self.entry.set_text("")
            return True
        return False

    def tick(self):
        now = time.localtime()
        self.date.set_text(time.strftime("%A %-d %B", now))
        self.time.set_text(time.strftime("%H:%M", now))
        return True

    def _draw_bg(self, _w, cr):
        w, h = self.get_allocated_width(), self.get_allocated_height()
        if not self.bg or (self.bg.get_width(), self.bg.get_height()) != (w, h):
            try:
                self.bg = GdkPixbuf.Pixbuf.new_from_file_at_scale(BACKGROUND, w, h, False)
            except GLib.Error:
                self.bg = None
        if self.bg:
            Gdk.cairo_set_source_pixbuf(cr, self.bg, 0, 0)
        else:
            cr.set_source_rgb(0.07, 0.10, 0.20)
        cr.paint()
        if self.dark > 0:
            cr.set_source_rgba(0, 0, 0, self.dark)
            cr.paint()
        return False

    def pose(self, dark, top, bottom):
        """One animation frame: black over the background, and how far in (0..1) the clock and
        the login part are (opacity + a short glide: the clock from above, the login from below)."""
        if dark != self.dark:
            self.dark = dark
            self.queue_draw()
        self.top.set_opacity(top)
        self.top.set_margin_top(70 - round(SLIDE * (1 - top)))
        if self.bottom:
            self.bottom.set_opacity(bottom)
            self.bottom.set_margin_bottom(110 - round(SLIDE * (1 - bottom)))

    def shake(self):
        offsets = [14, -12, 10, -8, 6, -4, 2, 0]

        def step():
            if not offsets:
                return False
            d = offsets.pop(0)
            self.entry_box.set_margin_start(max(d, 0) * 2)
            self.entry_box.set_margin_end(max(-d, 0) * 2)
            return True
        GLib.timeout_add(35, step)


class LockScreen:
    def __init__(self, preview=False, notify_fd=None, boot=False):
        self.preview = preview
        self.unlocking = False
        self.notify_fd = notify_fd
        self.busy = False
        self.lock = None
        css = Gtk.CssProvider()
        css.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 10)
        display = Gdk.Display.get_default()
        monitors = [display.get_monitor(i) for i in range(display.get_n_monitors())]
        primary = display.get_primary_monitor() or monitors[0]
        self.windows = []
        self.auth_window = None
        if not preview:
            gi.require_version("GtkSessionLock", "0.1")
            from gi.repository import GtkSessionLock
            self.lock = GtkSessionLock.prepare_lock()
            self.lock.connect("locked", self._on_locked)
            self.lock.connect("finished", self._on_finished)
            self.lock.lock_lock()
        for mon in monitors:
            win = LockWindow(self, with_auth=(mon == primary))
            if win is not None and mon == primary:
                self.auth_window = win
            if self.lock:
                self.lock.new_surface(win, mon)
            else:
                geo = mon.get_geometry()
                win.set_default_size(geo.width, geo.height)
                win.fullscreen()
            win.show_all()
            if mon == primary:
                win.go.set_visible(False)
            win.pose(1.0, 0.0, 0.0)
            self.windows.append(win)
        self.auth_window.present()
        self.auth_window.entry.grab_focus()
        self.fingerprint = Fingerprint(self.unlock, self.status) if not preview else None
        self.status(None)
        self._intro(INTRO["boot" if boot else "lock"])

    # ------------------------------------------------------------------ animation

    def _animate(self, length, frame, done=None):
        """Call frame(t) with t going 0 -> 1 over `length` seconds, in step with the display."""
        start = time.monotonic()

        def tick(*_):
            t = min(1.0, (time.monotonic() - start) / length)
            frame(t)
            if t >= 1.0:
                if done:
                    done()
                return False
            return True
        self.auth_window.add_tick_callback(tick)

    def _intro(self, timing):
        black, (c0, cl), (l0, ll) = timing
        total = max(black, c0 + cl, l0 + ll)

        def frame(t):
            if self.unlocking:
                return
            s = t * total
            dark = 1 - (1 - math.cos(math.pi * min(1.0, s / black))) / 2
            for win in self.windows:
                win.pose(dark, ease((s - c0) / cl), ease((s - l0) / ll))
        self._animate(total, frame)

    def _on_locked(self, _lock):
        if self.notify_fd is not None:
            os.write(self.notify_fd, b"1")
            os.close(self.notify_fd)
            self.notify_fd = None

    def _on_finished(self, _lock):
        # The compositor refused the lock or ended it (e.g. another locker took over)
        fp_log("session lock finished/refused by the compositor, quitting")
        if self.fingerprint:
            self.fingerprint.release()
        Gtk.main_quit()

    def status(self, text, error=False):
        hint = self.auth_window.hint
        ctx = hint.get_style_context()
        if text is None:
            fp = self.fingerprint and self.fingerprint.available
            text = "Touch the fingerprint reader or enter your password" if fp else "Enter your password"
            error = False
        hint.set_text(text)
        (ctx.add_class if error else ctx.remove_class)("error")
        if error:
            GLib.timeout_add(2500, lambda: self.status(None) or False)

    def submit(self):
        win = self.auth_window
        password = win.entry.get_text()
        if self.busy or not password:
            return
        self.busy = True
        win.entry.set_sensitive(False)
        if self.preview:
            GLib.timeout_add(600, lambda: self._checked(False) or False)
            return

        def work():
            ok = check_password(password)
            GLib.idle_add(self._checked, ok)
        threading.Thread(target=work, daemon=True).start()

    def _checked(self, ok):
        win = self.auth_window
        self.busy = False
        if ok:
            self.unlock()
            return False
        win.entry.set_sensitive(True)
        win.entry.set_text("")
        win.entry.grab_focus()
        win.shake()
        self.status("Incorrect password", True)
        return False

    def unlock(self):
        """Fade the clock / login out while reveal.py puts the blurred background up under the lock;
        once both are done the lock goes and reveal.py fades into the desktop."""
        if self.unlocking:
            return
        self.unlocking = True
        if self.fingerprint:
            self.fingerprint.release()
        self._pending = {"outro", "reveal"}
        if self.preview:
            self._pending.discard("reveal")
        else:
            self._start_reveal()
        start = {w: (w.dark, w.top.get_opacity(), w.bottom.get_opacity() if w.bottom else 0) for w in self.windows}

        def frame(t):
            k = 1 - ease(t)
            for w, (dark, top, bottom) in start.items():
                w.pose(dark * k, top * k, bottom * k)
        self._animate(OUTRO, frame, lambda: self._step_done("outro"))

    def _start_reveal(self):
        import subprocess
        try:
            r, w = os.pipe()
            subprocess.Popen([sys.executable, REVEAL], env=dict(os.environ, MACSHELL_REVEAL_FD=str(w)),
                             pass_fds=(w,), start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            os.close(w)
        except OSError:
            self._step_done("reveal")
            return

        def on_ready(fd, _cond):
            os.close(fd)
            self._step_done("reveal")
            return False
        GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, r, GLib.IOCondition.IN | GLib.IOCondition.HUP, on_ready)
        GLib.timeout_add(1500, lambda: self._step_done("reveal") or False)  # don't hang on a broken reveal

    def _step_done(self, step):
        if step not in self._pending:
            return
        self._pending.discard(step)
        if self._pending:
            return
        if self.lock:
            self.lock.unlock_and_destroy()
            Gdk.Display.get_default().sync()
        Gtk.main_quit()


def main():
    preview = "--preview" in sys.argv
    fd = os.environ.pop("MACSHELL_LOCK_NOTIFY_FD", None)
    caller = os.environ.pop("MACSHELL_LOCK_CALLER", None)
    if not preview:
        # One lock screen at a time: swayidle and friends can ask twice at once (seen on lid close),
        # and both copies would fight over the fingerprint reader before the compositor refuses one.
        import fcntl
        global _instance_lock
        _instance_lock = open(os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "macshell-lock.lock"), "w")
        try:
            fcntl.flock(_instance_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fp_log(f"already locked, second request ignored (caller: {caller or os.getppid()})")
            if fd:
                os.write(int(fd), b"1")  # the screen is locked, which is what the caller waits for
            return
        fp_log(f"lock requested by: {caller or os.getppid()}")
    LockScreen(preview=preview, notify_fd=int(fd) if fd else None, boot="--boot" in sys.argv)
    Gtk.main()


_instance_lock = None


if __name__ == "__main__":
    main()
