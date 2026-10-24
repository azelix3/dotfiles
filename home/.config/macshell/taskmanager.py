#!/usr/bin/env python3
"""Task Manager for the macOS-style sway desktop: a Processes tab (sortable list, search, End Task /
Force Quit) and a Performance tab (CPU, memory, disk, network, GPU and battery with live graphs).
Everything is read straight from /proc and /sys, once a second.

    taskmanager.py [processes|performance]    open (or focus) Task Manager on that tab
"""
import glob
import math
import os
import pwd
import re
import signal
import subprocess
import sys
import time
from collections import deque

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")  # battery.py imports it (never used for this window)
from gi.repository import Gdk, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import battery  # noqa: E402  (24 h charts + battery stats, shared with the menu-bar panel)

APP_ID = "dev.macshell.TaskManager"
HISTORY = 60                       # seconds on the graphs
TICK = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")
NCPU = os.cpu_count() or 1

COLOURS = {"cpu": (0.04, 0.52, 1.0), "mem": (0.75, 0.35, 0.95), "disk": (0.19, 0.82, 0.35),
           "net": (1.0, 0.62, 0.04), "gpu": (0.25, 0.78, 0.88), "bat": (1.0, 0.84, 0.04)}

CSS = b"""
.tm-toolbar { padding: 8px 12px; border-bottom: 1px solid rgba(255, 255, 255, 0.07); }
.tm-toolbar stackswitcher button { padding: 3px 18px; min-height: 24px; }
.tm-search { border-radius: 8px; min-height: 26px; }
.tm-status { padding: 5px 14px; font-size: 11.5px; border-top: 1px solid rgba(255, 255, 255, 0.07); }
.tm-status label { opacity: 0.7; }
.tm-end { border-radius: 99px; padding: 2px 14px; }
.tm-list { background-color: transparent; }
.tm-list treeview.view { background-color: transparent; }
.tm-list treeview.view:selected { background-color: #0a84ff; color: #ffffff; }
.tm-list treeview.view header button { padding: 4px 8px; font-size: 11.5px; font-weight: 600;
    background: none; border: none; border-bottom: 1px solid rgba(255, 255, 255, 0.08); box-shadow: none; }
.tm-side { background-color: rgba(255, 255, 255, 0.035); border-right: 1px solid rgba(255, 255, 255, 0.07); }
.tm-side list, .tm-side row { background: transparent; }
.tm-side row { padding: 6px 8px; margin: 2px 8px; border-radius: 8px; }
.tm-side row:selected { background-color: rgba(10, 132, 255, 0.55); }
.tm-side-title { font-weight: 600; font-size: 13px; }
.tm-side-sub { font-size: 11px; opacity: 0.65; }
.tm-title { font-size: 24px; font-weight: 700; }
.tm-model { font-size: 13px; opacity: 0.7; }
.tm-axis { font-size: 10.5px; opacity: 0.5; }
.tm-key { font-size: 11px; opacity: 0.6; }
.tm-value { font-size: 17px; font-weight: 600; }
.tm-pair-key { font-size: 11.5px; opacity: 0.6; }
.tm-pair-value { font-size: 11.5px; }
.tm-tile { background-color: rgba(255, 255, 255, 0.05); border: 1px solid rgba(255, 255, 255, 0.07);
    border-radius: 10px; padding: 10px 12px; }
.tm-tile-title { font-weight: 600; font-size: 13px; }
.tm-sub { font-size: 12.5px; opacity: 0.7; }
.bat-legend { font-size: 11px; opacity: 0.7; }
"""


# --------------------------------------------------------------------------- helpers

def read(path, default=""):
    try:
        with open(path, errors="replace") as f:
            return f.read()
    except OSError:
        return default


def read_int(path, default=None):
    try:
        return int(read(path).strip())
    except ValueError:
        return default


def size(n, rate=False):
    """1536 -> '1.5 KB' (rate=True: per second)."""
    units = ["B", "KB", "MB", "GB", "TB"]
    n = float(n)
    i = 0
    while n >= 1000 and i < len(units) - 1:
        n /= 1024
        i += 1
    text = f"{n:.0f} {units[i]}" if i == 0 or n >= 100 else f"{n:.1f} {units[i]}"
    return text + ("/s" if rate else "")


def bits(n):
    """Bytes/s as network speed: '12.3 Mbps'."""
    b = n * 8
    for unit in ("bps", "Kbps", "Mbps", "Gbps"):
        if b < 1000:
            return f"{b:.0f} {unit}" if b >= 100 or unit == "bps" else f"{b:.1f} {unit}"
        b /= 1000
    return f"{b:.1f} Tbps"


def duration(sec):
    sec = int(sec)
    d, sec = divmod(sec, 86400)
    h, sec = divmod(sec, 3600)
    m, s = divmod(sec, 60)
    return f"{d}:{h:02d}:{m:02d}:{s:02d}" if d else f"{h}:{m:02d}:{s:02d}"


def hwmon(name):
    for d in glob.glob("/sys/class/hwmon/hwmon*"):
        if read(d + "/name").strip() == name:
            return d
    return None


def temp(name):
    d = hwmon(name)
    v = read_int(d + "/temp1_input") if d else None
    return v / 1000 if v is not None else None


def lbl(text="", cls=None, xalign=0):
    w = Gtk.Label(label=text, xalign=xalign)
    for c in (cls or "").split():
        w.get_style_context().add_class(c)
    return w


# --------------------------------------------------------------------------- system sampling

class System:
    """System-wide counters, sampled once a second; keeps HISTORY values per graph."""

    def __init__(self):
        self.hist = {k: deque([0.0] * HISTORY, maxlen=HISTORY) for k in
                     ("cpu", "mem", "disk", "net_rx", "net_tx", "gpu", "bat")}
        self.cores = []
        self.now = {}
        self._cpu_prev = None
        self._disk_prev = None
        self._net_prev = None
        self.cpu_model = re.search(r"model name\s*:\s*(.+)", read("/proc/cpuinfo"))
        self.cpu_model = self.cpu_model.group(1).strip() if self.cpu_model else "CPU"
        self.disk = self._root_disk()
        self.disk_model = read(f"/sys/block/{self.disk}/device/model").strip() or self.disk
        self.gpu = self._gpu_dir()
        self.battery = next(iter(glob.glob("/sys/class/power_supply/BAT*")), None)
        self.sample()

    @staticmethod
    def _root_disk():
        """Whole-disk name (e.g. nvme0n1) holding /."""
        try:
            dev = os.stat("/").st_dev
            part = os.path.realpath(f"/sys/dev/block/{os.major(dev)}:{os.minor(dev)}")
            if os.path.exists(part + "/partition"):
                part = os.path.dirname(part)
            name = os.path.basename(part)
            if name.startswith("dm-"):  # LUKS / LVM: follow to the physical disk
                slaves = os.listdir(part + "/slaves")
                if slaves:
                    p = os.path.realpath(f"/sys/class/block/{slaves[0]}")
                    name = os.path.basename(os.path.dirname(p) if os.path.exists(p + "/partition") else p)
            return name
        except OSError:
            return next((d for d in os.listdir("/sys/block") if not d.startswith(("loop", "zram", "ram"))), "sda")

    @staticmethod
    def _gpu_dir():
        for card in sorted(glob.glob("/sys/class/drm/card[0-9]")):
            if os.path.exists(card + "/device/gpu_busy_percent"):
                return card + "/device"
        return None

    def gpu_name(self):
        vendor = read(self.gpu + "/vendor").strip() if self.gpu else ""
        return {"0x1002": "AMD Radeon Graphics", "0x8086": "Intel Graphics",
                "0x10de": "NVIDIA GPU"}.get(vendor, "GPU")

    def sample(self):
        n = {}
        # CPU
        lines = read("/proc/stat").splitlines()
        rows = [list(map(int, l.split()[1:])) for l in lines if l.startswith("cpu")]
        stamp = [(sum(r), r[3] + r[4]) for r in rows]  # (total, idle + iowait)
        if self._cpu_prev and len(self._cpu_prev) == len(stamp):
            usage = []
            for (t, i), (pt, pi) in zip(stamp, self._cpu_prev):
                dt = t - pt
                usage.append(100 * (1 - (i - pi) / dt) if dt > 0 else 0)
            n["cpu"], self.cores = usage[0], usage[1:]
        else:
            n["cpu"] = 0.0
            self.cores = [0.0] * (len(stamp) - 1)
        self._cpu_prev = stamp
        freqs = [read_int(f) for f in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq")]
        freqs = [f for f in freqs if f]
        n["freq"] = sum(freqs) / len(freqs) / 1e6 if freqs else None
        n["cpu_temp"] = temp("k10temp") or temp("coretemp") or temp("acpitz")
        n["uptime"] = float(read("/proc/uptime", "0").split()[0])

        # memory
        mem = {}
        for line in read("/proc/meminfo").splitlines():
            k, _, v = line.partition(":")
            mem[k] = int(v.split()[0]) * 1024
        total, avail = mem.get("MemTotal", 1), mem.get("MemAvailable", 0)
        n.update(mem_total=total, mem_used=total - avail, mem_avail=avail,
                 mem_cached=mem.get("Cached", 0) + mem.get("SReclaimable", 0) - mem.get("Shmem", 0),
                 mem_buffers=mem.get("Buffers", 0), mem_committed=mem.get("Committed_AS", 0),
                 swap_total=mem.get("SwapTotal", 0), swap_used=mem.get("SwapTotal", 0) - mem.get("SwapFree", 0))
        n["mem"] = 100 * (total - avail) / total

        # disk
        now = time.monotonic()
        f = read(f"/sys/block/{self.disk}/stat").split()
        if len(f) >= 10:
            cur = (now, int(f[2]) * 512, int(f[6]) * 512, int(f[9]))  # read B, written B, busy ms
            if self._disk_prev:
                dt = cur[0] - self._disk_prev[0]
                n["disk_read"] = (cur[1] - self._disk_prev[1]) / dt
                n["disk_write"] = (cur[2] - self._disk_prev[2]) / dt
                n["disk"] = min(100.0, (cur[3] - self._disk_prev[3]) / (dt * 10))
            self._disk_prev = cur
        n.setdefault("disk", 0.0)
        n.setdefault("disk_read", 0.0)
        n.setdefault("disk_write", 0.0)
        try:
            st = os.statvfs("/")
            n["disk_total"], n["disk_free"] = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
        except OSError:
            n["disk_total"] = n["disk_free"] = 0
        n["disk_temp"] = temp("nvme")

        # network (the interface carrying the default route)
        iface = None
        for line in read("/proc/net/route").splitlines()[1:]:
            p = line.split()
            if len(p) > 2 and p[1] == "00000000":
                iface = p[0]
                break
        n["iface"] = iface
        rx = tx = 0
        for line in read("/proc/net/dev").splitlines()[2:]:
            name, _, data = line.partition(":")
            if name.strip() == iface:
                d = data.split()
                rx, tx = int(d[0]), int(d[8])
        if self._net_prev and self._net_prev[1] == iface:
            dt = now - self._net_prev[0]
            n["net_rx"] = max(0, rx - self._net_prev[2]) / dt
            n["net_tx"] = max(0, tx - self._net_prev[3]) / dt
        else:
            n["net_rx"] = n["net_tx"] = 0.0
        n["net_rx_total"], n["net_tx_total"] = rx, tx
        self._net_prev = (now, iface, rx, tx)

        # GPU
        if self.gpu:
            n["gpu"] = float(read_int(self.gpu + "/gpu_busy_percent", 0))
            n["vram_used"] = read_int(self.gpu + "/mem_info_vram_used", 0)
            n["vram_total"] = read_int(self.gpu + "/mem_info_vram_total", 0)
            n["gtt_used"] = read_int(self.gpu + "/mem_info_gtt_used", 0)
            n["gpu_temp"] = temp("amdgpu")
        else:
            n["gpu"] = 0.0

        # battery
        if self.battery:
            b = self.battery
            n["bat"] = float(read_int(b + "/capacity", 0))
            n["bat_status"] = read(b + "/status").strip()
            power = read_int(b + "/power_now")
            if power is None:
                cur, volt = read_int(b + "/current_now"), read_int(b + "/voltage_now")
                power = cur * volt / 1e6 if cur and volt else None
            n["bat_power"] = power / 1e6 if power else None
            full, design = read_int(b + "/energy_full"), read_int(b + "/energy_full_design")
            n["bat_health"] = 100 * full / design if full and design else None
            n["bat_cycles"] = read_int(b + "/cycle_count")
        else:
            n["bat"] = 0.0

        self.now = n
        for k in self.hist:
            self.hist[k].append(n.get(k, 0.0) or 0.0)


# --------------------------------------------------------------------------- processes

class Processes:
    """Per-process CPU / memory from /proc; cpu % is of the whole machine (all cores = 100 %)."""

    def __init__(self):
        self._prev = {}       # pid -> (cpu ticks, monotonic)
        self._users = {}
        self._apps = self._app_index()
        self.count = self.threads = 0

    @staticmethod
    def _app_index():
        """Executable name -> (display name, icon) from the installed .desktop files."""
        apps = {}
        for info in Gio.AppInfo.get_all():
            exe = info.get_executable()
            if not exe:
                continue
            base = os.path.basename(exe)
            if base in ("env", "sh", "bash", "flatpak", "python3", "python") or base in apps:
                continue
            apps[base] = (info.get_display_name(), info.get_icon())
        return apps

    def user(self, uid):
        if uid not in self._users:
            try:
                self._users[uid] = pwd.getpwuid(uid).pw_name
            except KeyError:
                self._users[uid] = str(uid)
        return self._users[uid]

    def scan(self):
        now = time.monotonic()
        out = {}
        threads = 0
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            pid = int(d)
            try:
                stat = read(f"/proc/{d}/stat")
                if not stat:
                    continue
                comm = stat[stat.index("(") + 1:stat.rindex(")")]
                f = stat[stat.rindex(")") + 2:].split()
                ticks = int(f[11]) + int(f[12])
                nthreads, rss = int(f[17]), int(f[21]) * PAGE
                uid = os.stat(f"/proc/{d}").st_uid
            except (OSError, ValueError, IndexError):
                continue
            if f[0] == "Z" or (rss == 0 and int(f[1]) == 2) or pid == 2:  # zombies, kernel threads
                continue
            threads += nthreads
            prev = self._prev.get(pid)
            cpu = 0.0
            if prev:
                dt = now - prev[1]
                if dt > 0:
                    cpu = max(0.0, 100 * (ticks - prev[0]) / TICK / dt / NCPU)
            self._prev[pid] = (ticks, now)
            cmdline = read(f"/proc/{d}/cmdline").replace("\0", " ").strip()
            exe = os.path.basename(cmdline.split(" ")[0]) if cmdline else comm
            name, icon = self._apps.get(exe) or self._apps.get(comm) or (None, None)
            if not name and comm.startswith(("python", "node", "perl", "ruby")):
                # interpreters: show the script ("taskmanager.py"), not "python3" ten times
                args = [a for a in cmdline.split(" ")[1:] if a and not a.startswith("-")]
                if args:
                    name = os.path.basename(args[0])
            out[pid] = {"pid": pid, "name": comm if not name else name, "comm": comm, "cmd": cmdline or f"[{comm}]",
                        "icon": icon, "user": self.user(uid), "uid": uid, "cpu": cpu, "mem": rss,
                        "threads": nthreads}
        for pid in list(self._prev):
            if pid not in out:
                del self._prev[pid]
        self.count, self.threads = len(out), threads
        return out


# --------------------------------------------------------------------------- graphs

def rounded_rect(cr, x, y, w, h, r):
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


class Graph(Gtk.DrawingArea):
    """Line + soft fill of one or two series over the last HISTORY seconds.
    top=None scales to the data (network); dashed series are drawn as lines only."""

    def __init__(self, series, colour, top=100.0, grid=True, height=60):
        super().__init__()
        self.series, self.colour, self.top, self.grid = series, colour, top, grid
        self.set_size_request(-1, height)
        self.connect("draw", self._draw)

    def scale_top(self):
        if self.top:
            return self.top
        peak = max((max(s()) for s, _ in self.series), default=0)
        top = 1024
        while top < peak * 1.1:
            top *= 2
        return top

    def _draw(self, _w, cr):
        w, h = self.get_allocated_width(), self.get_allocated_height()
        r, g, b = self.colour
        rounded_rect(cr, 0.5, 0.5, w - 1, h - 1, 6 if self.grid else 4)
        cr.set_source_rgba(r, g, b, 0.05)
        cr.fill_preserve()
        cr.set_source_rgba(r, g, b, 0.45)
        cr.set_line_width(1)
        cr.stroke()
        cr.save()
        rounded_rect(cr, 1, 1, w - 2, h - 2, 6 if self.grid else 4)
        cr.clip()
        if self.grid:
            cr.set_source_rgba(r, g, b, 0.13)
            for i in range(1, 10):
                x = round(w * i / 10) + 0.5
                cr.move_to(x, 0)
                cr.line_to(x, h)
            for i in range(1, 4):
                y = round(h * i / 4) + 0.5
                cr.move_to(0, y)
                cr.line_to(w, y)
            cr.stroke()
        top = self.scale_top()
        for values_fn, dashed in self.series:
            values = list(values_fn())
            step = w / (len(values) - 1)
            pts = [(i * step, h - 1 - (h - 3) * min(1.0, v / top)) for i, v in enumerate(values)]
            cr.move_to(*pts[0])
            for p in pts[1:]:
                cr.line_to(*p)
            if dashed:
                cr.set_dash([4, 3])
                cr.set_source_rgba(r, g, b, 0.9)
                cr.set_line_width(1.3)
                cr.stroke()
                cr.set_dash([])
                continue
            path = cr.copy_path()
            cr.line_to(w, h)
            cr.line_to(0, h)
            cr.close_path()
            cr.set_source_rgba(r, g, b, 0.22)
            cr.fill()
            cr.append_path(path)
            cr.set_source_rgba(r, g, b, 1)
            cr.set_line_width(1.5)
            cr.set_line_join(1)
            cr.stroke()
        cr.restore()
        return False


# --------------------------------------------------------------------------- Processes tab

COL_ICON, COL_NAME, COL_PID, COL_USER, COL_CPU, COL_CPU_T, COL_MEM, COL_MEM_T, COL_THR, COL_CMD = range(10)


class ProcessesTab(Gtk.Box):
    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.store = Gtk.ListStore(Gio.Icon, str, int, str, float, str, GObject.TYPE_INT64, str, int, str)
        self.rows = {}  # pid -> TreeIter (ListStore iters stay valid)
        self.filter = self.store.filter_new()
        self.filter.set_visible_func(self._visible)
        self.sorted = Gtk.TreeModelSort(model=self.filter)
        self.sorted.set_sort_column_id(COL_CPU, Gtk.SortType.DESCENDING)

        self.view = Gtk.TreeView(model=self.sorted)
        self.view.set_enable_search(False)
        self.view.set_tooltip_column(COL_CMD)
        self.view.connect("button-press-event", self._on_button)
        self.view.connect("key-press-event", self._on_key)
        self.view.get_selection().connect("changed", lambda *_: self._sync_buttons())

        name = Gtk.TreeViewColumn("Name")
        icon = Gtk.CellRendererPixbuf()
        icon.set_property("stock-size", Gtk.IconSize.MENU)
        icon.set_padding(4, 3)
        name.pack_start(icon, False)
        name.add_attribute(icon, "gicon", COL_ICON)
        text = Gtk.CellRendererText()
        text.set_property("ellipsize", Pango.EllipsizeMode.END)
        name.pack_start(text, True)
        name.add_attribute(text, "text", COL_NAME)
        name.set_expand(True)
        name.set_resizable(True)
        name.set_min_width(220)
        name.set_sort_column_id(COL_NAME)
        self.view.append_column(name)
        for title, col, sort, width in (("% CPU", COL_CPU_T, COL_CPU, 80), ("Memory", COL_MEM_T, COL_MEM, 95),
                                        ("Threads", COL_THR, COL_THR, 70), ("PID", COL_PID, COL_PID, 70),
                                        ("User", COL_USER, COL_USER, 90)):
            r = Gtk.CellRendererText(xalign=1.0 if col != COL_USER else 0.0)
            r.set_padding(8, 0)
            c = Gtk.TreeViewColumn(title, r, text=col)
            c.set_sort_column_id(sort)
            c.set_min_width(width)
            c.set_alignment(1.0 if col != COL_USER else 0.0)
            c.set_resizable(True)
            self.view.append_column(c)

        scroller = Gtk.ScrolledWindow()
        scroller.get_style_context().add_class("tm-list")
        scroller.add(self.view)
        self.pack_start(scroller, True, True, 0)

    # -- data

    def update(self, procs):
        for pid in [p for p in self.rows if p not in procs]:
            self.store.remove(self.rows.pop(pid))
        for pid, p in procs.items():
            it = self.rows.get(pid)
            icon = p["icon"] or self._icon(p["comm"])
            cpu_t = f"{p['cpu']:.1f}"
            mem_t = size(p["mem"])
            if it is None:
                self.rows[pid] = self.store.append([icon, p["name"], pid, p["user"], p["cpu"], cpu_t,
                                                    p["mem"], mem_t, p["threads"], p["cmd"]])
            else:
                # only touch changed cells: fewer re-sorts and redraws
                if self.store[it][COL_CPU_T] != cpu_t:
                    self.store.set(it, [COL_CPU, COL_CPU_T], [p["cpu"], cpu_t])
                if self.store[it][COL_MEM_T] != mem_t:
                    self.store.set(it, [COL_MEM, COL_MEM_T], [p["mem"], mem_t])
                if self.store[it][COL_THR] != p["threads"]:
                    self.store.set_value(it, COL_THR, p["threads"])
        self._sync_buttons()

    def _icon(self, comm):
        """Theme icon named like the process, else a generic program icon (cached per name)."""
        cache = self.__dict__.setdefault("_icons", {})
        if comm not in cache:
            theme = Gtk.IconTheme.get_default()
            name = next((n for n in (comm.lower(), comm.lower().split("-")[0]) if theme.has_icon(n)),
                        "application-x-executable")
            cache[comm] = Gio.ThemedIcon.new(name)
        return cache[comm]

    def _visible(self, model, it, _data):
        q = self.win.search.get_text().strip().lower()
        if not q:
            return True
        row = model[it]
        return q in (row[COL_NAME] or "").lower() or q in (row[COL_CMD] or "").lower() or q == str(row[COL_PID])

    def refilter(self):
        self.filter.refilter()

    # -- actions

    def selected(self):
        model, it = self.view.get_selection().get_selected()
        return (model[it][COL_PID], model[it][COL_NAME]) if it else (None, None)

    def _sync_buttons(self):
        pid, _ = self.selected()
        self.win.end_btn.set_sensitive(pid is not None)

    def end(self, force=False):
        pid, name = self.selected()
        if pid is None:
            return
        sig = signal.SIGKILL if force else signal.SIGTERM
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass
        except PermissionError:
            # someone else's process (root, ...): ask polkit
            subprocess.Popen(["pkexec", "kill", f"-{int(sig)}", str(pid)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _on_key(self, _w, ev):
        if ev.keyval == Gdk.KEY_Delete:
            self.end(force=bool(ev.state & Gdk.ModifierType.SHIFT_MASK))
            return True
        return False

    def _on_button(self, view, ev):
        if ev.button != 3:
            return False
        hit = view.get_path_at_pos(int(ev.x), int(ev.y))
        if not hit:
            return True
        view.get_selection().select_path(hit[0])
        pid, name = self.selected()
        menu = Gtk.Menu()
        for label, fn in (("End Task", lambda: self.end()), ("Force Quit", lambda: self.end(force=True)),
                          (None, None), ("Copy PID", lambda: self._copy(str(pid))),
                          ("Copy Command Line", lambda: self._copy(self._cmd(pid)))):
            if label is None:
                menu.append(Gtk.SeparatorMenuItem())
                continue
            item = Gtk.MenuItem(label=label)
            item.connect("activate", lambda _i, f=fn: f())
            menu.append(item)
        menu.show_all()
        menu.popup_at_pointer(ev)
        return True

    def _cmd(self, pid):
        it = self.rows.get(pid)
        return self.store[it][COL_CMD] if it else ""

    @staticmethod
    def _copy(text):
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(text, -1)


# --------------------------------------------------------------------------- Performance tab

class PerfPage:
    """One resource: sidebar row (title, summary, mini graph) and its detail page."""

    def __init__(self, key, title, model, series, top=100.0, axis_top="100%"):
        self.key, self.title = key, title
        colour = COLOURS[key]
        # sidebar row
        self.row = Gtk.ListBoxRow()
        box = Gtk.Box(spacing=10)
        self.mini = Graph(series, colour, top=top, grid=False, height=38)
        self.mini.set_size_request(64, 38)
        box.pack_start(self.mini, False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        text.set_valign(Gtk.Align.CENTER)
        text.pack_start(lbl(title, "tm-side-title"), False, False, 0)
        self.summary = lbl("", "tm-side-sub")
        self.summary.set_ellipsize(Pango.EllipsizeMode.END)
        self.summary.set_max_width_chars(18)
        text.pack_start(self.summary, False, False, 0)
        box.pack_start(text, True, True, 0)
        self.row.add(box)
        self.row.page = self

        # detail page
        self.page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.page.set_border_width(22)
        head = Gtk.Box()
        head.pack_start(lbl(title, "tm-title"), False, False, 0)
        self.model = lbl(model, "tm-model", xalign=1)
        self.model.set_ellipsize(Pango.EllipsizeMode.START)
        self.model.set_valign(Gtk.Align.END)
        head.pack_end(self.model, True, True, 0)
        self.page.pack_start(head, False, False, 0)
        axis = Gtk.Box()
        self.axis_label = lbl("% Utilisation" if top else "Throughput", "tm-axis")
        axis.pack_start(self.axis_label, False, False, 0)
        self.axis_top = lbl(axis_top, "tm-axis", xalign=1)
        axis.pack_end(self.axis_top, False, False, 0)
        self.page.pack_start(axis, False, False, 0)
        self.graph = Graph(series, colour, top=top, height=240)
        self.graph.set_vexpand(True)
        self.page.pack_start(self.graph, True, True, 0)
        foot = Gtk.Box()
        foot.pack_start(lbl(f"{HISTORY} seconds", "tm-axis"), False, False, 0)
        foot.pack_end(lbl("0", "tm-axis"), False, False, 0)
        self.page.pack_start(foot, False, False, 0)
        self.graph_block = [axis, self.graph, foot]

        self.stats = stats = Gtk.Box(spacing=40)
        self.rows_per_column = 6
        stats.set_margin_top(12)
        self.values = Gtk.Grid(column_spacing=28, row_spacing=10)
        stats.pack_start(self.values, False, False, 0)
        self.pairs = Gtk.Grid(column_spacing=14, row_spacing=3)
        self.pairs.set_valign(Gtk.Align.START)
        stats.pack_start(self.pairs, False, False, 0)
        self.page.pack_start(stats, False, False, 0)
        self._value_labels, self._pair_labels = {}, {}

    def set_values(self, big, small):
        """big: [(key, value)] shown large (3 per row); small: [(key, value)] as key / value lists,
        rows_per_column rows per column pair."""
        for i, (k, v) in enumerate(big):
            if k not in self._value_labels:
                cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
                cell.pack_start(lbl(k, "tm-key"), False, False, 0)
                val = lbl("", "tm-value")
                cell.pack_start(val, False, False, 0)
                self.values.attach(cell, i % 3, i // 3, 1, 1)
                cell.show_all()
                self._value_labels[k] = val
            self._value_labels[k].set_text(v)
        for i, (k, v) in enumerate(small):
            if k not in self._pair_labels:
                key = lbl(k, "tm-pair-key")
                val = lbl("", "tm-pair-value")
                col = i // self.rows_per_column * 2
                if col:
                    key.set_margin_start(24)
                self.pairs.attach(key, col, i % self.rows_per_column, 1, 1)
                self.pairs.attach(val, col + 1, i % self.rows_per_column, 1, 1)
                key.show()
                val.show()
                self._pair_labels[k] = val
            self._pair_labels[k].set_text(v)

    def redraw(self, visible):
        self.mini.queue_draw()
        if visible:
            self.graph.queue_draw()


class BatteryPage(PerfPage):
    """Battery: like the menu-bar battery panel: status / time left, 24 h level and power charts
    (UPower's history) and health stats, instead of the generic 60 s graph."""

    def __init__(self, series):
        snap = battery.snapshot()
        super().__init__("bat", "Battery", snap["model"], series)
        for w in self.graph_block:
            self.page.remove(w)
        self.status = lbl("", "tm-sub")
        self.page.pack_start(self.status, False, False, 0)
        self.page.reorder_child(self.status, 1)
        self.level, self.level_tile = self._chart("Battery Level", "area")
        legend = Gtk.Box(spacing=12)
        for col, name in ((battery.GREEN, "Charging"), (battery.WHITE, "Not charging")):
            dot = Gtk.DrawingArea()
            dot.set_size_request(8, 8)
            dot.set_valign(Gtk.Align.CENTER)
            dot.connect("draw", lambda _w, cr, c=col: (cr.arc(4, 4, 4, 0, 2 * math.pi), cr.set_source_rgb(*c),
                                                      cr.fill()) and False)
            item = Gtk.Box(spacing=5)
            item.pack_start(dot, False, False, 0)
            item.pack_start(lbl(name, "bat-legend"), False, False, 0)
            legend.pack_start(item, False, False, 0)
        self.level_tile.pack_start(legend, False, False, 0)
        self.power, power_tile = self._chart("Power", "bars")
        for i, tile in enumerate((self.level_tile, power_tile)):
            self.page.pack_start(tile, False, False, 0)
            self.page.reorder_child(tile, 2 + i)
        self.page.set_spacing(10)
        # big numbers above the stats (side by side they're wider than the window)
        self.stats.set_orientation(Gtk.Orientation.VERTICAL)
        self.stats.set_spacing(14)
        self.stats.set_margin_top(4)
        self.rows_per_column = 5
        # the page is taller than the others: let it scroll in small windows
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.add(self.page)
        self.page = scroller
        self._at = 0

    def _chart(self, title, kind):
        tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        tile.get_style_context().add_class("tm-tile")
        row = Gtk.Box()
        row.pack_start(lbl(title, "tm-tile-title"), True, True, 0)
        sub = lbl("Last 24 Hours", "tm-key", xalign=1)
        row.pack_end(sub, False, False, 0)
        tile.pack_start(row, False, False, 0)
        chart = battery.Chart(kind, lambda text=None: sub.set_text(text or "Last 24 Hours"))
        tile.pack_start(chart, False, False, 0)
        return chart, tile

    def refresh(self, force=False):
        """UPower's logs are re-read at most every 5 s (they only change about once a minute)."""
        if not force and time.monotonic() - self._at < 5:
            return
        self._at = time.monotonic()
        snap = battery.snapshot()
        self.status.set_text(f"{snap['line']}  ·  {snap['source']}")
        self.level.set_points(snap["level"], 100)
        self.power.set_points(snap["power"], snap["power_top"])
        if snap["status"] == "Charging":
            left_key = "Until limit" if "limit" in snap["line"] else "Until full"
        else:
            left_key = "Time remaining"
        self.set_values([("Charge", f"{snap['shown']}%"), ("Power", f"{snap['watts']:.1f} W"),
                         ("Time left", snap["left"] or "—")],
                        [st for st in snap["stats"] if st[0] != "Power Draw"]  # = "Power" above
                        + [("Design capacity", f"{snap['design_wh']:.1f} Wh"),
                           ("Full charge capacity", f"{snap['full_wh']:.1f} Wh")])
        self._value_labels["Time left"].get_parent().get_children()[0].set_text(left_key)


class PerformanceTab(Gtk.Box):
    def __init__(self, win, system):
        super().__init__()
        self.win, self.sys = win, system
        h = system.hist
        self.pages = [
            PerfPage("cpu", "CPU", system.cpu_model, [(lambda: h["cpu"], False)]),
            PerfPage("mem", "Memory", size(system.now["mem_total"]), [(lambda: h["mem"], False)]),
            PerfPage("disk", "Disk", system.disk_model, [(lambda: h["disk"], False)]),
            PerfPage("net", "Network", system.now.get("iface") or "", [(lambda: h["net_rx"], False),
                                                                        (lambda: h["net_tx"], True)],
                     top=None, axis_top=""),
        ]
        if system.gpu:
            self.pages.append(PerfPage("gpu", "GPU", system.gpu_name(), [(lambda: h["gpu"], False)]))
        if system.battery:
            self.pages.append(BatteryPage([(lambda: h["bat"], False)]))

        side = Gtk.ScrolledWindow()
        side.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        side.get_style_context().add_class("tm-side")
        side.set_size_request(230, -1)
        self.list = Gtk.ListBox()
        self.list.set_margin_top(8)
        side.add(self.list)
        self.pack_start(side, False, False, 0)
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(150)
        self.pack_start(self.stack, True, True, 0)
        for p in self.pages:
            self.list.add(p.row)
            self.stack.add_named(p.page, p.key)
        self.list.connect("row-selected", self._selected)
        self.list.select_row(self.pages[0].row)

    def _selected(self, _list, row):
        if not row:
            return
        self.stack.set_visible_child_name(row.page.key)
        if isinstance(row.page, BatteryPage):
            row.page.refresh(force=True)

    def update(self, procs):
        n, s = self.sys.now, self.sys
        cur = self.stack.get_visible_child_name()
        for p in self.pages:
            getattr(self, "_" + p.key)(p, n, procs)
            p.redraw(p.key == cur and self.win.stack.get_visible_child_name() == "performance")

    def _cpu(self, p, n, procs):
        freq = f"{n['freq']:.2f} GHz" if n.get("freq") else ""
        p.summary.set_text(f"{n['cpu']:.0f}%  {freq}")
        p.set_values([("Utilisation", f"{n['cpu']:.0f}%"), ("Speed", freq or "—"),
                      ("Temperature", f"{n['cpu_temp']:.0f} °C" if n.get("cpu_temp") else "—"),
                      ("Processes", str(procs.count)), ("Threads", str(procs.threads)),
                      ("Up time", duration(n["uptime"]))],
                     [("Logical processors", str(NCPU)),
                      ("Busiest core", f"{max(self.sys.cores, default=0):.0f}%"),
                      ("Load average", " ".join(read("/proc/loadavg").split()[:3]))])

    def _mem(self, p, n, procs):
        p.summary.set_text(f"{size(n['mem_used'])} / {size(n['mem_total'])} ({n['mem']:.0f}%)")
        p.set_values([("In use", size(n["mem_used"])), ("Available", size(n["mem_avail"])),
                      ("Cached", size(n["mem_cached"])), ("Committed", size(n["mem_committed"])),
                      ("Swap used", f"{size(n['swap_used'])} / {size(n['swap_total'])}" if n["swap_total"] else "—")],
                     [("Total", size(n["mem_total"])), ("Buffers", size(n["mem_buffers"]))])

    def _disk(self, p, n, procs):
        p.summary.set_text(f"{n['disk']:.0f}%  R {size(n['disk_read'], True)}")
        used = n["disk_total"] - n["disk_free"]
        p.set_values([("Active time", f"{n['disk']:.0f}%"), ("Read speed", size(n["disk_read"], True)),
                      ("Write speed", size(n["disk_write"], True)),
                      ("Temperature", f"{n['disk_temp']:.0f} °C" if n.get("disk_temp") else "—")],
                     [("Device", self.sys.disk), ("Capacity (/)", size(n["disk_total"])),
                      ("Used", size(used)), ("Free", size(n["disk_free"]))])

    def _net(self, p, n, procs):
        top = p.graph.scale_top()
        p.axis_top.set_text(bits(top))
        p.model.set_text(n.get("iface") or "Not connected")
        p.summary.set_text(f"↓ {bits(n['net_rx'])}  ↑ {bits(n['net_tx'])}")
        p.set_values([("Receive", bits(n["net_rx"])), ("Send", bits(n["net_tx"]))],
                     [("Interface", n.get("iface") or "—"), ("Received (session)", size(n["net_rx_total"])),
                      ("Sent (session)", size(n["net_tx_total"])), ("Graph", "solid = receive, dashed = send")])

    def _gpu(self, p, n, procs):
        p.summary.set_text(f"{n['gpu']:.0f}%" + (f"  {n['gpu_temp']:.0f} °C" if n.get("gpu_temp") else ""))
        p.set_values([("Utilisation", f"{n['gpu']:.0f}%"),
                      ("Dedicated memory", f"{size(n['vram_used'])} / {size(n['vram_total'])}"),
                      ("Shared memory", size(n["gtt_used"])),
                      ("Temperature", f"{n['gpu_temp']:.0f} °C" if n.get("gpu_temp") else "—")], [])

    def _bat(self, p, n, procs):
        status = n.get("bat_status") or ""
        p.summary.set_text(f"{n['bat']:.0f}%  {status}")
        if self.stack.get_visible_child_name() == "bat" and self.win.stack.get_visible_child_name() == "performance":
            p.refresh()


# --------------------------------------------------------------------------- window / app

class TaskManagerWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Task Manager")
        self.set_default_size(920, 720)
        self.system = System()
        self.procs = Processes()

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(root)
        bar = Gtk.Box(spacing=8)
        bar.get_style_context().add_class("tm-toolbar")
        root.pack_start(bar, False, False, 0)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(150)
        switcher = Gtk.StackSwitcher(stack=self.stack)
        bar.set_center_widget(switcher)
        self.search = Gtk.SearchEntry(placeholder_text="Search processes")
        self.search.get_style_context().add_class("tm-search")
        self.search.set_width_chars(22)
        self.search.connect("search-changed", lambda *_: self.processes.refilter())
        bar.pack_end(self.search, False, False, 0)
        self.end_btn = Gtk.Button(label="End Task")
        self.end_btn.get_style_context().add_class("tm-end")
        self.end_btn.set_tooltip_text("End the selected process (Delete) — Shift+Delete forces it")
        self.end_btn.connect("clicked", lambda *_: self.processes.end())
        bar.pack_start(self.end_btn, False, False, 0)

        self.processes = ProcessesTab(self)
        self.performance = PerformanceTab(self, self.system)
        self.stack.add_titled(self.processes, "processes", "Processes")
        self.stack.add_titled(self.performance, "performance", "Performance")
        self.stack.connect("notify::visible-child-name", lambda *_: self._tab_changed())
        root.pack_start(self.stack, True, True, 0)

        status = Gtk.Box(spacing=18)
        status.get_style_context().add_class("tm-status")
        self.status = [lbl() for _ in range(3)]
        for s in self.status:
            status.pack_start(s, False, False, 0)
        root.pack_start(status, False, False, 0)

        self.connect("key-press-event", self._on_key)
        self.refresh()
        GLib.timeout_add(1000, self.refresh)

    def _tab_changed(self):
        on_procs = self.stack.get_visible_child_name() == "processes"
        self.search.set_visible(on_procs)
        self.end_btn.set_visible(on_procs)

    def _on_key(self, _w, ev):
        ctrl = ev.state & Gdk.ModifierType.CONTROL_MASK
        if ctrl and ev.keyval in (Gdk.KEY_f, Gdk.KEY_F):
            self.stack.set_visible_child_name("processes")
            self.search.grab_focus()
            return True
        if ctrl and ev.keyval in (Gdk.KEY_w, Gdk.KEY_q):
            self.close()
            return True
        if ev.keyval == Gdk.KEY_Escape and self.search.get_text():
            self.search.set_text("")
            return True
        return False

    def refresh(self):
        self.system.sample()
        procs = self.procs.scan()
        if self.stack.get_visible_child_name() == "processes" or not self.processes.rows:
            self.processes.update(procs)
        self.performance.update(self.procs)
        n = self.system.now
        self.status[0].set_text(f"Processes: {self.procs.count}")
        self.status[1].set_text(f"CPU: {n['cpu']:.0f}%")
        self.status[2].set_text(f"Memory: {n['mem']:.0f}%  ({size(n['mem_used'])} / {size(n['mem_total'])})")
        return True


class TaskManagerApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.win = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
        css = Gtk.CssProvider()
        import prefs
        css.load_from_data(prefs.accent_css(CSS.decode() if isinstance(CSS, bytes) else CSS).encode())
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_command_line(self, cmdline):
        args = cmdline.get_arguments()[1:]
        if not self.win:
            self.win = TaskManagerWindow(self)
            self.win.show_all()
            self.win._tab_changed()
        if args and args[0] in ("processes", "performance"):
            self.win.stack.set_visible_child_name(args[0])
        self.win.present()
        return 0


if __name__ == "__main__":
    GLib.set_prgname(APP_ID)  # becomes the Wayland app_id (window rules, menu-bar name)
    GLib.set_application_name("Task Manager")
    sys.exit(TaskManagerApp().run(sys.argv))
