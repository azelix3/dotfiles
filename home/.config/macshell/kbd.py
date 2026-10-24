"""Keyboard backlight: three positions (Off / Low / High), set through logind, watched through sysfs.

ThinkPads change the light themselves on Fn+Space and only announce it through brightness_hw_changed,
so that file is watched (sysfs signals changes with POLLPRI) and every change is reported to on_change."""
import os

from gi.repository import Gio, GLib

LEDS = "/sys/class/leds"


class KeyboardLight:
    def __init__(self, on_change):
        names = sorted(n for n in os.listdir(LEDS) if n.endswith("kbd_backlight")) if os.path.isdir(LEDS) else []
        self.name = names[0] if names else None
        self.on_change = on_change
        self.max = self._read("max_brightness") or 2
        self._bus = None
        self._watch()

    @property
    def available(self):
        return self.name is not None

    def _read(self, attr):
        if not self.name:
            return None
        try:
            with open(os.path.join(LEDS, self.name, attr)) as f:
                return int(f.read())
        except (OSError, ValueError):
            return None

    def level(self):
        """0 (off), 1 (low) or 2 (high), whatever the hardware's own scale is."""
        raw = self._read("brightness") or 0
        return round(raw * 2 / self.max)

    def set_level(self, level):
        if not self.available:
            return
        level = max(0, min(2, level))
        if self._bus is None:
            self._bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        self._bus.call("org.freedesktop.login1", "/org/freedesktop/login1/session/auto",
                       "org.freedesktop.login1.Session", "SetBrightness",
                       GLib.Variant("(ssu)", ("leds", self.name, round(level * self.max / 2))),
                       None, Gio.DBusCallFlags.NONE, 1000, None, None, None)

    def step(self, action):
        """up / down / toggle (cycles Off → Low → High → Off like Fn+Space). Returns the new level."""
        cur = self.level()
        new = cur + 1 if action == "up" else cur - 1 if action == "down" else (cur + 1) % 3
        new = max(0, min(2, new))
        self.set_level(new)
        return new

    def _watch(self):
        path = os.path.join(LEDS, self.name or "", "brightness_hw_changed")
        try:
            self._fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            os.read(self._fd, 16)  # sysfs only notifies after a first read
        except OSError:
            return
        GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, self._fd, GLib.IOCondition.PRI | GLib.IOCondition.ERR,
                              self._changed)

    def _changed(self, fd, _cond):
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            raw = int(os.read(fd, 16) or b"0")
        except (OSError, ValueError):
            return True
        self.on_change(round(raw * 2 / self.max))
        return True
