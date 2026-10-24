"""Wi-Fi panel (click the Wi-Fi icon in the menu bar), like macOS: Wi-Fi switch, the network you are
on, the others nearby with signal and lock, and a password field that slides open under a network
that needs one. Uses nmcli. Same glass and effects as the Control Center."""
import re

from gi.repository import GLib, Gtk, GtkLayerShell, Pango

from common import Overlay, glass, icon_image, output, run
from controlcenter import bg, flat_button


def split(line):
    """nmcli -t output: fields split on ':' except escaped '\\:'."""
    return [f.replace("\\:", ":").replace("\\\\", "\\") for f in re.split(r"(?<!\\):", line)]


def signal_icon(strength):
    level = "excellent" if strength >= 75 else "good" if strength >= 50 else "ok" if strength >= 25 else "weak"
    return f"network-wireless-signal-{level}-symbolic"


def scan():
    wifi_on = output("nmcli radio wifi") == "enabled"
    nets = {}
    if wifi_on:
        for line in output("nmcli -t -f IN-USE,SSID,SIGNAL,SECURITY dev wifi list --rescan no", 6).splitlines():
            f = split(line)
            if len(f) < 4 or not f[1]:
                continue
            inuse, ssid, sig, sec = f[0] == "*", f[1], int(f[2] or 0), f[3]
            old = nets.get(ssid)
            if old is None or inuse or sig > old["signal"]:  # one row per name: the strongest access point
                nets[ssid] = {"ssid": ssid, "signal": sig, "secure": bool(sec and sec != "--"),
                              "active": inuse or bool(old and old["active"])}
    saved = {split(l)[0] for l in output("nmcli -t -f NAME,TYPE con show", 5).splitlines()
             if l.endswith(":802-11-wireless")}
    wired = [split(l) for l in output("nmcli -t -f DEVICE,TYPE,STATE,CONNECTION dev", 5).splitlines()]
    wired = [d for d in wired if len(d) >= 4 and d[1] == "ethernet" and d[2] == "connected"]
    ip = output("ip -4 -o addr show scope global | awk '{print $4}' | head -1")
    return {"wifi": wifi_on, "nets": sorted(nets.values(), key=lambda n: (not n["active"], -n["signal"])),
            "saved": saved, "wired": wired[0][3] if wired else None, "ip": ip.split("/")[0]}


class NetworkPanel(Overlay):
    def __init__(self, app):
        super().__init__(app, "macshell-network", halign=Gtk.Align.END,
                         margins=(36, 8, 0, 0), keyboard=GtkLayerShell.KeyboardMode.ON_DEMAND)
        self.glow, self.stagger, self.corner_radius = True, True, 26
        glass(self.panel, "cc-panel")
        self.panel.set_size_request(320, -1)
        self.panel.set_spacing(10)

        head = Gtk.Box(spacing=8)
        head.set_margin_start(6)
        head.set_margin_end(4)
        title = Gtk.Label(label="Wi-Fi", xalign=0)
        title.get_style_context().add_class("nc-title")
        head.pack_start(title, True, True, 0)
        self.switch = Gtk.Switch()
        self.switch.set_valign(Gtk.Align.CENTER)
        self.switch.get_style_context().add_class("nw-switch")
        self._switch_id = self.switch.connect("notify::active", self._toggle_wifi)
        head.pack_end(self.switch, False, False, 0)
        self.panel.pack_start(head, False, False, 0)

        self.current = glass(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2), "cc-tile")
        self.panel.pack_start(self.current, False, False, 0)
        self.others = glass(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2), "cc-tile")
        self.panel.pack_start(self.others, False, False, 0)

        more = flat_button("cc-seg", label="Network Settings…")
        more.connect("clicked", lambda *_: (self.close_panel(), run("~/.local/bin/macshell settings wifi")))
        self.panel.pack_start(more, False, False, 0)
        self.hover_targets = [self.current, self.others]
        self.state = None
        self._joining = None   # ssid whose password field is open
        self._busy = None      # ssid being connected to
        self._live = 0

    # ------------------------------------------------------------------ reading

    def on_show(self):
        self._joining = None
        if self.state:
            self._render(self.state)
        self.refresh()
        run("nmcli dev wifi rescan")  # fresh list a few seconds later
        if not self._live:
            self._live = GLib.timeout_add_seconds(3, self._tick)

    def _tick(self):
        if not self.get_visible():
            self._live = 0
            return False
        if self._joining is None:  # never rebuild under a half-typed password
            self.refresh()
        return True

    def refresh(self):
        bg(scan, self._render)
        return False

    # ------------------------------------------------------------------ building

    def _section(self, box, title):
        for c in box.get_children():
            c.destroy()
        if title:
            t = Gtk.Label(label=title, xalign=0)
            t.get_style_context().add_class("cc-sub")
            t.set_margin_start(6)
            box.pack_start(t, False, False, 2)

    def _row(self, box, net, active=False, sub=None):
        b = flat_button("cc-net")
        row = Gtk.Box(spacing=10)
        badge = Gtk.Box()
        for cls in ("nw-badge",) + (("on",) if active else ()):
            badge.get_style_context().add_class(cls)
        badge.set_center_widget(icon_image(signal_icon(net["signal"]) if net else "network-wired-symbolic", 14))
        badge.set_valign(Gtk.Align.CENTER)
        row.pack_start(badge, False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        text.set_valign(Gtk.Align.CENTER)
        name = Gtk.Label(label=net["ssid"] if net else "Ethernet", xalign=0, ellipsize=Pango.EllipsizeMode.END)
        name.get_style_context().add_class("nw-name")
        text.pack_start(name, False, False, 0)
        if sub:
            s = Gtk.Label(label=sub, xalign=0)
            s.get_style_context().add_class("cc-sub")
            text.pack_start(s, False, False, 0)
        row.pack_start(text, True, True, 0)
        if net and self._busy == net["ssid"]:
            spin = Gtk.Spinner()
            spin.start()
            row.pack_end(spin, False, False, 0)
        elif net and net["secure"]:
            row.pack_end(icon_image("system-lock-screen-symbolic", 12), False, False, 0)
        b.add(row)
        if net and not active:
            b.connect("clicked", lambda *_: self._clicked(net))
        box.pack_start(b, False, False, 0)
        return b

    def _render(self, st):
        self.state = st
        with self.switch.handler_block(self._switch_id):
            self.switch.set_active(st["wifi"])
        active = next((n for n in st["nets"] if n["active"]), None)
        if active and self._busy == active["ssid"]:
            self._busy = None

        self._section(self.current, None)
        if active:
            self._row(self.current, active, True, f"Connected · {st['ip']}" if st["ip"] else "Connected")
            dis = flat_button("cc-net", label="Disconnect")
            dis.get_child().set_xalign(0)
            dis.get_style_context().add_class("nw-link")
            dis.connect("clicked", lambda *_: self._run_then(f"nmcli con down id {GLib.shell_quote(active['ssid'])}"))
            self.current.pack_start(dis, False, False, 0)
        if st["wired"]:
            self._row(self.current, None, True, st["wired"])
        if not active and not st["wired"]:
            note = Gtk.Label(label="Wi-Fi is off" if not st["wifi"] else "Not connected", xalign=0)
            note.get_style_context().add_class("cc-sub")
            note.set_margin_start(6)
            self.current.pack_start(note, False, False, 4)

        self._section(self.others, "Other Networks")
        nets = [n for n in st["nets"] if not n["active"]]
        if not st["wifi"]:
            self.others.hide()
        else:
            for net in nets[:12]:
                sub = "Saved" if net["ssid"] in st["saved"] else None
                self._row(self.others, net, sub=sub)
                if self._joining == net["ssid"]:
                    self.others.pack_start(self._password_box(net), False, False, 0)
            if not nets:
                n = Gtk.Label(label="Scanning…", xalign=0)
                n.get_style_context().add_class("cc-sub")
                n.set_margin_start(6)
                self.others.pack_start(n, False, False, 4)
            self.others.show_all()
        self.current.show_all()
        return False

    def _password_box(self, net):
        rev = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN, transition_duration=180)
        box = Gtk.Box(spacing=6)
        box.set_margin_start(6)
        box.set_margin_end(6)
        box.set_margin_bottom(4)
        entry = Gtk.Entry(visibility=False, placeholder_text="Password")
        entry.get_style_context().add_class("nw-entry")
        join = flat_button("cc-seg", label="Join")
        join.get_style_context().add_class("active")

        def go(*_):
            pw = entry.get_text()
            if pw:
                self._connect(net, pw)
        entry.connect("activate", go)
        join.connect("clicked", go)
        box.pack_start(entry, True, True, 0)
        box.pack_start(join, False, False, 0)
        rev.add(box)
        rev.show_all()
        GLib.idle_add(lambda: (rev.set_reveal_child(True), entry.grab_focus()) and False)
        return rev

    # ------------------------------------------------------------------ actions

    def _clicked(self, net):
        if net["ssid"] in self.state["saved"] or not net["secure"]:
            self._connect(net)
        else:
            self._joining = None if self._joining == net["ssid"] else net["ssid"]
            self._render(self.state)

    def _connect(self, net, password=None):
        self._joining = None
        self._busy = net["ssid"]
        ssid = GLib.shell_quote(net["ssid"])
        if password is None and net["ssid"] in self.state["saved"]:
            cmd = f"nmcli con up id {ssid}"
        else:
            cmd = f"nmcli dev wifi connect {ssid}" + (f" password {GLib.shell_quote(password)}" if password else "")
        failed = f"notify-send -i network-wireless-offline 'Couldn’t join “{net['ssid'].replace(chr(39), '')}”' " \
                 "'Check the password and try again.'"
        self._render(self.state)
        self._run_then(f"{cmd} || {{ {failed}; }}", 300)

    def _run_then(self, cmd, delay=900):
        run(cmd)
        GLib.timeout_add(delay, self.refresh)
        GLib.timeout_add(4000, self.refresh)
        GLib.timeout_add(9000, lambda: (setattr(self, "_busy", None), self.refresh()) and False)

    def _toggle_wifi(self, sw, _pspec):
        on = sw.get_active()
        self._run_then(f"nmcli radio wifi {'on' if on else 'off'}", 1200)
        if on:
            GLib.timeout_add(2500, lambda: run("nmcli dev wifi rescan") or False)
