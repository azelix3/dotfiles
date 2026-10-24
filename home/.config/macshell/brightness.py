"""Screen brightness without spawning processes: read sysfs, set through logind, fade like macOS."""
import os

from gi.repository import Gio, GLib

BACKLIGHT = "/sys/class/backlight"
STEP = 10       # % per key press
FADE_MS = 220   # long enough to read as a glide, short enough to feel instant


class Brightness:
    def __init__(self):
        names = sorted(os.listdir(BACKLIGHT)) if os.path.isdir(BACKLIGHT) else []
        self.name = names[0] if names else None
        self.max = self._read("max_brightness") or 1
        self.target = None   # raw value we are fading to (None = idle)
        self.target_current = None
        self._fade = 0
        self._bus = None

    def _read(self, attr):
        if not self.name:
            return None
        try:
            with open(os.path.join(BACKLIGHT, self.name, attr)) as f:
                return int(f.read())
        except (OSError, ValueError):
            return None

    @property
    def available(self):
        return self.name is not None

    def percent(self):
        """Current level in %. While fading, the destination (what the user asked for)."""
        raw = self.target if self.target is not None else self._read("brightness")
        return round((raw or 0) * 100 / self.max)

    def _set_raw(self, raw):
        """Ask logind to set the backlight (allowed for the active session, no root needed)."""
        if self._bus is None:
            self._bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        self._bus.call("org.freedesktop.login1", "/org/freedesktop/login1/session/auto",
                       "org.freedesktop.login1.Session", "SetBrightness",
                       GLib.Variant("(ssu)", ("backlight", self.name, int(raw))),
                       None, Gio.DBusCallFlags.NONE, 1000, None, None, None)

    def set_percent(self, pct, fade=True):
        """Go to pct (1-100). With fade, the backlight eases there over FADE_MS like macOS."""
        if not self.available:
            return
        pct = max(1, min(100, pct))
        goal = round(pct * self.max / 100)
        start = self._read("brightness") if self.target is None else self.target_current
        if self._fade:
            GLib.source_remove(self._fade)
            self._fade = 0
        self.target = goal
        if not fade or start is None or start == goal:
            self._set_raw(goal)
            self.target_current = goal
            self.target = None
            return
        t0 = GLib.get_monotonic_time()

        def step():
            t = min(1.0, (GLib.get_monotonic_time() - t0) / (FADE_MS * 1000))
            value = round(start + (goal - start) * (1 - (1 - t) ** 3))
            if value != self.target_current:
                self._set_raw(value)
                self.target_current = value
            if t >= 1.0:
                self._fade = 0
                self.target = None
                return False
            return True
        self.target_current = start
        self._fade = GLib.timeout_add(16, step)

    def step(self, direction):
        """Key press: one STEP up (+1) or down (-1). Returns the new level in %."""
        pct = self.percent()
        if direction > 0:
            new = 10 if pct < 10 else (pct // STEP + 1) * STEP   # 47 -> 50, 50 -> 60
        else:
            new = ((pct - 1) // STEP) * STEP or 1           # 47 -> 40, 10 -> 1 (never fully dark)
        new = max(1, min(100, new))
        self.set_percent(new)
        return new
