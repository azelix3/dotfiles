"""Dictation for Ask Claude: record from the microphone until you stop talking, then transcribe
on this computer with Whisper (stt_worker.py, in its own venv). Nothing leaves the machine."""
import array
import json
import math
import os
import subprocess
import threading
import time
import wave

from gi.repository import GLib, Gtk

from common import HERE, output

VENV_PY = os.path.expanduser("~/.local/share/macshell/stt/bin/python")
CLIP = os.path.expanduser("~/.cache/macshell/dictation.wav")
RATE = 16000
CHUNK = 800            # samples per read: 50 ms
END_SILENCE = 1.8      # s of quiet after speech that ends the recording
NO_SPEECH = 7.0        # s without any speech: give up
MAX_LEN = 30.0
IDLE_EXIT = 600        # s after the last use before the worker (and its model) leaves memory


def available():
    return os.path.exists(VENV_PY)


def mic_ready():
    """A real input device that is not muted (and not turned all the way down)."""
    src = output("pactl get-default-source")
    if not src or src.endswith(".monitor") or "yes" in output("pactl get-source-mute @DEFAULT_SOURCE@"):
        return False
    vol = output("pactl get-source-volume @DEFAULT_SOURCE@")
    return " 0%" not in vol


class Transcriber:
    """One long-lived worker so the model loads once, not on every question."""

    def __init__(self):
        self.proc = None
        self.lock = threading.Lock()
        self._idle = 0

    def _ensure(self):
        if self.proc is None or self.proc.poll() is not None:
            self.proc = subprocess.Popen([VENV_PY, "-I", os.path.join(HERE, "stt_worker.py")],
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, text=True, start_new_session=True)
            self.proc.stdout.readline()  # {"ready": true} once the model is loaded

    def warm(self):
        """Start loading the model now (while the user is still talking)."""
        threading.Thread(target=lambda: self._locked(self._ensure), daemon=True).start()

    def _locked(self, fn):
        with self.lock:
            return fn()

    def transcribe(self, path, then):
        def work():
            def ask():
                self._ensure()
                self.proc.stdin.write(path + "\n")
                self.proc.stdin.flush()
                return json.loads(self.proc.stdout.readline() or "{}")
            try:
                res = self._locked(ask)
            except (OSError, ValueError, BrokenPipeError):
                res = {}
            GLib.idle_add(then, res.get("text", ""))
        threading.Thread(target=work, daemon=True).start()
        if self._idle:
            GLib.source_remove(self._idle)
        self._idle = GLib.timeout_add_seconds(IDLE_EXIT, self._exit)

    def _exit(self):
        self._idle = 0
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
        self.proc = None
        return False


class Recorder:
    """Records until the user stops talking (or finish()/cancel()). Reports the level as it goes."""

    def __init__(self, on_level, on_done):
        self.on_level, self.on_done = on_level, on_done
        self._finish = self._cancel = False
        self.heard = False  # did we detect speech (not just a pressed Done)?

    def start(self):
        try:
            self.proc = subprocess.Popen(["parec", "--raw", "--format=s16le", f"--rate={RATE}", "--channels=1",
                                          "--latency-msec=50"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            GLib.idle_add(self.on_done, None)
            return
        threading.Thread(target=self._loop, daemon=True).start()

    def finish(self):
        self._finish = True

    def cancel(self):
        self._cancel = True

    def _loop(self):
        frames, floor, quiet, speech = [], [], 0.0, False
        t0 = time.monotonic()
        skip = 3  # the first 150 ms often carry a start-up click: not speech, not room noise
        while not (self._finish or self._cancel):
            chunk = self.proc.stdout.read(CHUNK * 2)
            if not chunk:
                break
            if skip:
                skip -= 1
                continue
            frames.append(chunk)
            samples = array.array("h", chunk[: len(chunk) // 2 * 2])
            n = max(len(samples), 1)
            mean = sum(samples) / n  # digital mics carry a constant offset: measure around it
            rms = math.sqrt(sum((s - mean) ** 2 for s in samples) / n)
            if len(floor) < 6:
                floor.append(rms)  # the first 300 ms tell us how loud the room is
            base = max(sorted(floor)[len(floor) // 2], 30.0)  # median: one odd chunk can't skew it
            if rms > max(base * 3, 250):
                speech, quiet = True, 0.0
            else:
                quiet += CHUNK / RATE
            # meter in dB above the room's noise: 0 at the floor, full at +30 dB
            GLib.idle_add(self.on_level, max(0.0, min(1.0, 20 * math.log10(max(rms, 1) / base) / 30)))
            elapsed = time.monotonic() - t0
            if (speech and quiet >= END_SILENCE) or elapsed >= MAX_LEN:
                break
            if not speech and elapsed >= NO_SPEECH:
                self._cancel = True
        self.proc.terminate()
        self.heard = speech
        if self._cancel or not (speech or self._finish):
            GLib.idle_add(self.on_done, None)
            return
        os.makedirs(os.path.dirname(CLIP), exist_ok=True)
        with wave.open(CLIP, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(b"".join(frames))
        GLib.idle_add(self.on_done, CLIP)


class Wave(Gtk.DrawingArea):
    """Live level bars while listening; a soft travelling shimmer while transcribing."""

    BARS = 28

    def __init__(self):
        super().__init__()
        self.set_size_request(-1, 26)
        self.levels = [0.0] * self.BARS
        self.shown = [0.0] * self.BARS
        self.busy = False
        self._tick = 0
        self.connect("draw", self._draw)
        self.connect("map", lambda *_: self._start())

    def _start(self):
        if not self._tick:
            self._tick = self.add_tick_callback(self._frame)

    def push(self, level):
        self.levels = self.levels[1:] + [level]

    def reset(self, busy=False):
        self.busy = busy
        self.levels = [0.0] * self.BARS

    def _frame(self, _w, clock):
        if not self.get_mapped():
            self._tick = 0
            return False
        t = clock.get_frame_time() / 1e6
        for i in range(self.BARS):
            target = (0.25 + 0.2 * math.sin(t * 6 - i * 0.45)) if self.busy else self.levels[i]
            self.shown[i] += (target - self.shown[i]) * 0.35
        self.queue_draw()
        return True

    def _draw(self, w, cr):
        width, height = w.get_allocated_width(), w.get_allocated_height()
        slot = width / self.BARS
        bw = min(4.0, slot - 2)
        for i, v in enumerate(self.shown):
            h = 3 + v * (height - 3)
            x = i * slot + (slot - bw) / 2
            y = (height - h) / 2
            r = bw / 2
            cr.new_sub_path()
            cr.arc(x + r, y + r, r, math.pi, 0)
            cr.arc(x + r, y + h - r, r, 0, math.pi)
            cr.close_path()
            cr.set_source_rgba(1, 1, 1, 0.45 + 0.55 * min(1.0, v * 1.6))
            cr.fill()
        return False
