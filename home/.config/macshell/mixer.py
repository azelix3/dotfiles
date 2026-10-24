"""Volume mixer (click the speaker in the menu bar): output volume and device, one slider per app
playing sound, microphone level and input device. Control Center glass, sliders and effects."""
import json
import os
import threading
import time

from gi.repository import Gio, GLib, Gtk, GtkLayerShell, Pango

from common import Overlay, follow, glass, icon_image, output, run
from controlcenter import Slider, bg, flat_button, spawn, volume_icon


MICMUTE = os.path.expanduser("~/.local/bin/macshell-micmute")  # all mics at once, so the LED follows


def pactl_json(*what):
    try:
        return json.loads(output("pactl -f json " + " ".join(what)) or "[]")
    except ValueError:
        return []


def percent(entry):
    """Average of the channel volumes, in %."""
    vols = [int(ch["value_percent"].rstrip("%")) for ch in (entry.get("volume") or {}).values()
            if str(ch.get("value_percent", "")).rstrip("%").isdigit()]
    return round(sum(vols) / len(vols)) if vols else 0


def _binary(props):
    """The program behind a stream. Apps going through PipeWire's ALSA plugin (tidal-hifi, …) only
    say "PipeWire ALSA [binary]"."""
    name = props.get("application.name") or ""
    if name.startswith("PipeWire ALSA [") and name.endswith("]"):
        return name[len("PipeWire ALSA ["):-1]
    return props.get("application.process.binary") or ""


def _desktop(props):
    for cand in (props.get("application.id"), _binary(props)):
        if cand:
            info = Gio.DesktopAppInfo.new(cand + ".desktop")
            if info:
                return info
    return None


def app_label(props):
    info = _desktop(props)
    if info:
        return info.get_display_name()
    name = props.get("application.name") or ""
    if name.startswith("PipeWire ALSA ["):
        name = ""
    return name or _binary(props) or "Unknown"


def app_icon(props):
    info = _desktop(props)
    if info and info.get_icon():
        return info.get_icon().to_string()  # an icon name or a file path
    theme = Gtk.IconTheme.get_default()
    for name in (props.get("application.icon_name"), _binary(props),
                 (props.get("application.name") or "").lower()):
        if name and theme.has_icon(name):
            return name
    return "audio-x-generic-symbolic"


class DeviceList(Gtk.Box):
    """Output or input devices; the current one has a check mark. Click to switch."""

    def __init__(self, on_pick):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.on_pick = on_pick
        self._shown = None

    def set_devices(self, devices, current, icon):
        key = (tuple((d["name"], d.get("description")) for d in devices), current)
        if key == self._shown:
            return
        self._shown = key
        for c in self.get_children():
            c.destroy()
        for d in devices:
            b = flat_button("cc-net")
            row = Gtk.Box(spacing=8)
            row.pack_start(icon_image(icon, 16), False, False, 0)
            row.pack_start(Gtk.Label(label=d.get("description") or d["name"], xalign=0,
                                     ellipsize=Pango.EllipsizeMode.END), True, True, 0)
            if d["name"] == current:
                row.pack_end(icon_image("object-select-symbolic", 13), False, False, 0)
            b.add(row)
            b.connect("clicked", lambda _b, n=d["name"]: self.on_pick(n))
            self.pack_start(b, False, False, 0)
        self.show_all()


class Mixer(Overlay):
    def __init__(self, app):
        super().__init__(app, "macshell-mixer", halign=Gtk.Align.END,
                         margins=(36, 8, 0, 0), keyboard=GtkLayerShell.KeyboardMode.ON_DEMAND)
        self.glow, self.stagger, self.corner_radius = True, True, 26
        glass(self.panel, "cc-panel")
        self.panel.set_size_request(340, -1)
        self.panel.set_spacing(10)
        self.state = {}

        title = Gtk.Label(label="Sound", xalign=0)
        title.get_style_context().add_class("nc-title")
        title.set_margin_start(6)
        self.panel.pack_start(title, False, False, 0)

        # Output: master slider + devices, in one tile
        self.out = Slider("Output", "audio-volume-high-symbolic", self._set_out,
                          on_icon=self._mute_out, icon_for=volume_icon)
        self.sinks = DeviceList(lambda n: self._pick("set-default-sink", n))
        self.out.pack_start(self.sinks, False, False, 0)
        self.panel.pack_start(self.out, False, False, 0)

        # Apps: one slider each, rebuilt when the set of streams changes
        self.apps_tile = glass(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8), "cc-tile")
        t = Gtk.Label(label="Applications", xalign=0)
        t.get_style_context().add_class("cc-title")
        self.apps_tile.pack_start(t, False, False, 0)
        self.apps_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.apps_tile.pack_start(self.apps_box, False, False, 0)
        self.no_apps = Gtk.Label(label="No apps are playing sound", xalign=0)
        self.no_apps.get_style_context().add_class("cc-sub")
        self.apps_tile.pack_start(self.no_apps, False, False, 0)
        self.panel.pack_start(self.apps_tile, False, False, 0)
        self.app_rows = {}

        # Input
        self.mic = Slider("Input", "audio-input-microphone-symbolic", self._set_in,
                          on_icon=self._mute_in,
                          icon_for=lambda v: "microphone-sensitivity-muted-symbolic" if v <= 0
                          else "audio-input-microphone-symbolic")
        self.sources = DeviceList(lambda n: self._pick("set-default-source", n))
        self.mic.pack_start(self.sources, False, False, 0)
        self.panel.pack_start(self.mic, False, False, 0)

        more = flat_button("cc-seg", label="Sound Settings…")
        more.connect("clicked", lambda *_: (self.close_panel(), run("~/.local/bin/macshell settings sound")))
        self.panel.pack_start(more, False, False, 0)
        self.hover_targets = [self.out, self.apps_tile, self.mic]
        for w in (self.no_apps, self.sinks, self.sources, self.mic):
            w.show_all()  # children visible once, before show_all() stops reaching them
            w.hide()
            w.set_no_show_all(True)  # shown by _apply once we know; show_all() must not flash them
        self._pending = 0
        threading.Thread(target=self._watch, daemon=True).start()

    # ------------------------------------------------------------------ reading

    def on_show(self):
        self.refresh()

    def _watch(self):
        """Follow the audio server's events so sliders track keys, apps and devices live."""
        while True:
            try:
                proc = follow(["pactl", "subscribe"])
                for _line in proc.stdout:
                    GLib.idle_add(self._event)
                proc.wait()
            except OSError:
                pass
            time.sleep(2)  # audio server restarted: reconnect

    def _event(self):
        if self.get_visible() and not self._pending:
            self._pending = GLib.timeout_add(60, self._coalesced)
        return False

    def _coalesced(self):
        self._pending = 0
        self.refresh()
        return False

    def refresh(self):
        def read():
            sinks = [s for s in pactl_json("list", "sinks") if isinstance(s, dict)]
            sources = [s for s in pactl_json("list", "sources") if isinstance(s, dict)
                       and not s.get("name", "").endswith(".monitor")]
            inputs = [s for s in pactl_json("list", "sink-inputs") if isinstance(s, dict)]
            return sinks, sources, inputs, output("pactl get-default-sink"), output("pactl get-default-source")
        bg(read, self._apply)
        return False

    def _apply(self, res):
        sinks, sources, inputs, dsink, dsource = res
        sink = next((s for s in sinks if s["name"] == dsink), None)
        source = next((s for s in sources if s["name"] == dsource), None)
        self.state = {"out_mute": bool(sink and sink.get("mute")), "in_mute": bool(source and source.get("mute"))}
        if sink:
            self.out.set_value(0 if sink.get("mute") else percent(sink))
        self.sinks.set_devices(sinks, dsink, "audio-speakers-symbolic")
        self.sinks.set_visible(len(sinks) > 1)
        self.mic.set_visible(bool(sources))
        if source:
            self.mic.set_value(0 if source.get("mute") else percent(source))
        self.sources.set_devices(sources, dsource, "audio-input-microphone-symbolic")
        self.sources.set_visible(len(sources) > 1)

        streams = {s["index"]: s for s in inputs
                   if (s.get("properties") or {}).get("media.role") != "event"}  # skip click/notify sounds
        for idx in list(self.app_rows):
            if idx not in streams:
                self.app_rows.pop(idx).destroy()
        for idx, s in sorted(streams.items()):
            props = s.get("properties") or {}
            row = self.app_rows.get(idx)
            if row is None:
                row = self._app_row(idx, props)
                self.app_rows[idx] = row
                self.apps_box.pack_start(row, False, False, 0)
                row.show_all()
            row.muted = bool(s.get("mute"))
            row.set_value(0 if row.muted else percent(s))
        self.no_apps.set_visible(not streams)
        return False

    def _app_row(self, idx, props):
        row = Slider(app_label(props), app_icon(props),
                     lambda v, i=idx: spawn("pactl", "set-sink-input-volume", str(i), f"{v}%"),
                     on_icon=lambda i=idx: self._mute_app(i))
        # a row inside the Applications tile, not a tile of its own
        ctx = row.get_style_context()
        for cls in ("glass", "cc-tile"):
            ctx.remove_class(cls)
        row.get_style_context().add_class("mixer-app")
        label = row.get_children()[0]
        label.set_ellipsize(Pango.EllipsizeMode.END)
        label.set_max_width_chars(30)
        label.get_style_context().remove_class("cc-title")
        label.get_style_context().add_class("mixer-app-title")
        row.muted = False
        return row

    # ------------------------------------------------------------------ changing

    def _set_out(self, v):
        if self.state.get("out_mute"):
            spawn("pactl", "set-sink-mute", "@DEFAULT_SINK@", "0")
            self.state["out_mute"] = False
        spawn("pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{v}%")

    def _set_in(self, v):
        if self.state.get("in_mute"):
            spawn(MICMUTE, "0")
            self.state["in_mute"] = False
        spawn("pactl", "set-source-volume", "@DEFAULT_SOURCE@", f"{v}%")

    def _mute_out(self):
        self.out._touched = 0.0
        spawn("pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle")

    def _mute_in(self):
        self.mic._touched = 0.0
        spawn(MICMUTE)

    def _mute_app(self, idx):
        row = self.app_rows.get(idx)
        if row:
            row._touched = 0.0
        spawn("pactl", "set-sink-input-mute", str(idx), "toggle")

    def _pick(self, cmd, name):
        spawn("pactl", cmd, name)
        GLib.timeout_add(150, self.refresh)
