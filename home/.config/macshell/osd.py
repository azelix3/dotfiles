"""On-screen display for the volume / brightness / keyboard-light keys.

A small Control Center: the same glass panel and slider tile, dropping in under the menu bar at the
top right with the Control Center's slide + fade, the slider gliding to each new level."""
import cairo
from gi.repository import GLib, Gtk, GtkLayerShell

from common import glass, make_transparent
from controlcenter import Slider, volume_icon

SLIDE = 14   # px the panel travels while dropping in (as in the Control Center)
TOP = 6      # gap between the menu bar and the panel at rest
HOLD_MS = 1500

KBD_NAMES = ("Off", "Low", "High")


def kbd_icon(v):
    return "keyboard-brightness-symbolic"


class OSD(Gtk.Window):
    def __init__(self, app):
        super().__init__(application=app)
        make_transparent(self)
        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "macshell-osd")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.RIGHT, True)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, TOP - SLIDE)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.RIGHT, 8)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)
        self.connect("draw", self._clear)

        self.panel = glass(Gtk.Box(orientation=Gtk.Orientation.VERTICAL), "cc-panel", "osd")
        self.panel.set_size_request(300, -1)
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(160)
        self.stack.set_homogeneous(True)
        noop = lambda _v: None
        self.sliders = {
            "brightness": Slider("Display", "display-brightness-symbolic", noop),
            "kbd": Slider("Keyboard Brightness", "keyboard-brightness-symbolic", noop, icon_for=kbd_icon),
            "volume": Slider("Sound", "audio-volume-high-symbolic", noop, icon_for=volume_icon),
            "mic": Slider("Microphone", "audio-input-microphone-symbolic", noop),
        }
        for kind, s in self.sliders.items():
            s.GLIDE_MS = 220          # same easing time as the backlight fade
            s.TOLERANCE = 0           # every key press must move the bar
            s.scale.set_can_focus(False)
            # the title row also carries the level, right-aligned like macOS
            title = s.get_children()[0]
            s.remove(title)
            head = Gtk.Box(spacing=6)
            head.pack_start(title, True, True, 0)
            s.value_label = Gtk.Label(xalign=1)
            s.value_label.get_style_context().add_class("cc-sub")
            head.pack_end(s.value_label, False, False, 0)
            s.pack_start(head, False, False, 0)
            s.reorder_child(head, 0)
            self.stack.add_named(s, kind)
        self.panel.pack_start(self.stack, False, False, 0)
        self.add(self.panel)
        # Stack ignores set_visible_child_name() for hidden pages: show them now, or the very first
        # key press would fall back to the first page (Display) when show_all() runs
        self.panel.show_all()

        self._progress = 0.0
        self._anim = 0
        self._hide_id = 0
        self.connect("realize", self._passthrough)
        self._set_progress(0.0)

    def _clear(self, _w, cr):
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        return False

    def _passthrough(self, *_):
        # Never take clicks: the panel just floats over whatever is underneath
        self.get_window().input_shape_combine_region(cairo.Region(), 0, 0)

    # ------------------------------------------------------------------ levels

    def show_level(self, kind, value=None, muted=None):
        """kind: brightness | kbd | volume | mic. value in % (kbd: 0-2); None = read it now."""
        from common import output
        import re
        s = self.sliders.get(kind)
        if s is None:
            return
        text = ""
        if kind == "volume":
            if value is None:
                vol = re.search(r"(\d+)%", output("pactl get-sink-volume @DEFAULT_SINK@"))
                value = min(int(vol.group(1)), 100) if vol else 0
                muted = "yes" in output("pactl get-sink-mute @DEFAULT_SINK@")
            text = "Muted" if muted else f"{value}%"
            shown = 0 if muted else value
            s.set_icon(volume_icon(shown))
        elif kind == "mic":
            vol = re.search(r"(\d+)%", output("pactl get-source-volume @DEFAULT_SOURCE@"))
            value = min(int(vol.group(1)), 100) if vol else 0
            muted = "yes" in output("pactl get-source-mute @DEFAULT_SOURCE@")
            text = "Muted" if muted else f"{value}%"
            shown = 0 if muted else value
            s.set_icon("microphone-sensitivity-muted-symbolic" if muted else "audio-input-microphone-symbolic")
        elif kind == "kbd":
            value = max(0, min(2, value or 0))
            text = KBD_NAMES[value]
            shown = value * 50
        else:
            if value is None:
                value = self.get_application().brightness.percent()
            text = f"{value}%"
            shown = value
        s.value_label.set_text(text)

        appearing = not self.get_visible() or self._progress < 0.5
        switching = self.stack.get_visible_child_name() != kind
        if appearing:
            # start from the old level so the bar visibly glides to the new one
            self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
        self.stack.set_visible_child_name(kind)
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        if not self.get_visible():
            self.show_all()
        if appearing or switching:
            s._touched = 0.0
        s.set_value(shown, external=True)

        if self._hide_id:
            GLib.source_remove(self._hide_id)
        self._hide_id = GLib.timeout_add(HOLD_MS, self._leave)
        if self._progress < 1.0:
            self._animate(1.0, 200)

    # ------------------------------------------------------------------ motion

    def _leave(self):
        self._hide_id = 0
        self._animate(0.0, 180, then=self.hide)
        return False

    def _set_progress(self, p):
        """0 = hidden (transparent, raised by SLIDE px), 1 = shown in place. Total height stays fixed."""
        self._progress = p
        self.panel.set_opacity(p)
        top = round(SLIDE * p)
        self.panel.set_margin_top(top)
        self.panel.set_margin_bottom(SLIDE - top)
        self.queue_draw()

    def _animate(self, target, ms, then=None):
        """Same curves as the Control Center: ease-out in, quicker ease-in out."""
        if self._anim:
            self.remove_tick_callback(self._anim)
        start, t0 = self._progress, [None]
        appearing = target > start

        def tick(_w, clock):
            now = clock.get_frame_time()
            if t0[0] is None:
                t0[0] = now
            t = min(1.0, (now - t0[0]) / (ms * 1000))
            eased = 1 - (1 - t) ** 3 if appearing else t * t
            self._set_progress(start + (target - start) * eased)
            if t >= 1.0:
                self._anim = 0
                if then:
                    then()
                return False
            return True
        self._anim = self.add_tick_callback(tick)
