"""Unlock transition: covers every output with the lock screen's blurred background, waits for the
desktop (macshell + waybar) to be up, then fades it away so the desktop comes into focus instead of
popping in piece by piece.

Started by lockscreen.py *before* it unlocks: once our surfaces are on screen (under the lock) we
write b"1" to $MACSHELL_REVEAL_FD, the lock goes away and the hand-over is seamless."""
import math
import os
import subprocess
import sys
import time

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("GtkLayerShell", "0.1")
import cairo  # noqa: E402
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, GtkLayerShell  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
BACKGROUND = os.path.join(HERE, "lockscreen.png")
HOLD_MAX = 4.0      # never wait longer than this for the desktop (s)
SETTLE = 0.25       # once it's up, give its panels a moment to paint their first frame (s)
FADE = 1.1          # fade-out (s)
ZOOM = 0.03         # the blurred image also grows by this much while it fades (starts at 1: no jump)


def desktop_ready(bus):
    try:
        owned = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                              "NameHasOwner", GLib.Variant("(s)", ("dev.macshell.Shell",)),
                              GLib.VariantType("(b)"), Gio.DBusCallFlags.NONE, 500, None).unpack()[0]
    except GLib.Error:
        owned = False
    return owned and subprocess.run(["pgrep", "-x", "waybar"], capture_output=True).returncode == 0


class Cover(Gtk.Window):
    def __init__(self, monitor, reveal):
        super().__init__()
        self.reveal = reveal
        self.bg = None
        self.set_app_paintable(True)
        visual = self.get_screen().get_rgba_visual()
        if visual:
            self.set_visual(visual)
        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "macshell-reveal")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_monitor(self, monitor)
        for edge in (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.BOTTOM,
                     GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
            GtkLayerShell.set_anchor(self, edge, True)
        GtkLayerShell.set_exclusive_zone(self, -1)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)
        self.connect("draw", self._draw)
        self.connect("realize", lambda w: w.input_shape_combine_region(cairo.Region()))  # click-through

    def _draw(self, _w, cr):
        w, h = self.get_allocated_width(), self.get_allocated_height()
        scale = self.get_scale_factor()
        if not self.bg or self.bg.get_width() != w * scale:
            try:
                self.bg = GdkPixbuf.Pixbuf.new_from_file_at_scale(BACKGROUND, w * scale, h * scale, False)
            except GLib.Error:
                self.bg = None
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        a = self.reveal.alpha
        z = 1 + ZOOM * (1 - a)
        cr.translate(w / 2, h / 2)
        cr.scale(z / scale, z / scale)
        cr.translate(-w * scale / 2, -h * scale / 2)
        if self.bg:
            Gdk.cairo_set_source_pixbuf(cr, self.bg, 0, 0)
        else:
            cr.set_source_rgb(0.07, 0.10, 0.20)
        # never fully transparent while animating: the compositor would stop sending frames
        cr.paint_with_alpha(max(a, 0.004))
        if not self.reveal.shown:
            self.reveal.on_shown()
        return False


class Reveal:
    def __init__(self):
        fd = os.environ.pop("MACSHELL_REVEAL_FD", None)
        self.fd = int(fd) if fd else None
        self.alpha = 1.0
        self.shown = False
        self.started = time.monotonic()
        self.fade_from = None
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        display = Gdk.Display.get_default()
        self.covers = [Cover(display.get_monitor(i), self) for i in range(display.get_n_monitors())]
        for c in self.covers:
            c.show_all()
        GLib.timeout_add(HOLD_MAX * 1000 + 3000, self._quit)  # safety net, whatever happens

    def on_shown(self):
        """First frame drawn: let the lock screen go (after a frame, so it really reached the screen)."""
        self.shown = True
        GLib.timeout_add(40, self._notify)

    def _notify(self):
        if self.fd is not None:
            try:
                os.write(self.fd, b"1")
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None
        self.ready_at = None
        GLib.timeout_add(100, self._wait)
        return False

    def _wait(self):
        now = time.monotonic()
        if self.ready_at is None and (desktop_ready(self.bus) or now - self.started > HOLD_MAX):
            self.ready_at = now
        if self.ready_at is not None and now - self.ready_at >= SETTLE:
            self.fade_from = now
            self.covers[0].add_tick_callback(self._frame)
            return False
        return True

    def _frame(self, _w, _clock):
        t = min(1.0, (time.monotonic() - self.fade_from) / FADE)
        self.alpha = 1 - (1 - math.cos(math.pi * t)) / 2  # ease in-out
        for c in self.covers:
            c.queue_draw()
        if t >= 1.0:
            GLib.timeout_add(50, self._quit)
            return False
        return True

    def _quit(self):
        Gtk.main_quit()
        return False


if __name__ == "__main__":
    Reveal()
    Gtk.main()
    sys.exit(0)
