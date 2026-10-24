"""User preferences shared by System Settings and the session: load/save, sway include, services."""
import json
import os
import shutil
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
SETTINGS = os.path.join(HERE, "settings.json")
SWAY_INCLUDE = os.path.join(HOME, ".config", "sway", "macshell-settings.conf")
LOCK_BACKGROUND = os.path.join(HERE, "lockscreen.png")
WALLPAPERS = os.path.join(HERE, "wallpapers")
MACSHELL = os.path.join(HOME, ".local", "bin", "macshell")

DEFAULTS = {
    "wallpaper": os.path.join(WALLPAPERS, "tahoe-blue.svg"),
    "scale": 1.25,
    "keyboard_layout": "fr",
    "keyboard_variant": "latin9",
    "repeat_delay": 300,
    "repeat_rate": 40,
    "tap_to_click": True,
    "natural_scroll": True,
    "pointer_speed": 0.2,
    "trackpoint_speed": 0.3,
    "trackpoint_enabled": True,
    "trackpoint_focus": True,      # read by the trackpoint system service: the stick switches windows
    "trackpoint_focus_push": 50,   # how far to push before focus moves
    "lock_after_min": 5,          # 0 = never
    "screen_off_after_min": 10,   # 0 = never
    "night_shift": False,
    "night_shift_temp": 4000,
    "night_shift_from": "20:00",
    "night_shift_to": "07:00",
    "night_shift_mode": "custom",  # custom (From/To) | sun (sunset to sunrise) | always (no schedule)
    "clock_24h": True,
    "reduce_transparency": False,
    # Default Apps that macshell itself launches (desktop ids)
    "music_app": "tidal-hifi.desktop",   # Now Playing launcher; preferred player when several play
    "terminal": "foot.desktop",          # Super+Return and every "runs in a terminal" button
    # Appearance
    "accent": "blue",
    "icon_theme": "WhiteSur-dark",
    "cursor_theme": "WhiteSur-cursors",
    "cursor_size": 24,
    "font": "Inter 10",
    "mono_font": "JetBrains Mono 10",
    # Power
    "sleep_after_min": 0,                # 0 = never
    "lid_action": "sleep",               # sleep | lock (stay awake, lock) | nothing
    # Screenshots
    "screenshot_dir": "~/Pictures/Screenshots",
    "screenshot_clipboard": False,
    "screenshot_notify": True,
    # Sound
    "volume_feedback": True,             # the macOS "pop" after each volume key press
}

# macOS accent colours (dark-mode values); the shell's CSS is written with the blue one
ACCENTS = {"blue": "#0a84ff", "purple": "#bf5af2", "pink": "#ff375f", "red": "#ff453a", "orange": "#ff9f0a",
           "yellow": "#ffd60a", "green": "#30d158", "graphite": "#8e8e93"}


def accent_css(text, s=None):
    """CSS with the stock blues replaced by the chosen accent: #0a84ff / rgba(10, 132, 255, a) itself, and
    its lighter / darker shades (taskbar indicator #4cc2ff, hover #2a95ff, pressed #0070e0)."""
    import re
    hexv = ACCENTS.get((s or load()).get("accent"), ACCENTS["blue"])
    if hexv == ACCENTS["blue"]:
        return text
    base = [int(hexv[i:i + 2], 16) for i in (1, 3, 5)]

    def mix(to, t):  # blend the accent towards white (255) or black (0)
        return [round(c + (to - c) * t) for c in base]
    shades = [((10, 132, 255), base), ((76, 194, 255), mix(255, 0.3)), ((42, 149, 255), mix(255, 0.15)),
              ((0, 112, 224), mix(0, 0.13))]
    for (r, g, b), new in shades:
        text = re.sub("#%02x%02x%02x" % (r, g, b), "#%02x%02x%02x" % tuple(new), text, flags=re.I)
        text = re.sub(rf"rgba\(\s*{r},\s*{g},\s*{b},", "rgba(%d, %d, %d," % tuple(new), text)
    return text


# ----------------------------------------------------------------------------- default apps

APP_DIRS = [os.path.join(HOME, ".local", "share", "applications"), "/usr/local/share/applications",
            "/usr/share/applications", os.path.join(HOME, ".local", "share", "flatpak", "exports", "share", "applications"),
            "/var/lib/flatpak/exports/share/applications"]


def desktop_entry(app_id):
    """Key/values of a .desktop file's [Desktop Entry] section ({} if not found)."""
    path = app_id if app_id.startswith("/") else next(
        (os.path.join(d, app_id) for d in APP_DIRS if os.path.exists(os.path.join(d, app_id))), None)
    entry, section = {}, None
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line.startswith("["):
                    section = line
                elif section == "[Desktop Entry]" and "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    entry.setdefault(k.strip(), v.strip())
    except (OSError, TypeError):
        pass
    return entry


def desktop_argv(app_id):
    """The Exec line of a desktop entry as argv, field codes (%U, %f, ...) removed."""
    import shlex
    try:
        argv = shlex.split(desktop_entry(app_id).get("Exec", ""))
    except ValueError:
        return []
    return [a.replace("%%", "%") for a in argv if not (len(a) == 2 and a[0] == "%")]


def desktop_binary(app_id):
    """Process name an app runs as (for pgrep / matching players): Exec's program, flatpak-aware."""
    argv = desktop_argv(app_id)
    if not argv:
        return ""
    if os.path.basename(argv[0]) == "flatpak":
        ref = next((a for a in argv[2:] if not a.startswith("-")), "")
        return ref.rsplit(".", 1)[-1].lower()
    if os.path.basename(argv[0]) == "env":
        argv = [a for a in argv[1:] if "=" not in a] or argv
    return os.path.basename(argv[0])


# How each terminal is told "this window title, then run this command"
TERMINALS = {
    "foot": "foot -T {t} {c}", "footclient": "footclient -T {t} {c}", "kitty": "kitty -T {t} {c}",
    "alacritty": "alacritty -T {t} -e {c}", "wezterm": "wezterm start -- {c}", "xterm": "xterm -T {t} -e {c}",
    "gnome-terminal": "gnome-terminal --title={t} -- {c}", "kgx": "kgx --title={t} -e {c}",
    "ptyxis": "ptyxis --new-window -x {c}", "konsole": "konsole -p tabtitle={t} -e {c}",
    "xfce4-terminal": "xfce4-terminal -T {t} -x {c}", "tilix": "tilix -t {t} -e {c}",
    "terminator": "terminator -T {t} -x {c}", "lxterminal": "lxterminal -t {t} -e {c}",
}


def terminal_binary(s=None):
    b = desktop_binary((s or load()).get("terminal") or "foot.desktop")
    return b if b in TERMINALS and shutil.which(b) else "foot"


def in_terminal(title, command, s=None):
    """Shell command that runs `command` (itself a shell-ready string) in the chosen terminal."""
    from shlex import quote
    return TERMINALS[terminal_binary(s)].format(t=quote(title), c=command)


def autostart_entries():
    """Login Items: ~/.config/autostart/*.desktop as (path, entry dict, enabled)."""
    folder = os.path.join(HOME, ".config", "autostart")
    items = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return items
    for name in names:
        if name.endswith(".desktop"):
            path = os.path.join(folder, name)
            e = desktop_entry(path)
            enabled = e.get("Hidden", "false").lower() != "true" and \
                e.get("X-GNOME-Autostart-enabled", "true").lower() != "false"
            items.append((path, e, enabled))
    return items


def load():
    data = dict(DEFAULTS)
    try:
        with open(SETTINGS) as f:
            data.update(json.load(f))
    except (OSError, ValueError):
        pass
    return data


def save(data):
    tmp = SETTINGS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, SETTINGS)


def sway(cmd):
    return subprocess.run(["swaymsg", cmd], capture_output=True, text=True).returncode == 0


def _onoff(v):
    return "enabled" if v else "disabled"


def sway_include(s):
    """Sway config for everything System Settings controls (included from ~/.config/sway/config)."""
    return f"""# Generated by System Settings (macshell) - edit in the app, not here.
output * bg "{s['wallpaper']}" fill #1d1d1f
output eDP-1 scale {s['scale']}

input "type:keyboard" {{
    xkb_layout {s['keyboard_layout']}
    xkb_variant "{s['keyboard_variant']}"
    repeat_delay {int(s['repeat_delay'])}
    repeat_rate {int(s['repeat_rate'])}
}}

input "type:touchpad" {{
    tap {_onoff(s['tap_to_click'])}
    natural_scroll {_onoff(s['natural_scroll'])}
    dwt enabled
    click_method clickfinger
    accel_profile adaptive
    pointer_accel {s['pointer_speed']:.2f}
}}

input "2:10:TPPS/2_Elan_TrackPoint" {{
    events {_onoff(s['trackpoint_enabled'])}
    accel_profile adaptive
    pointer_accel {s['trackpoint_speed']:.2f}
}}

seat seat0 xcursor_theme {s['cursor_theme']} {int(s['cursor_size'])}
{chr(10).join("exec_always " + c for c in gsettings_commands(s))}
{lid_binding(s)}
"""


def gsettings_commands(s):
    from shlex import quote
    iface = "gsettings set org.gnome.desktop.interface "
    return [iface + "font-name " + quote(s["font"]), iface + "document-font-name " + quote(s["font"]),
            iface + "monospace-font-name " + quote(s["mono_font"]), iface + "icon-theme " + quote(s["icon_theme"]),
            iface + "cursor-theme " + quote(s["cursor_theme"]), iface + f"cursor-size {int(s['cursor_size'])}"]


def lid_binding(s):
    if s.get("lid_action") == "lock":
        return f"bindswitch --locked --reload lid:on exec {MACSHELL} lock -f"
    return "# lid: handled by logind (sleep)" if s.get("lid_action") != "nothing" else "# lid: ignored"


def write_sway_include(s):
    with open(SWAY_INCLUDE, "w") as f:
        f.write(sway_include(s))


def apply_live(s, keys):
    """Apply changed keys to the running session without a reload."""
    if "wallpaper" in keys:
        sway(f'output * bg "{s["wallpaper"]}" fill #1d1d1f')
    if "scale" in keys:
        sway(f"output eDP-1 scale {s['scale']}")
    if keys & {"keyboard_layout", "keyboard_variant", "repeat_delay", "repeat_rate"}:
        sway(f'input type:keyboard xkb_layout {s["keyboard_layout"]}')
        sway(f'input type:keyboard xkb_variant "{s["keyboard_variant"]}"')
        sway(f"input type:keyboard repeat_delay {int(s['repeat_delay'])}")
        sway(f"input type:keyboard repeat_rate {int(s['repeat_rate'])}")
    if "tap_to_click" in keys:
        sway(f"input type:touchpad tap {_onoff(s['tap_to_click'])}")
    if "natural_scroll" in keys:
        sway(f"input type:touchpad natural_scroll {_onoff(s['natural_scroll'])}")
    if "pointer_speed" in keys:
        sway(f"input type:touchpad pointer_accel {s['pointer_speed']:.2f}")
    if "trackpoint_enabled" in keys:
        sway(f'input "2:10:TPPS/2_Elan_TrackPoint" events {_onoff(s["trackpoint_enabled"])}')
    if "trackpoint_speed" in keys:
        sway(f'input "2:10:TPPS/2_Elan_TrackPoint" pointer_accel {s["trackpoint_speed"]:.2f}')
    if keys & {"lock_after_min", "screen_off_after_min", "sleep_after_min"}:
        restart_idle(s)
    if keys & {"cursor_theme", "cursor_size"}:
        sway(f"seat seat0 xcursor_theme {s['cursor_theme']} {int(s['cursor_size'])}")
    if keys & {"font", "mono_font", "icon_theme", "cursor_theme", "cursor_size"}:
        for c in gsettings_commands(s):
            subprocess.run(["sh", "-c", c])
    if "lid_action" in keys:
        if s["lid_action"] == "lock":
            sway(lid_binding(s))
        else:
            sway("unbindswitch lid:on")
        restart_lid_inhibitor(s)
    if keys & {"night_shift", "night_shift_temp", "night_shift_from", "night_shift_to", "night_shift_mode"}:
        restart_night_shift(s)


def _spawn_in_sway(cmd):
    """Start a long-running helper as a child of sway (so it outlives the settings app)."""
    sway("exec " + cmd)


def restart_idle(s):
    subprocess.run(["pkill", "-x", "swayidle"])
    parts = ["swayidle -w"]
    lock = f"'{MACSHELL} lock -f'"
    if s["lock_after_min"]:
        parts.append(f"timeout {int(s['lock_after_min']) * 60} {lock}")
    if s["screen_off_after_min"]:
        parts.append(f"timeout {int(s['screen_off_after_min']) * 60} 'swaymsg \"output * power off\"' "
                     f"resume 'swaymsg \"output * power on\"'")
    if s.get("sleep_after_min"):
        parts.append(f"timeout {int(s['sleep_after_min']) * 60} 'systemctl suspend'")
    parts.append(f"before-sleep {lock}")
    _spawn_in_sway(" ".join(parts))


LID_INHIBIT = "systemd-inhibit --what=handle-lid-switch --who=macshell"


def restart_lid_inhibitor(s):
    """Lid closed = sleep is logind's own default; for the other choices macshell holds a lid inhibitor."""
    subprocess.run(["pkill", "-f", "^" + LID_INHIBIT])
    if s.get("lid_action") in ("lock", "nothing"):
        _spawn_in_sway(LID_INHIBIT + " --why='Lid action chosen in System Settings' sleep infinity")


def start_login_items():
    """Login Items (System Settings › General): launch enabled ~/.config/autostart entries."""
    from shlex import quote
    for path, e, enabled in autostart_entries():
        argv = desktop_argv(path)
        if not enabled or not argv:
            continue
        try_exec = e.get("TryExec")
        if try_exec and not shutil.which(try_exec):
            continue
        if subprocess.run(["pgrep", "-x", desktop_binary(path)[:15]], capture_output=True).returncode == 0:
            continue  # already running (e.g. after `macshell session` ran twice)
        _spawn_in_sway(" ".join(quote(a) for a in argv))


def timezone_location():
    """(lat, lon) of the system timezone's reference city, from zone1970.tab (no network needed)."""
    import re
    try:
        zone = os.path.realpath("/etc/localtime").split("zoneinfo/", 1)[1]
        with open("/usr/share/zoneinfo/zone1970.tab") as f:
            for line in f:
                parts = line.split("\t")
                if len(parts) >= 3 and parts[2].strip() == zone:
                    m = re.match(r"([+-]\d+)([+-]\d+)", parts[1])
                    lat, lon = m.group(1), m.group(2)

                    def deg(v, d):  # ±DDMM[SS] / ±DDDMM[SS]
                        sign = -1 if v[0] == "-" else 1
                        v = v[1:]
                        return sign * (int(v[:d]) + int(v[d:d + 2]) / 60 + (int(v[d + 2:] or 0) / 3600))
                    return round(deg(lat, 2), 2), round(deg(lon, 3), 2)
    except (OSError, IndexError, AttributeError, ValueError):
        pass
    return None


def night_shift_summary(s):
    mode = s.get("night_shift_mode", "custom")
    if mode == "always":
        return "On"
    if mode == "sun":
        return "Sunset to Sunrise"
    return f"{s['night_shift_from']}–{s['night_shift_to']}"


def restart_night_shift(s):
    subprocess.run(["pkill", "-x", "wlsunset"])
    if not (s["night_shift"] and shutil.which("wlsunset")):
        return
    temp = int(s["night_shift_temp"])
    mode = s.get("night_shift_mode", "custom")
    loc = timezone_location() if mode == "sun" else None
    if mode == "always":
        # no schedule: day and night are (all but) the same warm temperature
        _spawn_in_sway(f"wlsunset -t {temp} -T {temp + 1} -s 20:00 -S 07:00")
    elif loc:
        _spawn_in_sway(f"wlsunset -t {temp} -T 6500 -l {loc[0]} -L {loc[1]}")
    else:
        _spawn_in_sway(f"wlsunset -t {temp} -T 6500 "
                       f"-s {s['night_shift_from']} -S {s['night_shift_to']} -d 1800")


def render_lock_background(wallpaper):
    """Blurred, slightly darkened copy of the wallpaper for the lock screen."""
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
    import cairo
    pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(wallpaper, 1920, 1200, False) \
        if wallpaper.endswith(".svg") else GdkPixbuf.Pixbuf.new_from_file(wallpaper)
    if (pb.get_width(), pb.get_height()) != (1920, 1200):
        # cover-crop to the panel's aspect ratio
        w, h = pb.get_width(), pb.get_height()
        scale = max(1920 / w, 1200 / h)
        pb = pb.scale_simple(int(w * scale) + 1, int(h * scale) + 1, GdkPixbuf.InterpType.BILINEAR)
        pb = pb.new_subpixbuf((pb.get_width() - 1920) // 2, (pb.get_height() - 1200) // 2, 1920, 1200)
    for w, h in ((120, 75), (480, 300)):
        pb = pb.scale_simple(w, h, GdkPixbuf.InterpType.BILINEAR).scale_simple(1920, 1200, GdkPixbuf.InterpType.BILINEAR)
    tmp = LOCK_BACKGROUND + ".tmp.png"
    pb.savev(tmp, "png", [], [])
    surface = cairo.ImageSurface.create_from_png(tmp)
    cr = cairo.Context(surface)
    cr.set_source_rgba(0, 0, 0, 0.25)
    cr.paint()
    surface.write_to_png(tmp)
    os.replace(tmp, LOCK_BACKGROUND)


BAT = "/sys/class/power_supply/BAT0"


def set_charge_limit(end):
    """Stop charging at `end` %, resume below end-5. Raises OSError (e.g. thresholds not writable)."""
    end = int(end)
    start = max(end - 5, 40)
    with open(os.path.join(BAT, "charge_control_end_threshold")) as f:
        current = int(f.read().strip() or 0)
    # the kernel rejects start >= end, so raise the end first / lower the start first
    order = [("start", start), ("end", end)]
    if end > current:
        order.reverse()
    for name, val in order:
        with open(os.path.join(BAT, f"charge_control_{name}_threshold"), "w") as f:
            f.write(str(val))


def start_session_helpers():
    """Background helpers started once per login, each only if installed."""
    if "charge_limit" in load():  # the boot service resets the thresholds to 75/80
        try:
            set_charge_limit(load()["charge_limit"])
        except (OSError, ValueError):
            pass
    candidates = [
        ("/usr/libexec/polkit-mate-authentication-agent-1", "/usr/libexec/polkit-mate-authentication-agent-1"),
        ("/usr/lib/x86_64-linux-gnu/polkit-mate/polkit-mate-authentication-agent-1",
         "/usr/lib/x86_64-linux-gnu/polkit-mate/polkit-mate-authentication-agent-1"),
        ("udiskie", "udiskie --automount --notify --no-tray"),
        ("cliphist", "wl-paste --watch cliphist -max-items 200 store"),
    ]
    seen_polkit = False
    for probe, cmd in candidates:
        if "polkit" in probe:
            if seen_polkit or not os.path.exists(probe):
                continue
            seen_polkit = True
        elif not shutil.which(probe):
            continue
        if subprocess.run(["pgrep", "-f", cmd.split()[0] if "polkit" in cmd else cmd],
                          capture_output=True).returncode == 0:
            continue
        _spawn_in_sway(cmd)
    s = load()
    restart_idle(s)
    restart_night_shift(s)
    restart_lid_inhibitor(s)
    start_login_items()
