"""Taskbar audio visualizer, FL Studio style: two small dark "screens" with a thin outline, in white:
  * left: an oscilloscope like FL's: a single line tracing the actual sound wave (the last ~25 ms of
    what the speakers play, read from the output's monitor with parec), so bass swings it wildly;
  * right: a spectrum of a few wide bars from cava, with peak caps that fall back slowly."""
import array
import collections
import math
import os
import shutil
import subprocess
import threading
import time

from gi.repository import GLib, Gtk

from common import HERE, output, run

BARS = 12                 # spectrum bars (few and wide)
RATE, CHUNK = 11025, 110  # oscilloscope input: 11 kHz mono, read every 10 ms
SCOPE = 280               # samples on screen (~25 ms)
WAVE_W, SPEC_W = 78, 70   # screen widths (px)
BAR_GAP = 2
CAVA_CONFIG = f"""[general]
bars = {BARS}
framerate = 60
sleep_timer = 2
autosens = 1
sensitivity = 100
lower_cutoff_freq = 50
higher_cutoff_freq = 10000

[input]
method = pulse
source = auto

[output]
method = raw
raw_target = /dev/stdout
data_format = ascii
ascii_max_range = 1000
bar_delimiter = 59
frame_delimiter = 10
channels = mono

[smoothing]
noise_reduction = 30
"""


def _die_with_parent():
    """Make helpers receive SIGTERM if macshell exits, so restarts don't leave them running."""
    import ctypes
    import signal
    ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG


class Visualizer(Gtk.EventBox):
    """Waveform + spectrum; click = play/pause, right-click = sound settings."""

    def __init__(self):
        super().__init__()
        self.set_visible_window(False)
        self.area = Gtk.DrawingArea()
        self.area.set_size_request(4 + WAVE_W + 6 + SPEC_W + 6, 30)
        self.area.connect("draw", self._draw)
        self.add(self.area)
        self.get_style_context().add_class("tb-visualizer")
        self.spectrum = [0.0] * BARS
        self.peaks = [0.0] * BARS         # little cap blocks that fall slowly, like FL's meters
        self.samples = collections.deque([0.0] * 4 * SCOPE, maxlen=4 * SCOPE)
        self._wave_gain = 0.25            # follows the loudness so quiet music still fills the scope
        self.connect("button-release-event", self._on_click)
        self.connect("query-tooltip", self._tooltip)
        self.set_has_tooltip(True)
        self.config_path = os.path.join(HERE, "cava.conf")
        with open(self.config_path, "w") as f:
            f.write(CAVA_CONFIG)
        threading.Thread(target=self._spectrum_reader, daemon=True).start()
        threading.Thread(target=self._wave_reader, daemon=True).start()
        GLib.timeout_add(16, self._frame)

    # ------------------------------------------------------------------ sources

    def _spectrum_reader(self):
        """Run cava forever (restarting if the sound server restarts)."""
        while True:
            if not shutil.which("cava"):
                time.sleep(30)
                continue
            try:
                proc = subprocess.Popen(["cava", "-p", self.config_path], stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True, preexec_fn=_die_with_parent)
                for line in proc.stdout:
                    parts = line.strip().rstrip(";").split(";")
                    if len(parts) == BARS:
                        try:
                            self.spectrum = [min(int(p), 1000) / 1000 for p in parts]
                        except ValueError:
                            pass
                proc.wait()
            except OSError:
                pass
            self.spectrum = [0.0] * BARS
            time.sleep(3)

    def _wave_reader(self):
        """The default output's monitor, 11 kHz mono, into a rolling buffer of samples (-1..1)."""
        while True:
            sink = output("pactl get-default-sink", timeout=2)
            if not sink:
                time.sleep(3)
                continue
            try:
                proc = subprocess.Popen(["parec", "-d", sink + ".monitor", "--raw", "--format=s16le",
                                         f"--rate={RATE}", "--channels=1", "--latency-msec=20"],
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        preexec_fn=_die_with_parent)
                while True:
                    data = proc.stdout.read(CHUNK * 2)
                    if not data:
                        break
                    samples = array.array("h", data[: len(data) // 2 * 2])
                    peak = max((abs(v) for v in samples), default=0) / 32768
                    # automatic gain: jump up for loud passages, relax over a few seconds
                    self._wave_gain = max(peak, self._wave_gain * 0.9985, 0.03)
                    self.samples.extend(v / 32768 for v in samples)
                proc.wait()
            except OSError:
                pass
            time.sleep(2)

    def _frame(self):
        # spectrum caps fall back slowly towards their bars
        for i, v in enumerate(self.spectrum):
            self.peaks[i] = v if v >= self.peaks[i] else max(v, self.peaks[i] - 0.015)
        self.area.queue_draw()
        return True

    # ------------------------------------------------------------------ drawing

    @staticmethod
    def _screen(cr, x, y, w, h):
        """FL-style display: a dark recessed panel with a thin light outline."""
        r = 4
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()
        cr.set_source_rgba(0, 0, 0, 0.32)
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, 0.20)
        cr.set_line_width(1)
        cr.stroke()

    def _draw(self, area, cr):
        h = area.get_allocated_height()
        y, sh = 3.5, h - 7
        inner = 3                      # padding inside each screen

        # oscilloscope screen: one line, the sound wave itself
        x = 4.5
        self._screen(cr, x, y, WAVE_W, sh)
        mid = y + sh / 2
        amp = sh / 2 - inner
        buf = list(self.samples)
        # trigger: start at a rising zero crossing so waves hold still enough to read
        start = len(buf) - SCOPE - SCOPE // 2
        for i in range(start, len(buf) - SCOPE):
            if buf[i - 1] < 0 <= buf[i]:
                start = i
                break
        window = buf[start:start + SCOPE]
        gain = 0.95 / self._wave_gain
        left, span = x + inner, WAVE_W - 2 * inner
        cr.save()
        cr.rectangle(x + 1, y + 1, WAVE_W - 2, sh - 2)
        cr.clip()
        cr.move_to(left, mid)
        cr.line_to(x + WAVE_W - inner, mid)
        cr.set_source_rgba(1, 1, 1, 0.14)   # zero line
        cr.set_line_width(1)
        cr.stroke()
        for i, v in enumerate(window):
            px, py = left + i * span / (SCOPE - 1), mid - max(-1.0, min(1.0, v * gain)) * amp
            (cr.line_to if i else cr.move_to)(px, py)
        cr.set_source_rgba(1, 1, 1, 0.95)
        cr.set_line_width(1.4)
        cr.set_line_join(1)  # round
        cr.stroke()
        cr.restore()

        # spectrum screen: wide solid bars from the bottom, with falling peak caps
        x = 4.5 + WAVE_W + 6
        self._screen(cr, x, y, SPEC_W, sh)
        bw = (SPEC_W - 2 * inner - BAR_GAP * (BARS - 1)) / BARS
        floor = y + sh - inner
        height = sh - 2 * inner
        for i, v in enumerate(self.spectrum):
            bh = max(1.0, v * height)
            cr.rectangle(x + inner + i * (bw + BAR_GAP), floor - bh, bw, bh)
        cr.set_source_rgba(1, 1, 1, 0.92)
        cr.fill()
        for i, p in enumerate(self.peaks):
            if p * height > 3:
                cr.rectangle(x + inner + i * (bw + BAR_GAP), floor - p * height - 1, bw, 1.5)
        cr.set_source_rgba(1, 1, 1, 0.5)
        cr.fill()
        return False

    def _on_click(self, _w, ev):
        if ev.button == 1:
            run("playerctl play-pause")
        elif ev.button == 3:
            run("pavucontrol")
        return True

    def _tooltip(self, _w, _x, _y, _kb, tooltip):
        meta = output("playerctl metadata --format '{{artist}} — {{title}}' 2>/dev/null", timeout=1)
        tooltip.set_text(meta.strip(" —") or "Nothing playing\nClick: play/pause · Right-click: sound settings")
        return True
