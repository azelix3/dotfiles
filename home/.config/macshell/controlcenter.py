"""Control Center (menu-bar toggles panel)."""
import re
import shutil
import subprocess
import threading
import time

from gi.repository import GLib, Gtk, GtkLayerShell, Pango

import prefs
from common import Overlay, follow, glass, icon_image, output, run


def spawn(*argv):
    """Run a command directly (no shell): fast enough to call on every slider step."""
    try:
        subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def bg(fn, then):
    """Run fn in a thread and pass its result to then() on the main loop."""
    threading.Thread(target=lambda: GLib.idle_add(then, fn()), daemon=True).start()


def flat_button(cls, child=None, label=None):
    b = Gtk.Button(label=label) if label else Gtk.Button()
    b.set_relief(Gtk.ReliefStyle.NONE)
    b.get_style_context().add_class(cls)
    if child:
        b.add(child)
    return b


class Toggle(Gtk.Box):
    """Round icon button + title/subtitle, like a Control Center module row.

    The icon toggles; the text toggles too, or opens a detail list when on_more is given.
    """

    def __init__(self, icon, title, on_toggle, on_more=None):
        super().__init__(spacing=10)
        self.btn = flat_button("cc-circle", icon_image(icon, 16))
        self.btn.set_valign(Gtk.Align.CENTER)
        self.btn.connect("clicked", lambda *_: (self.ripple(), on_toggle()))
        self.pack_start(self.btn, False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        text.set_valign(Gtk.Align.CENTER)
        self.title = Gtk.Label(label=title, xalign=0)
        self.title.get_style_context().add_class("cc-title")
        self.sub = Gtk.Label(label="", xalign=0)
        self.sub.set_ellipsize(Pango.EllipsizeMode.END)
        self.sub.set_max_width_chars(14)
        self.sub.set_width_chars(14)  # fixed width: text changes must never resize the panel
        self.sub.get_style_context().add_class("cc-sub")
        text.pack_start(self.title, False, False, 0)
        text.pack_start(self.sub, False, False, 0)
        tb = flat_button("cc-textbtn", text)
        tb.connect("clicked", lambda *_: (on_more or on_toggle)())
        self.pack_start(tb, True, True, 0)

    def ripple(self):
        """A ring that expands out of the button and fades (see .cc-circle.pulse in style.css)."""
        ctx = self.btn.get_style_context()
        ctx.add_class("pulse")
        GLib.timeout_add(170, lambda: ctx.remove_class("pulse") or False)

    def set_state(self, on, sub=None):
        ctx = self.btn.get_style_context()
        (ctx.add_class if on else ctx.remove_class)("on")
        if sub is not None:
            self.sub.set_text(sub)


def battery_icon(pct):
    level = min(100, (pct + 5) // 10 * 10)
    return f"battery-level-{level}-symbolic"


def volume_icon(v):
    return ("audio-volume-muted-symbolic" if v <= 0 else "audio-volume-low-symbolic" if v < 34 else
            "audio-volume-medium-symbolic" if v < 67 else "audio-volume-high-symbolic")


class Slider(Gtk.Box):
    """Glass slider tile. The icon cross-fades as the value moves, outside updates glide into place,
    and right after the user touches it, read-back values (rounded by the system) are ignored."""

    SETTLE = 2.5     # s after a user change during which re-read values are ignored
    TOLERANCE = 2    # % difference treated as rounding noise
    GLIDE_MS = 120

    def __init__(self, title, icon, on_change, on_icon=None, icon_for=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        glass(self, "cc-tile")
        label = Gtk.Label(label=title, xalign=0)
        label.get_style_context().add_class("cc-title")
        self.pack_start(label, False, False, 0)
        row = Gtk.Box(spacing=8)
        self.icon_for = icon_for or (lambda _v: icon)
        self.icons = Gtk.Stack()
        self.icons.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.icons.set_transition_duration(160)
        self.set_icon(icon)
        self.icon_btn = flat_button("cc-slider-icon", self.icons)
        if on_icon:
            self.icon_btn.connect("clicked", lambda *_: on_icon())
        row.pack_start(self.icon_btn, False, False, 0)
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.scale.set_draw_value(False)
        self.scale.set_hexpand(True)
        self.scale.get_style_context().add_class("cc-scale")
        row.pack_start(self.scale, True, True, 0)
        self.pack_start(row, False, False, 0)
        self._quiet = False
        self._pending = 0
        self._latest = self._sent = None
        self._touched = 0.0
        self._glide = 0
        self.scale.connect("value-changed", self._changed, on_change)

    def set_icon(self, name):
        if not self.icons.get_child_by_name(name):
            img = icon_image(name, 16)
            img.show()
            self.icons.add_named(img, name)
        self.icons.set_visible_child_name(name)

    THROTTLE_MS = 30  # while dragging, send the value at most this often (and the final one on release)

    def _changed(self, scale, on_change):
        if self._quiet:
            return
        self._touched = time.monotonic()
        if self._glide:
            self.scale.remove_tick_callback(self._glide)
            self._glide = 0
        self.set_icon(self.icon_for(scale.get_value()))  # immediately, not after the command
        self._on_change = on_change
        self._latest = int(round(scale.get_value()))
        if self._pending:
            return  # the running throttle timer will send the latest value
        self._send()
        self._pending = GLib.timeout_add(self.THROTTLE_MS, self._trail)

    def _send(self):
        self._sent = self._latest
        self._on_change(self._latest)

    def _trail(self):
        if self._latest != self._sent:
            self._send()
            return True  # keep throttling while values keep coming
        self._pending = 0
        return False

    def set_value(self, v, external=False):
        """Value read from the system: glide to it unless the user just set it (or it's rounding noise).

        external=True means it changed elsewhere (a key press), so it wins over the settle pause."""
        if self.scale.get_state_flags() & Gtk.StateFlags.ACTIVE:
            return  # don't fight the user while dragging
        if not external and time.monotonic() - self._touched < self.SETTLE:
            return
        current = self.scale.get_value()
        if abs(v - current) <= self.TOLERANCE and v != 0:
            return
        self.set_icon(self.icon_for(v))
        if not self.scale.get_mapped():
            self._set_quietly(v)
            return
        if self._glide:
            self.scale.remove_tick_callback(self._glide)
        t0 = [None]

        def tick(_w, clock):
            now = clock.get_frame_time()
            if t0[0] is None:
                t0[0] = now
            t = min(1.0, (now - t0[0]) / (self.GLIDE_MS * 1000))
            self._set_quietly(current + (v - current) * (1 - (1 - t) ** 3))
            if t >= 1.0:
                self._glide = 0
                return False
            return True
        self._glide = self.scale.add_tick_callback(tick)

    def _set_quietly(self, v):
        self._quiet = True
        self.scale.set_value(v)
        self._quiet = False


class DetailList(Gtk.Revealer):
    """Expandable list under the top tiles (Wi-Fi networks, Bluetooth devices)."""

    def __init__(self):
        super().__init__()
        self.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.box = glass(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2), "cc-tile")
        self.add(self.box)
        self.kind = None

    def clear(self, title):
        for c in self.box.get_children():
            self.box.remove(c)
        t = Gtk.Label(label=title, xalign=0)
        t.get_style_context().add_class("cc-title")
        self.box.pack_start(t, False, False, 4)

    def note(self, text):
        lbl = Gtk.Label(label=text, xalign=0)
        lbl.get_style_context().add_class("cc-sub")
        self.box.pack_start(lbl, False, False, 2)

    def row(self, icon, label, on_click, trailing=(), detail=None):
        b = flat_button("cc-net")
        row = Gtk.Box(spacing=8)
        row.pack_start(icon_image(icon, 16), False, False, 0)
        row.pack_start(Gtk.Label(label=label, xalign=0, ellipsize=Pango.EllipsizeMode.END), True, True, 0)
        for t in trailing:
            row.pack_end(icon_image(t, 13), False, False, 0)
        if detail:  # (icon, text), e.g. a device's battery
            lbl = Gtk.Label(label=detail[1])
            lbl.get_style_context().add_class("cc-sub")
            row.pack_end(lbl, False, False, 0)
            row.pack_end(icon_image(detail[0], 14), False, False, 0)
        b.add(row)
        b.connect("clicked", lambda *_: on_click())
        self.box.pack_start(b, False, False, 0)

    def link(self, label, on_click):
        b = flat_button("cc-net", label=label)
        b.get_child().set_xalign(0)
        b.connect("clicked", lambda *_: on_click())
        self.box.pack_start(b, False, False, 0)


class ControlCenter(Overlay):
    PROFILES = [("power-saver", "Low Power"), ("balanced", "Balanced"), ("performance", "Performance")]

    def __init__(self, app):
        super().__init__(app, "macshell-control-center", halign=Gtk.Align.END,
                         margins=(36, 8, 0, 0), keyboard=GtkLayerShell.KeyboardMode.ON_DEMAND)
        self.glow, self.stagger, self.corner_radius = True, True, 26
        self.state = {}
        self.hold = {}  # key -> time until which a clicked value wins over re-read state
        self.panel.set_size_request(340, -1)
        self.panel.set_spacing(10)
        glass(self.panel, "cc-panel")

        top = Gtk.Box(spacing=10, homogeneous=True)
        net = glass(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, homogeneous=True), "cc-tile")
        self.wifi = Toggle("network-wireless-symbolic", "Wi-Fi", self.toggle_wifi, self.show_networks)
        self.bt = Toggle("bluetooth-active-symbolic", "Bluetooth", self.toggle_bt, self.show_bt_devices)
        self.airplane = Toggle("airplane-mode-symbolic", "Airplane Mode", self.toggle_airplane)
        for t in (self.wifi, self.bt, self.airplane):
            net.pack_start(t, True, True, 0)
        top.pack_start(net, True, True, 0)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for attr, icon, title, fn in (("focus", "weather-clear-night-symbolic", "Focus", self.toggle_dnd),
                                      ("dark", "weather-few-clouds-night-symbolic", "Dark Mode", self.toggle_dark),
                                      ("night", "night-light-symbolic", "Night Shift", self.toggle_night)):
            tile = glass(Gtk.Box(), "cc-tile", "cc-small")
            toggle = Toggle(icon, title, fn)
            setattr(self, attr, toggle)
            tile.pack_start(toggle, True, True, 0)
            right.pack_start(tile, True, True, 0)
        top.pack_start(right, True, True, 0)
        self.panel.pack_start(top, False, False, 0)

        self.details = DetailList()
        self.panel.pack_start(self.details, False, False, 0)

        # Energy mode (power-profiles-daemon)
        self.energy = glass(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6), "cc-tile")
        energy_label = Gtk.Label(label="Energy Mode", xalign=0)
        energy_label.get_style_context().add_class("cc-title")
        self.energy.pack_start(energy_label, False, False, 0)
        seg = Gtk.Box(spacing=4, homogeneous=True)
        self.profile_btns = {}
        for key, label in self.PROFILES:
            b = flat_button("cc-seg", label=label)
            b.connect("clicked", lambda _b, k=key: self._optimistic({"profile": k}, f"powerprofilesctl set {k}", 600))
            self.profile_btns[key] = b
            seg.pack_start(b, True, True, 0)
        self.energy.pack_start(seg, False, False, 0)
        self.panel.pack_start(self.energy, False, False, 0)

        self.display = Slider("Display", "display-brightness-symbolic",
                              lambda v: app.brightness.set_percent(v, fade=False))
        self.panel.pack_start(self.display, False, False, 0)
        self.sound = Slider("Sound", "audio-volume-high-symbolic",
                            self._set_volume, on_icon=self.toggle_mute, icon_for=volume_icon)
        self.panel.pack_start(self.sound, False, False, 0)

        self.media = glass(Gtk.Box(spacing=10), "cc-tile")
        self.media.pack_start(icon_image("audio-x-generic", 40), False, False, 0)
        mtext = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        mtext.set_valign(Gtk.Align.CENTER)
        self.m_title = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.m_title.get_style_context().add_class("cc-title")
        self.m_artist = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.m_artist.get_style_context().add_class("cc-sub")
        mtext.pack_start(self.m_title, False, False, 0)
        mtext.pack_start(self.m_artist, False, False, 0)
        self.media.pack_start(mtext, True, True, 0)
        self.play_icon = icon_image("media-playback-start-symbolic", 18)
        for icon, cmd in (("media-skip-backward-symbolic", "previous"), (None, "play-pause"),
                          ("media-skip-forward-symbolic", "next")):
            b = flat_button("cc-media-btn", self.play_icon if icon is None else icon_image(icon, 18))
            b.connect("clicked", lambda _b, c=cmd: self._later(f"playerctl {c}", 300))
            self.media.pack_start(b, False, False, 0)
        self.panel.pack_start(self.media, False, False, 0)

        bottom = Gtk.Box(spacing=10, homogeneous=True)
        for icon, tip, fn in (("applets-screenshooter-symbolic", "Screenshot (select area)",
                               lambda: app.run_internal("screenshot:area")),
                              ("system-lock-screen-symbolic", "Lock Screen", lambda: run("~/.local/bin/macshell lock")),
                              ("preferences-system-notifications-symbolic", "Notification Center",
                               lambda: app.run_internal("notifications")),
                              ("emblem-system-symbolic", "System Settings", lambda: run("~/.local/bin/macshell settings"))):
            b = glass(Gtk.Button(), "cc-tile", "cc-square")
            b.add(icon_image(icon, 20))
            b.set_tooltip_text(tip)
            b.connect("clicked", lambda _b, f=fn: (self.close_panel(), f()))
            bottom.pack_start(b, True, True, 0)
        self.panel.pack_start(bottom, False, False, 0)
        self.hover_targets = [net, *right.get_children(), self.energy, self.display, self.sound, self.media,
                              *bottom.get_children()]
        # Optional sections: shown only when there is something to show. Keeping them out of
        # show_all() avoids a one-frame flash (and the panel resizing) every time it opens.
        for section in (self.energy, self.display, self.sound, self.media):
            section.show_all()  # children visible once, before show_all() stops reaching them
            section.hide()
            section.set_no_show_all(True)
        self._poll = 0
        GLib.idle_add(self.refresh)  # read state now so even the first opening is correct
        self._audio_pending = 0
        threading.Thread(target=self._watch_audio, daemon=True).start()

    def on_show(self):
        self.details.set_reveal_child(False)
        self.refresh()
        if not self._poll:
            self._poll = GLib.timeout_add_seconds(2, self._poll_tick)

    def _poll_tick(self):
        if not self.get_visible():
            self._poll = 0
            return False
        self.refresh()
        return True

    def open_panel(self):
        super().open_panel()
        self._apply_visibility()

    # ------------------------------------------------------------------ state

    def refresh(self):
        def read():
            s = {}
            s["wifi"] = output("nmcli radio wifi") == "enabled"
            # --rescan no: a rescan can take ~7 s, past output()'s timeout, and the tile said "Not Connected"
            s["ssid"] = next((l.split(":", 1)[1] for l in output("nmcli -t -f ACTIVE,SSID dev wifi list --rescan no").splitlines()
                              if l.startswith("yes:")), "")
            s["wired"] = bool(output("ip -o link show up | grep -E ': (en|eth)[^:]*:.*state UP'"))
            bt = output("timeout 2 bluetoothctl show", timeout=3)
            s["bt_avail"] = "Controller" in bt
            s["bt"] = "Powered: yes" in bt
            s["bt_conn"] = [l.split(" ", 2)[2] for l in output("timeout 2 bluetoothctl devices Connected", timeout=3).splitlines()
                            if l.startswith("Device ") and l.count(" ") >= 2]
            s["dnd"] = self.app.notifications.dnd
            s["night"] = prefs.load()["night_shift"]
            s["night_avail"] = bool(shutil.which("wlsunset"))
            s["gsettings"] = bool(shutil.which("gsettings"))
            s["dark"] = "dark" in output("gsettings get org.gnome.desktop.interface color-scheme")
            s["profile"] = output("powerprofilesctl get") if shutil.which("powerprofilesctl") else None
            cur, mx = output("brightnessctl g"), output("brightnessctl m")
            s["bright"] = round(int(cur) * 100 / int(mx)) if cur.isdigit() and mx.isdigit() and int(mx) else None
            vol = re.search(r"(\d+)%", output("pactl get-sink-volume @DEFAULT_SINK@"))
            s["vol"] = int(vol.group(1)) if vol else None
            s["mute"] = "yes" in output("pactl get-sink-mute @DEFAULT_SINK@")
            meta = output("playerctl metadata --format '{{status}}\t{{title}}\t{{artist}}' 2>/dev/null")
            s["media"] = meta.split("\t") if meta.count("\t") == 2 else None
            return s
        bg(read, self._apply)
        return False

    def _apply(self, s):
        now = time.monotonic()
        for key, until in list(self.hold.items()):
            if until > now and key in self.state:
                s[key] = self.state[key]  # the command for a recent click may not have finished yet
            elif until <= now:
                del self.hold[key]
        self.state = s
        wifi_sub = s["ssid"] or ("Off" if not s["wifi"] else "Wired connection" if s["wired"] else "Not Connected")
        self.wifi.set_state(s["wifi"], wifi_sub)
        if not s["bt_avail"]:
            bt_sub = "Unavailable"
        elif not s["bt"]:
            bt_sub = "Off"
        else:
            bt_sub = ", ".join(s["bt_conn"]) or "On"
        self.bt.set_state(s["bt"], bt_sub)
        airplane = not s["wifi"] and not s["bt"]
        self.airplane.set_state(airplane, "On" if airplane else "Off")
        self.focus.set_state(s["dnd"], "Do Not Disturb" if s["dnd"] else "Off")
        self.dark.set_state(s["dark"], "On" if s["dark"] else "Off")
        if s["night_avail"]:
            p = prefs.load()
            self.night.set_state(s["night"], prefs.night_shift_summary(p) if s["night"] else "Off")
        else:
            self.night.set_state(False, "Not installed")
        if s["bright"] is not None:
            self.display.set_value(s["bright"])
        if s["vol"] is not None:
            self.sound.set_value(0 if s["mute"] else s["vol"])
        for key, btn in self.profile_btns.items():
            ctx = btn.get_style_context()
            (ctx.add_class if key == s["profile"] else ctx.remove_class)("active")
        if s["media"]:
            status, title, artist = s["media"]
            self.m_title.set_text(title or "Unknown")
            self.m_artist.set_text(artist)
            self.play_icon.set_from_icon_name(
                "media-playback-pause-symbolic" if status == "Playing" else "media-playback-start-symbolic",
                Gtk.IconSize.BUTTON)
        self._apply_visibility()
        return False

    def _apply_visibility(self):
        s = self.state
        self.display.set_visible(s.get("bright") is not None)
        self.sound.set_visible(s.get("vol") is not None)
        self.energy.set_visible(bool(s.get("profile")))
        self.media.set_visible(bool(s.get("media")))

    # ------------------------------------------------------------------ actions

    def _later(self, cmd, delay=700):
        run(cmd)
        GLib.timeout_add(delay, self.refresh)

    def _optimistic(self, changes, cmd, delay=900):
        """Show the new state immediately, run the command, then confirm with a real re-read."""
        if self.state:
            self.state.update(changes)
            until = time.monotonic() + 2.5
            for key in changes:
                self.hold[key] = until
            self._apply(dict(self.state))
        self._later(cmd, delay)

    def toggle_wifi(self):
        on = not self.state.get("wifi")
        self._optimistic({"wifi": on}, f"nmcli radio wifi {'on' if on else 'off'}", 1200)

    def toggle_bt(self):
        if self.state.get("bt_avail"):
            on = not self.state.get("bt")
            self._optimistic({"bt": on}, f"bluetoothctl power {'on' if on else 'off'}", 1200)

    def toggle_airplane(self):
        # Airplane Mode = every radio off; turning it off brings Wi-Fi and Bluetooth back
        enable = self.state.get("wifi") or self.state.get("bt")
        radios = "off" if enable else "on"
        changes = {"wifi": not enable}
        if self.state.get("bt_avail"):
            changes["bt"] = not enable
        self._optimistic(changes, f"nmcli radio wifi {radios}; bluetoothctl power {radios}", 1500)

    def toggle_dnd(self):
        on = not self.state.get("dnd")
        self.app.notifications.set_dnd(on)
        self._optimistic({"dnd": on}, "true", 100)

    def toggle_dark(self):
        if not self.state.get("gsettings"):
            return
        dark = not self.state.get("dark")
        self._optimistic({"dark": dark},
                         f"gsettings set org.gnome.desktop.interface color-scheme {'prefer-dark' if dark else 'default'}; "
                         f"gsettings set org.gnome.desktop.interface gtk-theme WhiteSur-{'Dark' if dark else 'Light'}", 600)

    def toggle_night(self):
        if not self.state.get("night_avail"):
            return
        p = prefs.load()
        p["night_shift"] = not p["night_shift"]
        prefs.save(p)
        self._optimistic({"night": p["night_shift"]}, "true", 600)
        prefs.restart_night_shift(p)

    # ------------------------------------------------------------------ live updates (keys, other apps)

    def _watch_audio(self):
        """Follow the audio server's change events so the Sound slider tracks keys and apps instantly."""
        while True:
            try:
                proc = follow(["pactl", "subscribe"])
                for line in proc.stdout:
                    if "on sink" in line or "on server" in line:
                        GLib.idle_add(self._audio_event)
                proc.wait()
            except OSError:
                pass
            time.sleep(2)  # audio server restarted: reconnect

    def _audio_event(self):
        # coalesce bursts of events (one key press can emit several) into a single read
        if not self._audio_pending:
            self._audio_pending = GLib.timeout_add(15, self._audio_read)
        return False

    def _audio_read(self):
        self._audio_pending = 0
        if self.get_visible():
            self.external("volume")
        return False

    def external(self, kind):
        """Volume/brightness changed outside the panel (keys, apps): glide the slider there now."""
        if kind in ("volume", "mute"):
            def read():
                vol = re.search(r"(\d+)%", output("pactl get-sink-volume @DEFAULT_SINK@"))
                return int(vol.group(1)) if vol else None, "yes" in output("pactl get-sink-mute @DEFAULT_SINK@")

            def apply(res):
                vol, mute = res
                if vol is None:
                    return False
                self.state["vol"], self.state["mute"] = vol, mute
                self.sound.set_value(0 if mute else vol, external=True)
                return False
            bg(read, apply)
        elif kind == "brightness":
            b = self.app.brightness.percent()  # a sysfs read, no process to wait for
            self.state["bright"] = b
            self.display.set_value(b, external=True)

    def _set_volume(self, v):
        # the slider shows 0 while muted, so dragging it up unmutes
        if self.state.get("mute"):
            spawn("pactl", "set-sink-mute", "@DEFAULT_SINK@", "0")
        self.state["mute"], self.state["vol"] = False, v
        spawn("pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{v}%")

    def toggle_mute(self):
        muted = not self.state.get("mute")
        # glide the slider/icon right away (bypassing the "just touched" pause)
        self.sound._touched = 0.0
        self.sound.set_value(0 if muted else self.state.get("vol") or 0)
        self._optimistic({"mute": muted}, "pactl set-sink-mute @DEFAULT_SINK@ toggle", 500)

    def _open_details(self, kind, title):
        if self.details.get_reveal_child() and self.details.kind == kind:
            self.details.set_reveal_child(False)
            return False
        self.details.kind = kind
        self.details.clear(title)
        self.details.note("Searching…")
        self.details.box.show_all()
        self.details.set_reveal_child(True)
        return True

    def show_networks(self):
        if self._open_details("wifi", "Wi-Fi Networks"):
            bg(lambda: output("nmcli -t -f IN-USE,SSID,SIGNAL,SECURITY dev wifi list --rescan auto", timeout=8),
               self._fill_networks)

    def _fill_networks(self, text):
        d = self.details
        d.clear("Wi-Fi Networks")
        seen = set()
        known = set(output("nmcli -t -f NAME con show").splitlines())
        for line in text.splitlines():
            parts = re.split(r"(?<!\\):", line)
            if len(parts) < 4 or not parts[1] or parts[1] in seen:
                continue
            in_use, ssid, signal, security = parts[0] == "*", parts[1].replace("\\:", ":"), parts[2], parts[3]
            seen.add(ssid)
            strength = int(signal or 0)
            level = "excellent" if strength > 75 else "good" if strength > 50 else "ok" if strength > 25 else "weak"
            q = GLib.shell_quote(ssid)
            secured = bool(security) and security != "--"
            if in_use:
                cmd = f"nmcli con down id {q}"
            elif ssid in known:
                cmd = f"nmcli con up id {q}"
            elif secured:
                cmd = prefs.in_terminal("Join Wi-Fi", f"nmcli --ask dev wifi connect {q}")
            else:
                cmd = f"nmcli dev wifi connect {q}"
            trailing = [t for t, on in (("object-select-symbolic", in_use), ("changes-prevent-symbolic", secured)) if on]
            d.row(f"network-wireless-signal-{level}-symbolic", ssid,
                  lambda c=cmd: (self._later(c, 2500), d.set_reveal_child(False)), trailing)
        if not seen:
            d.note("Wi-Fi is off" if not self.state.get("wifi") else "No networks found")
        d.link("Wi-Fi Settings…", lambda: (self.close_panel(), run("~/.local/bin/macshell settings wifi")))
        d.box.show_all()
        return False

    def show_bt_devices(self):
        if self._open_details("bt", "Bluetooth Devices"):
            def read():
                def listed(which):
                    return {l.split(" ", 2)[1]: l.split(" ", 2)[2]
                            for l in output(f"timeout 2 bluetoothctl devices {which}", timeout=3).splitlines()
                            if l.startswith("Device ") and l.count(" ") >= 2}
                connected, paired, trusted = listed("Connected"), listed("Paired"), listed("Trusted")
                # some earbuds (TOZO) reconnect without ever bonding: they're only Trusted, not Paired
                devs = []
                for mac, name in {**trusted, **paired, **connected}.items():
                    info = output(f"timeout 2 bluetoothctl info {mac}", timeout=3)
                    icon = (re.search(r"Icon: (\S+)", info) or [None, ""])[1]
                    if not icon and mac not in paired and mac not in connected:
                        continue  # trusted-only, no device class: a bud's / charging case's side LE address
                    battery = re.search(r"Battery Percentage: \S+ \((\d+)\)", info)  # BlueZ Battery1 (HFP/BAS)
                    devs.append((mac, name, icon or "bluetooth", mac in connected,
                                 int(battery.group(1)) if battery and mac in connected else None))
                devs.sort(key=lambda d: (not d[3], d[1].lower()))  # connected first
                return devs
            bg(read, self._fill_bt)

    def _fill_bt(self, devs):
        d = self.details
        d.clear("Bluetooth Devices")
        if not self.state.get("bt"):
            d.note("Bluetooth is off")
        for mac, name, icon, connected, battery in devs:
            cmd = f"bluetoothctl {'disconnect' if connected else 'connect'} {mac}"
            d.row(icon if icon.endswith("-symbolic") else icon + "-symbolic", name,
                  lambda c=cmd: (self._later(c, 3000), d.set_reveal_child(False)),
                  ["object-select-symbolic"] if connected else [],
                  None if battery is None else (battery_icon(battery), f"{battery}%"))
        if not devs and self.state.get("bt"):
            d.note("No known devices")
        d.link("Pair New Device…", lambda: (self.close_panel(), run(
            prefs.in_terminal("Bluetooth", "sh -c 'echo \"Type: scan on, then pair <MAC>, trust <MAC>, connect <MAC>, exit\"; bluetoothctl'"))))
        d.box.show_all()
        return False
