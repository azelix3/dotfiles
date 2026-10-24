#!/usr/bin/env python3
"""Photo Booth for the macOS-style sway desktop: a mirrored live view of the webcam, photos with a
3-2-1 countdown and flash, movies with sound, a row of effects and a strip of recent captures.

The camera is read by ffmpeg (no GStreamer bindings on this system), which applies the effect and
hands us a stream of JPEG frames on stdout. Photos are those frames saved as-is; movies are the same
frames piped into a second ffmpeg together with the default microphone. Captures go to
~/Pictures/Photo Booth and are saved un-mirrored (text reads the right way round).

    photobooth.py [photo|video]    open (or focus) Photo Booth in that mode
"""
import glob
import os
import signal
import subprocess
import sys
import threading
import time

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import _die_with_parent  # noqa: E402

APP_ID = "dev.macshell.PhotoBooth"
DEVICE = "/dev/video0"             # video2 is the IR sensor (grey 640x360, used by face unlock)
SIZE = (1280, 720)
LIBRARY = os.path.expanduser("~/Pictures/Photo Booth")
THUMBS = os.path.expanduser("~/.cache/macshell/photobooth")
SOUNDS = "/usr/share/sounds/freedesktop/stereo"
STRIP = 40                         # captures shown in the strip

EFFECTS = [  # name, ffmpeg filter (applied to everything: preview, photos and movies)
    ("Normal", None),
    ("Black & White", "hue=s=0"),
    ("Sepia", "colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131"),
    ("Vivid", "eq=saturation=1.7:contrast=1.12"),
    ("Pop Art", "lutrgb=r='trunc(val/64)*64+32':g='trunc(val/64)*64+32':b='trunc(val/64)*64+32',"
                "eq=saturation=1.8"),
    ("Pencil Sketch", "hue=s=0,edgedetect=low=0.02:high=0.06,dilation,negate"),
    ("Thermal Camera", "format=yuv444p,pseudocolor=p=turbo"),
    ("X-Ray", "hue=s=0,negate,eq=contrast=1.3"),
    ("Fish Eye", "lenscorrection=k1=-0.6:k2=0.2"),
    ("Vignette", "vignette=PI/3.2"),
    ("Blue Tint", "colorchannelmixer=.2:.4:.08:0:.25:.5:.1:0:.35:.7:.14"),
    ("Glow", "format=gbrp,split[a][b];[b]gblur=sigma=20[g];[a][g]blend=all_mode=screen:all_opacity=0.85"),
]

CSS = """
.pb-view { background-color: #000000; }
.pb-bar { padding: 10px 16px; background-color: #1c1c1e; border-top: 1px solid rgba(255, 255, 255, 0.07); }
.pb-seg { border-radius: 8px; }
.pb-seg button { padding: 2px 14px; min-height: 24px; }
.pb-side { border-radius: 8px; padding: 3px 14px; min-height: 24px; }
.pb-side:checked { background-color: #0a84ff; color: #ffffff; }
.pb-shutter { min-width: 58px; min-height: 58px; padding: 0; border-radius: 99px; background: none;
    border: none; box-shadow: none; }
.pb-strip { background-color: #161618; border-top: 1px solid rgba(255, 255, 255, 0.05); }
.pb-effects { padding: 10px; }
.pb-effect { padding: 4px; border-radius: 10px; background: none; border: 2px solid transparent; box-shadow: none; }
.pb-effect:hover { background-color: rgba(255, 255, 255, 0.06); }
.pb-effect.current { border-color: #0a84ff; }
.pb-effect label { font-size: 11px; }
"""


def play(name):
    path = os.path.join(SOUNDS, name)
    for player in ("pw-play", "paplay"):
        try:
            subprocess.Popen([player, path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            continue


def pixbuf_from_jpeg(data):
    loader = GdkPixbuf.PixbufLoader.new_with_type("jpeg")
    try:
        loader.write(data)
        loader.close()
    except GLib.Error:
        return None
    return loader.get_pixbuf()


def rounded(cr, x, y, w, h, r):
    import math
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def stamp():
    return time.strftime("%Y-%m-%d at %H.%M.%S")


# --------------------------------------------------------------------------- camera

class Camera:
    """ffmpeg reading the webcam and writing a stream of JPEGs; on_frame(bytes) runs in the reader
    thread. A recorder (Recorder) attached to it gets every frame too."""

    def __init__(self, on_frame, on_error):
        self.on_frame = on_frame
        self.on_error = on_error
        self.proc = None
        self.effect = None
        self.recorder = None
        self.gen = 0

    def start(self, effect=None):
        self.stop()
        self.effect = effect
        self.gen += 1
        argv = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
                "-f", "v4l2", "-input_format", "mjpeg", "-video_size", "%dx%d" % SIZE, "-framerate", "30",
                "-i", DEVICE]
        argv += ["-vf", (effect + "," if effect else "") + "format=yuvj420p"]
        argv += ["-q:v", "3", "-f", "image2pipe", "-c:v", "mjpeg", "-"]
        try:
            self.proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                         preexec_fn=_die_with_parent)
        except OSError as e:
            self.on_error(str(e))
            return
        threading.Thread(target=self._read, args=(self.proc, self.gen), daemon=True).start()

    def stop(self):
        if self.proc:
            p, self.proc = self.proc, None
            self.gen += 1
            p.terminate()
            try:
                p.wait(2)
            except subprocess.TimeoutExpired:
                p.kill()

    def _read(self, proc, gen):
        buf = b""
        while True:
            chunk = proc.stdout.read1(1 << 16)
            if not chunk:
                break
            buf += chunk
            while True:
                start = buf.find(b"\xff\xd8")
                end = buf.find(b"\xff\xd9", start + 2) if start >= 0 else -1
                if end < 0:
                    if start > 0:
                        buf = buf[start:]
                    break
                frame, buf = buf[start:end + 2], buf[end + 2:]
                rec = self.recorder
                if rec:
                    rec.write(frame)
                if gen == self.gen:
                    self.on_frame(frame)
        if gen == self.gen:  # died on its own, not stopped by us
            err = proc.stderr.read().decode(errors="replace").strip().splitlines()
            self.on_error(err[-1] if err else "The camera stopped.")


class Recorder:
    """A second ffmpeg muxing the camera's JPEG frames (wall-clock timestamps) with the microphone."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        argv = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-use_wallclock_as_timestamps", "1", "-thread_queue_size", "64", "-f", "mjpeg", "-i", "-",
                "-use_wallclock_as_timestamps", "1", "-thread_queue_size", "1024", "-f", "pulse",
                "-i", "default",
                "-map", "0:v", "-map", "1:a", "-fps_mode", "vfr",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", path]
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, preexec_fn=_die_with_parent)
        self.started = time.monotonic()

    def write(self, frame):
        with self.lock:
            if self.proc.stdin:
                try:
                    self.proc.stdin.write(frame)
                except (BrokenPipeError, ValueError, OSError):
                    pass

    def finish(self, done):
        """Close the video input, let ffmpeg write the file, then call done(path) on the main loop."""
        def run():
            with self.lock:
                stdin, self.proc.stdin = self.proc.stdin, None
            try:
                stdin.close()
            except OSError:
                pass
            # the microphone input never ends by itself: SIGINT makes ffmpeg finish the file cleanly
            time.sleep(0.3)
            self.proc.send_signal(signal.SIGINT)
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            GLib.idle_add(done, self.path)
        threading.Thread(target=run, daemon=True).start()


# --------------------------------------------------------------------------- widgets

class Viewfinder(Gtk.DrawingArea):
    """The live picture (mirrored), the countdown, the flash and the recording timer."""

    def __init__(self):
        super().__init__()
        self.get_style_context().add_class("pb-view")
        self.pixbuf = None
        self.mirror = True
        self.message = "Starting camera…"
        self.count = None          # countdown digit
        self.flash = 0.0
        self.rec_since = None
        self.effect_name = None
        self.connect("draw", self._draw)

    def set_frame(self, pixbuf):
        self.pixbuf = pixbuf.flip(True) if self.mirror else pixbuf
        self.message = None
        self.queue_draw()

    def _draw(self, _w, cr):
        W, H = self.get_allocated_width(), self.get_allocated_height()
        cr.set_source_rgb(0, 0, 0)
        cr.paint()
        pb = self.pixbuf
        if pb and not self.message:
            pw, ph = pb.get_width(), pb.get_height()
            s = min(W / pw, H / ph)
            dw, dh = pw * s, ph * s
            x, y = (W - dw) / 2, (H - dh) / 2
            cr.save()
            rounded(cr, x, y, dw, dh, 10 if (x or y) else 0)
            cr.clip()
            cr.translate(x, y)
            cr.scale(s, s)
            Gdk.cairo_set_source_pixbuf(cr, pb, 0, 0)
            cr.get_source().set_filter(1)  # CAIRO_FILTER_GOOD
            cr.paint()
            cr.restore()
        if self.message:
            self._text(cr, W / 2, H / 2, self.message, 15, 0.75)
        if self.count:
            cr.set_source_rgba(0, 0, 0, 0.35)
            cr.arc(W / 2, H / 2, 70, 0, 6.2832)
            cr.fill()
            self._text(cr, W / 2, H / 2, str(self.count), 84, 1.0, bold=True)
        if self.effect_name and not self.message:
            self._pill(cr, W / 2, 24, self.effect_name, (0, 0, 0, 0.45))
        if self.rec_since is not None:
            t = int(time.monotonic() - self.rec_since)
            self._pill(cr, W / 2, H - 28, "●  %d:%02d" % divmod(t, 60), (0.9, 0.15, 0.15, 0.85))
        if self.flash > 0:
            cr.set_source_rgba(1, 1, 1, self.flash)
            cr.paint()

    def _layout(self, cr, text, size, bold=False):
        from gi.repository import Pango, PangoCairo
        lay = PangoCairo.create_layout(cr)
        fd = Pango.FontDescription.from_string("Sans %s%d" % ("Bold " if bold else "", size))
        lay.set_font_description(fd)
        lay.set_text(text, -1)
        return lay, PangoCairo

    def _text(self, cr, cx, cy, text, size, alpha, bold=False):
        lay, PangoCairo = self._layout(cr, text, size, bold)
        w, h = lay.get_pixel_size()
        cr.set_source_rgba(1, 1, 1, alpha)
        cr.move_to(cx - w / 2, cy - h / 2)
        PangoCairo.show_layout(cr, lay)

    def _pill(self, cr, cx, cy, text, rgba):
        lay, PangoCairo = self._layout(cr, text, 10, bold=True)
        w, h = lay.get_pixel_size()
        cr.set_source_rgba(*rgba)
        rounded(cr, cx - w / 2 - 12, cy - h / 2 - 4, w + 24, h + 8, (h + 8) / 2)
        cr.fill()
        cr.set_source_rgb(1, 1, 1)
        cr.move_to(cx - w / 2, cy - h / 2)
        PangoCairo.show_layout(cr, lay)


class Shutter(Gtk.Button):
    """The round red button: a dot for photos, a dot that turns into a square while recording."""

    def __init__(self):
        super().__init__()
        self.get_style_context().add_class("pb-shutter")
        self.video = False
        self.recording = False
        self.busy = False
        area = Gtk.DrawingArea()
        area.set_size_request(58, 58)
        area.connect("draw", self._draw)
        self.add(area)
        self.area = area

    def update(self, video=None, recording=None, busy=None):
        if video is not None:
            self.video = video
        if recording is not None:
            self.recording = recording
        if busy is not None:
            self.busy = busy
        self.area.queue_draw()

    def _draw(self, w, cr):
        W, H = w.get_allocated_width(), w.get_allocated_height()
        cx, cy = W / 2, H / 2
        cr.set_source_rgba(1, 1, 1, 0.9)
        cr.set_line_width(3)
        cr.arc(cx, cy, 26, 0, 6.2832)
        cr.stroke()
        a = 0.45 if self.busy else 1.0
        cr.set_source_rgba(0.96, 0.23, 0.2, a)
        if self.recording:
            rounded(cr, cx - 11, cy - 11, 22, 22, 4)
        elif self.video:
            cr.arc(cx, cy, 13, 0, 6.2832)
        else:
            cr.arc(cx, cy, 21, 0, 6.2832)
        cr.fill()
        if self.video and not self.recording:
            cr.set_source_rgba(0.96, 0.23, 0.2, 0.35 * a)
            cr.arc(cx, cy, 21, 0, 6.2832)
            cr.fill()


class Thumb(Gtk.EventBox):
    def __init__(self, win, path):
        super().__init__()
        self.win = win
        self.path = path
        self.video = path.endswith(".mp4")
        self.pixbuf = None
        self.set_tooltip_text(os.path.basename(path))
        area = Gtk.DrawingArea()
        area.set_size_request(96, 54)
        area.connect("draw", self._draw)
        self.area = area
        self.add(area)
        self.connect("button-press-event", self._click)
        self.load()

    def load(self):
        src = self.path
        if self.video:
            src = os.path.join(THUMBS, os.path.basename(self.path) + ".jpg")
            if not os.path.exists(src):
                subprocess.Popen(["ffmpeg", "-loglevel", "quiet", "-y", "-ss", "0.5", "-i", self.path,
                                  "-frames:v", "1", "-vf", "scale=192:-2", src],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                GLib.timeout_add(1200, lambda: (self.load(), False)[1])
                return
        try:
            self.pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(src, 192, 108, True)
        except GLib.Error:
            self.pixbuf = None
        self.area.queue_draw()

    def _draw(self, w, cr):
        W, H = w.get_allocated_width(), w.get_allocated_height()
        rounded(cr, 0, 0, W, H, 6)
        cr.clip()
        cr.set_source_rgb(0.2, 0.2, 0.22)
        cr.paint()
        if self.pixbuf:
            pw, ph = self.pixbuf.get_width(), self.pixbuf.get_height()
            s = max(W / pw, H / ph)
            cr.save()
            cr.translate((W - pw * s) / 2, (H - ph * s) / 2)
            cr.scale(s, s)
            Gdk.cairo_set_source_pixbuf(cr, self.pixbuf, 0, 0)
            cr.paint()
            cr.restore()
        if self.video:
            cr.set_source_rgba(0, 0, 0, 0.5)
            cr.arc(W / 2, H / 2, 13, 0, 6.2832)
            cr.fill()
            cr.set_source_rgb(1, 1, 1)
            cr.move_to(W / 2 - 4, H / 2 - 7)
            cr.line_to(W / 2 + 7, H / 2)
            cr.line_to(W / 2 - 4, H / 2 + 7)
            cr.close_path()
            cr.fill()

    def _click(self, _w, ev):
        if ev.button == 1 and ev.type == Gdk.EventType.BUTTON_PRESS:
            self.win.open(self.path)
        elif ev.button == 3:
            menu = Gtk.Menu()
            for label, cb in (("Open", lambda *_: self.win.open(self.path)),
                              ("Show in Folder", lambda *_: self.win.reveal(self.path)),
                              (None, None),
                              ("Move to Trash", lambda *_: self.win.trash(self.path))):
                item = Gtk.SeparatorMenuItem() if label is None else Gtk.MenuItem(label=label)
                if cb:
                    item.connect("activate", cb)
                menu.append(item)
            menu.show_all()
            menu.attach_to_widget(self, None)
            menu.popup_at_pointer(ev)
        return True


# --------------------------------------------------------------------------- window / app

class PhotoBoothWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Photo Booth")
        self.set_default_size(900, 680)
        os.makedirs(LIBRARY, exist_ok=True)
        os.makedirs(THUMBS, exist_ok=True)
        self.latest = None         # newest JPEG frame (bytes)
        self.pending = False       # a frame is queued for the main loop
        self.effect = 0
        self.plain = None          # a recent frame without effect, for the effect previews
        self.countdown_id = None
        self.recorder = None
        self.camera = Camera(self._frame_thread, lambda msg: GLib.idle_add(self._camera_error, msg))

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(root)
        self.view = Viewfinder()
        root.pack_start(self.view, True, True, 0)

        bar = Gtk.Box(spacing=8)
        bar.get_style_context().add_class("pb-bar")
        root.pack_start(bar, False, False, 0)

        seg = Gtk.Box()
        seg.get_style_context().add_class("linked")
        seg.get_style_context().add_class("pb-seg")
        self.photo_btn = Gtk.RadioButton(label="Photo")
        self.video_btn = Gtk.RadioButton(label="Video", group=self.photo_btn)
        for b in (self.photo_btn, self.video_btn):
            b.set_mode(False)
            seg.pack_start(b, False, False, 0)
        self.video_btn.connect("toggled", lambda *_: self._mode_changed())
        bar.pack_start(seg, False, False, 0)

        self.shutter = Shutter()
        self.shutter.set_tooltip_text("Take a photo (Space) — Shift skips the countdown")
        self.shutter.connect("button-press-event", self._shutter_press)
        bar.set_center_widget(self.shutter)

        self.effects_btn = Gtk.MenuButton(label="Effects")
        self.effects_btn.get_style_context().add_class("pb-side")
        self.effects_pop = Gtk.Popover()
        self.effects_btn.set_popover(self.effects_pop)
        self.effects_pop.connect("show", lambda *_: self._effects_shown())
        self._build_effects()
        bar.pack_end(self.effects_btn, False, False, 0)
        self.mirror_btn = Gtk.ToggleButton(label="Mirror")
        self.mirror_btn.get_style_context().add_class("pb-side")
        self.mirror_btn.set_active(True)
        self.mirror_btn.set_tooltip_text("Mirror the live view (captures are always saved the right way round)")
        self.mirror_btn.connect("toggled", lambda b: setattr(self.view, "mirror", b.get_active()))
        bar.pack_end(self.mirror_btn, False, False, 0)

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        sc.get_style_context().add_class("pb-strip")
        self.strip = Gtk.Box(spacing=8)
        self.strip.set_margin_start(12)
        self.strip.set_margin_end(12)
        self.strip.set_margin_top(10)
        self.strip.set_margin_bottom(10)
        sc.add(self.strip)
        sc.set_size_request(-1, 78)
        root.pack_start(sc, False, False, 0)
        self._fill_strip()

        self.connect("key-press-event", self._on_key)
        self.connect("map", lambda *_: self._resume())
        self.connect("unmap", lambda *_: self._pause())
        self.connect("delete-event", lambda *_: self._quit())

    # ---- camera

    def _frame_thread(self, data):
        self.latest = data
        if not self.pending:
            self.pending = True
            GLib.idle_add(self._show_frame)

    def _show_frame(self):
        self.pending = False
        pb = pixbuf_from_jpeg(self.latest) if self.latest else None
        if pb:
            self.view.set_frame(pb)
        if self.recorder:
            self.view.rec_since = self.recorder.started
        return False

    def _camera_error(self, msg):
        if "busy" in msg.lower():
            msg = "The camera is being used by another app."
        elif "No such file" in msg:
            msg = "No camera found."
        self.view.message = msg
        self.view.queue_draw()
        self.latest = None
        if self.recorder:
            self._stop_recording()

    def _resume(self):
        if not self.camera.proc:
            self.view.message = "Starting camera…"
            self.camera.start(EFFECTS[self.effect][1])

    def _pause(self):
        if self.recorder:  # minimized while recording: keep going
            return
        self._cancel_countdown()
        self.camera.stop()
        self.latest = None

    def _quit(self):
        self._cancel_countdown()
        if self.recorder:
            rec, self.recorder = self.recorder, None
            self.camera.recorder = None
            rec.finish(lambda _p: None)
            time.sleep(0.4)
        self.camera.stop()
        return False

    # ---- effects

    def _build_effects(self):
        grid = Gtk.Grid(row_spacing=6, column_spacing=6)
        grid.get_style_context().add_class("pb-effects")
        self.effect_tiles = []
        for i, (name, _f) in enumerate(EFFECTS):
            b = Gtk.Button()
            b.get_style_context().add_class("pb-effect")
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            img = Gtk.Image()
            img.set_size_request(144, 81)
            box.pack_start(img, False, False, 0)
            box.pack_start(Gtk.Label(label=name), False, False, 0)
            b.add(box)
            b.connect("clicked", lambda _b, i=i: self.set_effect(i))
            grid.attach(b, i % 4, i // 4, 1, 1)
            self.effect_tiles.append((b, img))
        grid.show_all()
        self.effects_pop.add(grid)

    def _effects_shown(self):
        for i, (b, _img) in enumerate(self.effect_tiles):
            ctx = b.get_style_context()
            (ctx.add_class if i == self.effect else ctx.remove_class)("current")
        # previews = a frame without effect (frames already carry the current one) through every effect
        if self.effect == 0 and self.latest:
            self.plain = self.latest
        frame = self.plain
        if not frame:
            return

        def work():
            for i, (_name, flt) in enumerate(EFFECTS):
                vf = (flt + "," if flt else "") + "scale=288:-2,format=yuvj420p"
                try:
                    out = subprocess.run(["ffmpeg", "-loglevel", "quiet", "-f", "mjpeg", "-i", "-",
                                          "-vf", vf, "-frames:v", "1", "-f", "image2pipe", "-c:v", "mjpeg", "-"],
                                         input=frame, capture_output=True, timeout=5).stdout
                except (OSError, subprocess.TimeoutExpired):
                    continue
                GLib.idle_add(self._set_preview, i, out)
        threading.Thread(target=work, daemon=True).start()

    def _set_preview(self, i, data):
        pb = pixbuf_from_jpeg(data) if data else None
        if pb:
            pb = pb.scale_simple(144, 144 * pb.get_height() // pb.get_width(), GdkPixbuf.InterpType.BILINEAR)
            if self.view.mirror:
                pb = pb.flip(True)
            self.effect_tiles[i][1].set_from_pixbuf(pb)
        return False

    def set_effect(self, i):
        self.effects_pop.popdown()
        if i == self.effect or self.recorder:
            return
        if self.effect == 0 and self.latest:
            self.plain = self.latest
        self.effect = i
        self.view.effect_name = EFFECTS[i][0] if i else None
        self.effects_btn.set_label("Effects" if not i else EFFECTS[i][0])
        self.camera.start(EFFECTS[i][1])

    # ---- capture

    def _mode_changed(self):
        self._cancel_countdown()
        video = self.video_btn.get_active()
        self.shutter.update(video=video)
        self.shutter.set_tooltip_text("Record a movie (Space)" if video else
                                      "Take a photo (Space) — Shift skips the countdown")

    def _shutter_press(self, _w, ev):
        if ev.button == 1:
            self.trigger(bool(ev.state & Gdk.ModifierType.SHIFT_MASK))
        return True

    def trigger(self, now=False):
        if self.video_btn.get_active():
            if self.recorder:
                self._stop_recording()
            elif self.countdown_id is None and self.latest:
                self._countdown(0 if now else 3, self._start_recording)
        elif self.countdown_id is None and self.latest:
            self._countdown(0 if now else 3, self._take_photo)

    def _countdown(self, n, then):
        if n == 0:
            then()
            return
        self.shutter.update(busy=True)
        self.view.count = n
        self.view.queue_draw()
        play("audio-volume-change.oga")

        def tick():
            self.view.count -= 1
            self.view.queue_draw()
            if self.view.count <= 0:
                self.view.count = None
                self.countdown_id = None
                self.shutter.update(busy=False)
                then()
                return False
            play("audio-volume-change.oga")
            return True
        self.countdown_id = GLib.timeout_add(1000, tick)

    def _cancel_countdown(self):
        if self.countdown_id:
            GLib.source_remove(self.countdown_id)
            self.countdown_id = None
            self.view.count = None
            self.shutter.update(busy=False)
            self.view.queue_draw()

    def _flash(self):
        self.view.flash = 1.0
        start = time.monotonic()

        def step():
            t = (time.monotonic() - start) / 0.45
            self.view.flash = max(0.0, 1.0 - t) ** 2
            self.view.queue_draw()
            return t < 1
        GLib.timeout_add(16, step)

    def _take_photo(self):
        frame = self.latest
        if not frame:
            return
        path = os.path.join(LIBRARY, "Photo %s.jpg" % stamp())
        with open(path, "wb") as f:
            f.write(frame)
        play("camera-shutter.oga")
        self._flash()
        self._add_thumb(path)

    def _start_recording(self):
        path = os.path.join(LIBRARY, "Movie %s.mp4" % stamp())
        if self.latest:
            pb = pixbuf_from_jpeg(self.latest)
            if pb:
                pb.scale_simple(192, 192 * pb.get_height() // pb.get_width(), GdkPixbuf.InterpType.BILINEAR) \
                  .savev(os.path.join(THUMBS, os.path.basename(path) + ".jpg"), "jpeg", [], [])
        try:
            self.recorder = Recorder(path)
        except OSError as e:
            self.view.message = str(e)
            return
        self.camera.recorder = self.recorder
        self.view.rec_since = self.recorder.started
        self.shutter.update(recording=True)
        self.photo_btn.set_sensitive(False)
        self.effects_btn.set_sensitive(False)
        self.shutter.set_tooltip_text("Stop recording (Space)")
        GLib.timeout_add(500, self._rec_tick)

    def _rec_tick(self):
        if not self.recorder:
            return False
        self.view.queue_draw()
        return True

    def _stop_recording(self):
        rec, self.recorder = self.recorder, None
        self.camera.recorder = None
        self.view.rec_since = None
        self.shutter.update(recording=False, busy=True)
        self.photo_btn.set_sensitive(True)
        self.effects_btn.set_sensitive(True)
        self.shutter.set_tooltip_text("Record a movie (Space)")
        self.view.queue_draw()

        def done(path):
            self.shutter.update(busy=False)
            if os.path.exists(path) and os.path.getsize(path) > 0:
                self._add_thumb(path)
            return False
        rec.finish(done)

    # ---- library strip

    def _files(self):
        files = glob.glob(os.path.join(LIBRARY, "*.jpg")) + glob.glob(os.path.join(LIBRARY, "*.mp4"))
        return sorted(files, key=lambda p: os.path.getmtime(p), reverse=True)[:STRIP]

    def _fill_strip(self):
        for c in self.strip.get_children():
            c.destroy()
        files = self._files()
        for p in files:
            self.strip.pack_start(Thumb(self, p), False, False, 0)
        if not files:
            lbl = Gtk.Label(label="Photos and movies you take appear here")
            lbl.set_opacity(0.45)
            self.strip.pack_start(lbl, True, True, 0)
        self.strip.show_all()

    def _add_thumb(self, path):
        if not any(isinstance(c, Thumb) for c in self.strip.get_children()):
            self._fill_strip()
            return
        t = Thumb(self, path)
        self.strip.pack_start(t, False, False, 0)
        self.strip.reorder_child(t, 0)
        t.show_all()

    def open(self, path):
        Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(path).get_uri(), None)

    def reveal(self, path):
        try:
            Gio.DBusProxy.new_for_bus_sync(
                Gio.BusType.SESSION, Gio.DBusProxyFlags.NONE, None, "org.freedesktop.FileManager1",
                "/org/freedesktop/FileManager1", "org.freedesktop.FileManager1", None
            ).call_sync("ShowItems", GLib.Variant("(ass)", ([Gio.File.new_for_path(path).get_uri()], "")),
                        Gio.DBusCallFlags.NONE, 3000, None)
        except GLib.Error:
            Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(LIBRARY).get_uri(), None)

    def trash(self, path):
        try:
            Gio.File.new_for_path(path).trash(None)
        except GLib.Error:
            return
        thumb = os.path.join(THUMBS, os.path.basename(path) + ".jpg")
        if os.path.exists(thumb):
            os.unlink(thumb)
        self._fill_strip()

    # ---- keys

    def _on_key(self, _w, ev):
        ctrl = ev.state & Gdk.ModifierType.CONTROL_MASK
        if ctrl and ev.keyval in (Gdk.KEY_w, Gdk.KEY_q):
            self.close()
            return True
        if ev.keyval in (Gdk.KEY_space, Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self.trigger(bool(ev.state & Gdk.ModifierType.SHIFT_MASK))
            return True
        if ev.keyval == Gdk.KEY_Escape and self.countdown_id:
            self._cancel_countdown()
            return True
        return False


class PhotoBoothApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.win = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
        css = Gtk.CssProvider()
        import prefs
        css.load_from_data(prefs.accent_css(CSS).encode())
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_command_line(self, cmdline):
        args = cmdline.get_arguments()[1:]
        if not self.win:
            self.win = PhotoBoothWindow(self)
            self.win.show_all()
        if args and args[0] in ("photo", "video"):
            (self.win.video_btn if args[0] == "video" else self.win.photo_btn).set_active(True)
        self.win.present()
        return 0


if __name__ == "__main__":
    GLib.set_prgname(APP_ID)  # becomes the Wayland app_id (window rules, menu-bar name)
    GLib.set_application_name("Photo Booth")
    sys.exit(PhotoBoothApp().run(sys.argv))
