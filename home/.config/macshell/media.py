"""Now Playing on the taskbar, next to the visualizer: follows every MPRIS player (playerctl) and shows
one of them with cover, title / artist, a progress line and previous / play-pause / next.

Which player: the music app chosen in System Settings › Default Apps (Tidal by default) while it plays.
Anything else (YouTube in the browser, ...) only takes over while that app isn't playing; once that is
paused too, the music app (paused) comes back. With nothing to show, the widget becomes its launcher
(icon + "Open <App>"). Clicking the cover / title always brings it up (focus, or launch it). Electron apps
(tidal-hifi) also register a second "chromium.instance<pid>" player for the same process; that duplicate
is dropped (found by the D-Bus owner's pid)."""
import hashlib
import math
import os
import signal
import subprocess
import threading
import time
import urllib.request

import cairo
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango

from common import icon_image, run

DIR = os.path.expanduser("~/.cache/macshell/media")
ART_PX = 30            # cover size on the taskbar (logical px)
TEXT_W = 170           # width of the title / artist column
FIELDS = ("player", "status", "title", "artist", "art", "length", "position")
FORMAT = "\t".join("{{%s}}" % f for f in ("playerName", "status", "title", "artist", "mpris:artUrl",
                                          "mpris:length", "position"))


def _die_with_parent():
    import ctypes
    ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG


def _owner_pid(name):
    try:
        out = subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.DBus",
                              "--object-path", "/org/freedesktop/DBus", "--method",
                              "org.freedesktop.DBus.GetConnectionUnixProcessID",
                              "org.mpris.MediaPlayer2." + name],
                             capture_output=True, text=True, timeout=2).stdout
        return int(out.split()[1].rstrip(",)"))
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return 0


class Favourite:
    """The music app from System Settings (prefs "music_app"), re-read when settings.json changes."""
    _stamp = None
    desktop_id, name, binary = "tidal-hifi.desktop", "TIDAL", "tidal-hifi"

    @classmethod
    def refresh(cls):
        """Returns True when the choice changed."""
        import prefs
        try:
            stamp = os.stat(prefs.SETTINGS).st_mtime
        except OSError:
            stamp = 0
        if stamp == cls._stamp:
            return False
        cls._stamp = stamp
        app_id = prefs.load().get("music_app") or "tidal-hifi.desktop"
        if app_id == cls.desktop_id and cls.binary:
            return False
        cls.desktop_id = app_id
        cls.name = prefs.desktop_entry(app_id).get("Name") or app_id[:-8]
        cls.binary = prefs.desktop_binary(app_id) or app_id[:-8]
        return True

    @classmethod
    def owns(cls, player, comm):
        """Is this MPRIS player (bus name suffix + process name) the music app?"""
        keys = {k.lower() for k in (cls.binary, cls.desktop_id[:-8].rsplit(".", 1)[-1], cls.name.split()[0]) if k}
        player, comm = player.lower(), comm.lower()
        return any(player.startswith(k) or comm.startswith(k[:15]) for k in keys)

    @classmethod
    def display(cls):
        """"TIDAL" → "Tidal", "Spotify" stays."""
        return cls.name.title() if cls.name.isupper() and len(cls.name) > 3 else cls.name


Favourite.refresh()


def _comm(pid):
    try:
        with open(f"/proc/{pid}/comm") as f:
            return f.read().strip()
    except OSError:
        return ""


class MediaFeed:
    """Player tracking; hands the chosen player's state (or None) to `listener` on the main loop."""

    def __init__(self, listener):
        os.makedirs(DIR, exist_ok=True)
        self.listener = listener
        self.players = {}
        self.current = None
        self._pids = {}        # player name -> (pid, is_tidal)
        self._art_url = None
        self._art_path = ""
        self._last = None
        self._tidal_running = False
        self._publish()
        threading.Thread(target=self._follow, daemon=True).start()
        GLib.timeout_add(500, self._tick)
        GLib.timeout_add_seconds(4, self._resync)
        GLib.timeout_add_seconds(3, self._prune)
        GLib.timeout_add_seconds(2, self._watch_tidal)

    # ------------------------------------------------------------------ players

    def _identify(self, name):
        """(pid, is_tidal) of a player, cached; runs on the reader thread (it calls gdbus)."""
        if name not in self._pids:
            pid = _owner_pid(name)
            self._pids[name] = (pid, Favourite.owns(name, _comm(pid)))
        return self._pids[name]

    def _follow(self):
        while True:
            try:
                proc = subprocess.Popen(["playerctl", "-a", "-F", "metadata", "--format", FORMAT],
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                        preexec_fn=_die_with_parent)
                for line in proc.stdout:
                    parts = line.rstrip("\n").split("\t")
                    if len(parts) == len(FIELDS):
                        info = dict(zip(FIELDS, parts))
                        if not info["player"]:
                            continue
                        info["pid"], info["tidal"] = self._identify(info["player"])
                        # an Electron app's twin (chromium.instance<pid>): same song, skip it
                        if info["tidal"] and info["player"].startswith("chromium.instance"):
                            continue
                        GLib.idle_add(self._update, info)
                proc.wait()
            except OSError:
                pass
            time.sleep(3)

    def _update(self, info):
        name = info["player"]
        if not info["title"] and not info["status"]:
            self.players.pop(name, None)
        else:
            info["at"] = info["seen"] = time.monotonic()
            self.players[name] = info
        self._choose()
        return False

    def _choose(self):
        def newest(pool):
            return max(pool, key=lambda p: p["seen"]) if pool else None
        ps = [p for p in self.players.values() if p["title"]]
        tidal = [p for p in ps if p["tidal"]]
        other = [p for p in ps if not p["tidal"]]
        playing = lambda pool: [p for p in pool if p["status"] == "Playing"]
        paused = lambda pool: [p for p in pool if p["status"] == "Paused"]
        self.current = (newest(playing(tidal)) or newest(playing(other))
                        or newest(paused(tidal)) or newest(paused(other)))
        if self.current:
            self._load_art(self.current["art"])
        else:
            self._art_url = None  # next track loads its cover afresh
        self._publish()

    def command(self, what):
        """media:prev / media:play / media:next."""
        p = self.current
        if not p:
            return
        cmd = {"prev": "previous", "play": "play-pause", "next": "next"}.get(what)
        if cmd:
            run(f"playerctl -p {GLib.shell_quote(p['player'])} {cmd}")

    # ------------------------------------------------------------------ output

    def _progress(self):
        p = self.current
        try:
            length = int(p["length"] or 0) / 1e6
            pos = int(p["position"] or 0) / 1e6
        except ValueError:
            return 0.0
        if p["status"] == "Playing":
            pos += time.monotonic() - p["at"]
        return max(0.0, min(1.0, pos / length)) if length > 0 else 0.0

    def _publish(self):
        p = self.current
        if not p:
            state = {"idle": True, "running": self._tidal_running}
        else:
            state = {"title": p["title"], "artist": p["artist"], "playing": p["status"] == "Playing",
                     "progress": round(self._progress(), 3), "art": self._art_path,
                     "tidal": p["tidal"], "player": p["player"], "idle": False}
        if state != self._last:
            self._last = state
            self.listener(state)

    def _tick(self):
        if self.current and self.current["status"] == "Playing":
            self._publish()  # moves the progress line
        return True

    def _prune(self):
        """playerctl --follow says nothing when a player quits: drop players that no longer exist."""
        if not self.players:
            return True

        def read():
            try:
                out = subprocess.run(["playerctl", "-l"], capture_output=True, text=True, timeout=2).stdout
            except (OSError, subprocess.TimeoutExpired):
                return
            GLib.idle_add(self._keep_only, set(out.split()))
        threading.Thread(target=read, daemon=True).start()
        return True

    def _keep_only(self, alive):
        gone = [name for name in self.players if name not in alive]
        if gone:
            for name in gone:
                del self.players[name]
                self._pids.pop(name, None)
            self._choose()
        return False

    def _watch_tidal(self):
        """Is the music app open at all (for the launcher's "Open <App>" / "Not Playing" line)?"""
        if Favourite.refresh():  # a different music app was chosen in System Settings
            self._pids = {n: (pid, Favourite.owns(n, _comm(pid))) for n, (pid, _f) in self._pids.items()}
            for name, info in self.players.items():
                info["tidal"] = self._pids.get(name, (0, False))[1]
            self._last = None  # republish even if nothing else changed
            self.listener({"app_changed": True})
            self._choose()
        binary = Favourite.binary[:15]

        def read():
            try:
                alive = subprocess.run(["pgrep", "-x", binary], capture_output=True,
                                       timeout=2).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                return
            GLib.idle_add(self._set_tidal_running, alive)
        threading.Thread(target=read, daemon=True).start()
        return True

    def _set_tidal_running(self, alive):
        if alive != self._tidal_running:
            self._tidal_running = alive
            self._publish()
        return False

    def _resync(self):
        """Players don't report seeking, so re-read the position now and then."""
        p = self.current
        if p and p["status"] == "Playing":
            name = p["player"]

            def read():
                try:
                    out = subprocess.run(["playerctl", "-p", name, "position"], capture_output=True,
                                         text=True, timeout=2).stdout.strip()
                    GLib.idle_add(self._set_position, name, float(out))
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    pass
            threading.Thread(target=read, daemon=True).start()
        return True

    def _set_position(self, name, seconds):
        p = self.players.get(name)
        if p:
            p["position"], p["at"] = str(int(seconds * 1e6)), time.monotonic()
        return False

    # ------------------------------------------------------------------ artwork

    def _load_art(self, url):
        if url == self._art_url:
            return
        self._art_url = url

        def fetch():
            out = ""
            try:
                path = None
                if url.startswith("file://"):
                    path = urllib.request.url2pathname(url[7:])
                elif url.startswith(("http://", "https://")):
                    path = os.path.join(DIR, "dl-" + hashlib.sha1(url.encode()).hexdigest())
                    if not os.path.exists(path):
                        with urllib.request.urlopen(url, timeout=5) as r, open(path + ".tmp", "wb") as f:
                            f.write(r.read(5_000_000))
                        os.replace(path + ".tmp", path)
                if path:
                    out = path
                    self._clean()
            except Exception:
                out = ""
            GLib.idle_add(self._art_ready, url, out)
        if url:
            threading.Thread(target=fetch, daemon=True).start()
        else:
            self._art_ready(url, "")

    @staticmethod
    def _clean():
        for old in os.listdir(DIR):  # keep the folder small
            full = os.path.join(DIR, old)
            if old.startswith(("art-", "dl-")) and time.time() - os.path.getmtime(full) > 3600:
                os.remove(full)

    def _art_ready(self, url, path):
        if url == self._art_url:
            self._art_path = path
            self._publish()
        return False


class NowPlaying(Gtk.Box):
    """Taskbar widget: cover, title / artist over a progress line, then the three controls."""

    def __init__(self, send):
        super().__init__(spacing=2)
        self.send = send            # send("prev" | "play" | "next" | "open")
        self.get_style_context().add_class("tb-media")
        self.set_valign(Gtk.Align.CENTER)
        self.set_no_show_all(True)
        self._art_src = None
        self._progress = 0.0

        info = Gtk.EventBox()
        info.set_visible_window(False)
        row = Gtk.Box(spacing=8)
        row.get_style_context().add_class("tb-media-info")  # the EventBox itself draws no CSS
        info.add(row)
        info.connect("enter-notify-event", lambda *_: self._hover(row, True))
        info.connect("leave-notify-event", lambda _w, ev: ev.detail != Gdk.NotifyType.INFERIOR
                     and self._hover(row, False))
        info.connect("button-press-event", lambda _w, ev: ev.button == 1
                     and row.get_style_context().add_class("pressed"))
        info.connect("button-release-event", self._on_release, row)
        self.cover = Gtk.DrawingArea()
        self.cover.set_size_request(ART_PX, ART_PX)
        self.cover.set_valign(Gtk.Align.CENTER)
        self.cover.connect("draw", self._draw_cover)
        self._pix = None
        self._icon_pix = self._launcher_icon()
        row.pack_start(self.cover, False, False, 0)
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        col.set_valign(Gtk.Align.CENTER)
        col.set_size_request(TEXT_W, -1)
        self.title = self._label("tb-media-title")
        self.artist = self._label("tb-media-artist")
        self.bar = Gtk.DrawingArea()
        self.bar.set_size_request(TEXT_W, 5)
        self.bar.connect("draw", self._draw_bar)
        for w in (self.title, self.artist, self.bar):
            col.pack_start(w, False, False, 0)
        row.pack_start(col, False, False, 0)
        self.pack_start(info, False, False, 0)

        self.play_img = icon_image("media-playback-start-symbolic", 16)
        self.buttons = []
        for icon, what in (("media-skip-backward-symbolic", "prev"), (None, "play"),
                           ("media-skip-forward-symbolic", "next")):
            b = Gtk.Button()
            b.set_relief(Gtk.ReliefStyle.NONE)
            b.get_style_context().add_class("tb-media-btn")
            b.add(self.play_img if icon is None else icon_image(icon, 14))
            b.connect("clicked", lambda _b, w=what: self.send(w))
            b.connect("enter-notify-event", lambda b, _e: self._cursor(b, "pointer"))
            b.connect("leave-notify-event", lambda b, _e: self._cursor(b, None))
            b.set_valign(Gtk.Align.CENTER)
            self.pack_start(b, False, False, 0)
            self.buttons.append(b)
        for child in self.get_children():
            child.show_all()

    def _hover(self, row, on):
        """Highlight + hand cursor, so it's clear a click does something (opens the music app)."""
        ctx = row.get_style_context()
        (ctx.add_class if on else ctx.remove_class)("hover")
        if not on:
            ctx.remove_class("pressed")
        win = self.get_window()
        if win:
            win.set_cursor(Gdk.Cursor.new_from_name(win.get_display(), "pointer") if on else None)
        return False

    @staticmethod
    def _cursor(widget, name):
        win = widget.get_window()
        if win:
            win.set_cursor(Gdk.Cursor.new_from_name(win.get_display(), name) if name else None)
        return False

    def _on_release(self, _w, ev, row):
        row.get_style_context().remove_class("pressed")
        if ev.button == 1:
            self.send("open")
        return False

    @staticmethod
    def _label(cls):
        lab = Gtk.Label(xalign=0)
        lab.set_ellipsize(Pango.EllipsizeMode.END)
        lab.set_max_width_chars(1)  # let the fixed column width decide
        lab.get_style_context().add_class(cls)
        return lab

    def _launcher_icon(self):
        """The music app's icon for the cover slot while nothing plays (None if it isn't installed)."""
        try:
            from gi.repository import Gio
            info = Gio.DesktopAppInfo.new(Favourite.desktop_id)
            icon = info.get_icon() if info else None
            if isinstance(icon, Gio.FileIcon):
                path = icon.get_file().get_path()
            elif icon is not None:
                found = Gtk.IconTheme.get_default().lookup_by_gicon(icon, ART_PX * 4, 0)
                path = found.get_filename() if found else None
            else:
                path = None
            return GdkPixbuf.Pixbuf.new_from_file_at_scale(path, ART_PX * 4, ART_PX * 4, True) if path else None
        except (GLib.Error, TypeError):
            return None

    def update(self, state):
        if state.get("app_changed"):
            self._icon_pix = self._launcher_icon()
            return
        ctx = self.get_style_context()
        idle = state["idle"]
        (ctx.add_class if idle else ctx.remove_class)("idle")
        self.bar.set_visible(not idle)
        for b in self.buttons:
            b.set_visible(not idle)
        if idle:
            app = Favourite.display()
            self.title.set_text(app if state["running"] else f"Open {app}")
            self.artist.set_text("Not Playing" if state["running"] else "Music")
            self.set_tooltip_text(f"Show {app}" if state["running"] else f"Open {app}")
            self._art_src, self._pix = None, self._icon_pix
            self.cover.queue_draw()
            self.show()
            return
        self.title.set_text(state["title"])
        self.artist.set_text(state["artist"] or state["player"].split(".")[0].capitalize())
        self.set_tooltip_text(f"{state['title']}\n{state['artist']}".strip())
        self.play_img.set_from_icon_name(
            "media-playback-pause-symbolic" if state["playing"] else "media-playback-start-symbolic",
            Gtk.IconSize.DIALOG)
        self.play_img.set_pixel_size(16)
        (ctx.remove_class if state["playing"] else ctx.add_class)("paused")
        if state["art"] != self._art_src:
            self._art_src = state["art"]
            self._pix = None
            if state["art"]:
                scale = self.get_scale_factor()
                try:
                    self._pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                        state["art"], ART_PX * 2 * scale, ART_PX * 2 * scale, True)
                except GLib.Error:
                    self._pix = None
            self.cover.queue_draw()
        if state["progress"] != self._progress:
            self._progress = state["progress"]
            self.bar.queue_draw()
        self.show()

    @staticmethod
    def _rounded(cr, x, y, w, h, r):
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()

    def _draw_cover(self, area, cr):
        s = ART_PX
        if self._pix is not None and self._pix is self._icon_pix:  # app icon: no rounded crop
            k = s / max(self._pix.get_width(), self._pix.get_height())
            cr.scale(k, k)
            Gdk.cairo_set_source_pixbuf(cr, self._pix, 0, 0)
            cr.get_source().set_filter(cairo.FILTER_BEST)
            cr.paint()
            return False
        self._rounded(cr, 0, 0, s, s, 6)
        if self._pix is None:
            cr.set_source_rgba(1, 1, 1, 0.12)  # no cover (yet): plain tile
            cr.fill()
            return False
        cr.clip()
        pw, ph = self._pix.get_width(), self._pix.get_height()
        k = max(s / pw, s / ph)
        cr.scale(k, k)
        Gdk.cairo_set_source_pixbuf(cr, self._pix, (s / k - pw) / 2, (s / k - ph) / 2)
        cr.get_source().set_filter(cairo.FILTER_BEST)
        cr.paint()
        return False

    def _draw_bar(self, area, cr):
        w = area.get_allocated_width()
        y, h = 2, 2
        self._rounded(cr, 0, y, w, h, 1)
        cr.set_source_rgba(1, 1, 1, 0.20)
        cr.fill()
        if self._progress > 0:
            self._rounded(cr, 0, y, max(h, w * self._progress), h, 1)
            cr.set_source_rgba(1, 1, 1, 0.85)
            cr.fill()
        return False
