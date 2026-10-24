"""TrackPoint window switching: push the stick towards a window and focus moves there.
Hold Shift to move the focused window that way instead, or Ctrl to resize it.

Runs as a root system service (installed by ~/trackpoint-focus-setup.sh, which copies this file to
/usr/local/lib/macshell). It grabs the TrackPoint and re-emits it through a uinput twin with the same
name, so sway's TrackPoint settings still apply to it, but the stick no longer moves the cursor:
  * a push past a threshold writes a sway command to the FIFO /run/macshell/trackpoint ("focus left",
    "move left" with Shift, "resize grow width" with Ctrl...), which macshell (running as the user)
    checks and runs; holding keeps stepping. For Shift/Ctrl the keyboards are only asked which keys
    are down at that instant (EVIOCGKEY): keystrokes themselves are never read;
  * the buttons pass through, and while the middle button is held the stick scrolls as usual.
With "trackpoint_focus" off in macshell's settings.json (argv[1]) the stick moves the cursor normally."""
import errno
import fcntl
import json
import math
import os
import select
import struct
import sys
import time

EV_SYN, EV_KEY, EV_REL = 0, 1, 2
SYN_REPORT = 0
REL_X, REL_Y = 0, 1
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 0x110, 0x111, 0x112
INPUT_PROP_POINTING_STICK = 0x05
BUS_I8042 = 0x11

EVIOCGRAB = 0x40044590
UI_SET_EVBIT, UI_SET_KEYBIT, UI_SET_RELBIT, UI_SET_PROPBIT = 0x40045564, 0x40045565, 0x40045566, 0x4004556E
UI_DEV_SETUP, UI_DEV_CREATE, UI_DEV_DESTROY = 0x405C5503, 0x5501, 0x5502

EVENT = struct.Struct("llHHi")  # struct input_event on 64-bit
NAME = "TPPS/2 Elan TrackPoint"
FIFO = "/run/macshell/trackpoint"
STATE = "/run/macshell/trackpoint-state.json"  # live push + last direction, for the tester in Settings

RELEASE_GAP = 0.06    # s without motion = the stick was let go
KEY_LEFTCTRL, KEY_LEFTSHIFT, KEY_RIGHTSHIFT, KEY_RIGHTCTRL = 29, 42, 54, 97
EVIOCGKEY = 0x80000000 | (96 << 16) | (ord("E") << 8) | 0x18   # 96 bytes: all key states
RESIZE_GAIN = 0.45    # px of resize per count of stick motion (harder push = faster resize)
RESIZE_EVERY = 0.016  # s: resize commands are batched to about one per frame
FIRST_REPEAT = 0.35   # s holding before focus keeps stepping
REPEAT = 0.22         # s between steps while held

SETTINGS = sys.argv[1] if len(sys.argv) > 1 else ""


def load_settings():
    focus, push = True, 50
    try:
        with open(SETTINGS) as f:
            s = json.load(f)
        focus = bool(s.get("trackpoint_focus", True))
        push = min(200, max(10, int(s.get("trackpoint_focus_push", 50))))
    except (OSError, ValueError, TypeError):
        pass
    return focus, push


def find_device():
    for entry in sorted(os.listdir("/sys/class/input")):
        if not entry.startswith("event") or "/virtual/" in os.path.realpath(f"/sys/class/input/{entry}"):
            continue  # skip our own twin (it has the same name)
        try:
            with open(f"/sys/class/input/{entry}/device/name") as f:
                if f.read().strip() == NAME:
                    return f"/dev/input/{entry}"
        except OSError:
            pass
    return None


def make_twin():
    fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
    for ev in (EV_KEY, EV_REL, EV_SYN):
        fcntl.ioctl(fd, UI_SET_EVBIT, ev)
    for key in (BTN_LEFT, BTN_RIGHT, BTN_MIDDLE):
        fcntl.ioctl(fd, UI_SET_KEYBIT, key)
    for rel in (REL_X, REL_Y):
        fcntl.ioctl(fd, UI_SET_RELBIT, rel)
    # tagged as a pointing stick: libinput gives it TrackPoint handling and middle-button scrolling
    fcntl.ioctl(fd, UI_SET_PROPBIT, INPUT_PROP_POINTING_STICK)
    fcntl.ioctl(fd, UI_DEV_SETUP, struct.pack("HHHH80sI", BUS_I8042, 0x0002, 0x000A, 1, NAME.encode(), 0))
    fcntl.ioctl(fd, UI_DEV_CREATE)
    return fd


def emit(fd, events):
    now = time.time()
    sec, usec = int(now), int((now % 1) * 1e6)
    data = b"".join(EVENT.pack(sec, usec, t, c, v) for t, c, v in events)
    data += EVENT.pack(sec, usec, EV_SYN, SYN_REPORT, 0)
    try:
        os.write(fd, data)
    except BlockingIOError:
        pass


def make_fifo():
    os.makedirs(os.path.dirname(FIFO), exist_ok=True)
    if os.path.exists(FIFO):
        os.remove(FIFO)
    os.mkfifo(FIFO)
    # owned by the user whose settings we follow: their macshell opens it read+write (so it never
    # sees end-of-file between pushes); nobody else can read or write it
    try:
        os.chown(FIFO, os.stat(SETTINGS).st_uid, -1)
    except OSError:
        pass
    os.chmod(FIFO, 0o600)


class State:
    """Writes the live push (x, y, threshold) and each direction sent, at most ~60 times a second."""

    def __init__(self):
        self.seq, self.last, self.written = 0, None, 0.0
        self.data = {"x": 0, "y": 0, "push": 50, "dir": None, "seq": 0}

    def update(self, x, y, push, direction=None, action=None, force=False):
        if direction:
            self.seq += 1
            self.last = direction
            self.action = action
        self.data = {"x": round(x), "y": round(y), "push": push, "dir": self.last, "seq": self.seq,
                     "action": getattr(self, "action", "focus"), "t": time.time()}
        now = time.monotonic()
        if not (force or direction) and now - self.written < 0.016:
            return
        self.written = now
        try:
            with open(STATE + ".tmp", "w") as f:
                json.dump(self.data, f)
            os.chmod(STATE + ".tmp", 0o644)
            os.replace(STATE + ".tmp", STATE)
        except OSError:
            pass


state = State()


def announce(direction):
    """Hand a direction to macshell. Dropped if macshell isn't listening."""
    try:
        fd = os.open(FIFO, os.O_WRONLY | os.O_NONBLOCK)
    except OSError:
        return  # ENXIO: no reader
    try:
        os.write(fd, (direction + "\n").encode())
    except OSError:
        pass
    finally:
        os.close(fd)


class Keyboards:
    """Open (never grabbed, never read) keyboards, used only to ask whether Shift/Ctrl are down."""

    def __init__(self):
        self.fds, self.scanned = {}, 0.0

    def _rescan(self):
        found = set()
        for entry in sorted(os.listdir("/sys/class/input")):
            if not entry.startswith("event") or "/virtual/" in os.path.realpath(f"/sys/class/input/{entry}"):
                continue
            try:
                with open(f"/sys/class/input/{entry}/device/capabilities/key") as f:
                    words = f.read().split()
            except OSError:
                continue
            bits = int("".join(w.rjust(16, "0") for w in words) or "0", 16)  # kernel prints 64-bit words
            if bits >> KEY_LEFTSHIFT & 1 and bits >> 30 & 1:  # has Shift and the letter A: a keyboard
                found.add(f"/dev/input/{entry}")
        for path in list(self.fds):
            if path not in found:
                os.close(self.fds.pop(path))
        for path in found - set(self.fds):
            try:
                self.fds[path] = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                pass
        self.scanned = time.monotonic()

    def held(self):
        """(shift, ctrl) right now, on any keyboard."""
        if time.monotonic() - self.scanned > 10:
            self._rescan()
        shift = ctrl = False
        for path, fd in list(self.fds.items()):
            buf = bytearray(96)
            try:
                fcntl.ioctl(fd, EVIOCGKEY, buf)
            except OSError:
                os.close(self.fds.pop(path))
                continue
            down = lambda k: buf[k // 8] >> (k % 8) & 1
            shift |= bool(down(KEY_LEFTSHIFT) or down(KEY_RIGHTSHIFT))
            ctrl |= bool(down(KEY_LEFTCTRL) or down(KEY_RIGHTCTRL))
        return shift, ctrl


keyboards = Keyboards()


def command_for(direction, shift):
    return ("move " if shift else "focus ") + direction


def resize_commands(rx, ry):
    """'resize <direction> <px>' requests: macshell picks the window edge that follows the push."""
    out = []
    for amount, (neg, pos) in ((rx, ("left", "right")), (ry, ("up", "down"))):
        px = int(abs(amount))
        if px:
            out.append(f"resize {pos if amount > 0 else neg} {min(px, 999)}")
    return out


def direction_of(x, y):
    if abs(x) >= abs(y):
        return "right" if x > 0 else "left"
    return "down" if y > 0 else "up"


def run(dev_path, twin):
    src = os.open(dev_path, os.O_RDONLY | os.O_NONBLOCK)
    fcntl.ioctl(src, EVIOCGRAB, 1)  # sway now only sees the twin
    focus, push = load_settings()
    checked = time.monotonic()
    frame, buttons = [], set()
    ax = ay = 0.0          # motion accumulated during this push
    last_motion = 0.0
    fired = None           # direction already sent during this push
    next_repeat = 0.0
    rx = ry = 0.0          # Ctrl: resize still to send (px)
    last_resize = 0.0
    try:
        while True:
            now = time.monotonic()
            if now - checked > 2:
                focus, push = load_settings()
                checked = now
            timeout = 1.0
            if fired and fired != "resize":
                timeout = max(0.0, min(next_repeat, last_motion + RELEASE_GAP) - now)
            elif ax or ay:
                timeout = max(0.0, last_motion + RELEASE_GAP - now)
            ready, _, _ = select.select([src], [], [], timeout)
            now = time.monotonic()
            if ready:
                try:
                    data = os.read(src, EVENT.size * 64)
                except OSError as err:
                    if err.errno == errno.ENODEV:
                        return  # device went away (suspend, reset): reopen
                    raise
                for i in range(0, len(data) - EVENT.size + 1, EVENT.size):
                    _s, _u, etype, code, value = EVENT.unpack_from(data, i)
                    if etype == EV_SYN and code == SYN_REPORT:
                        if not frame:
                            continue
                        rel = [e for e in frame if e[0] == EV_REL]
                        keys = [e for e in frame if e[0] == EV_KEY]
                        if not focus or BTN_MIDDLE in buttons:
                            emit(twin, frame)  # normal pointer, or scrolling with the middle button
                        elif keys:
                            emit(twin, keys)   # clicks still work; the stick itself doesn't move the cursor
                        if focus and rel and BTN_MIDDLE not in buttons:
                            dx = sum(v for _t, c, v in rel if c == REL_X)
                            dy = sum(v for _t, c, v in rel if c == REL_Y)
                            ax += dx
                            ay += dy
                            last_motion = now
                            shift, ctrl = keyboards.held()
                            if ctrl:
                                # live resize: follows the stick, harder push = faster
                                rx += dx * RESIZE_GAIN
                                ry += dy * RESIZE_GAIN
                                if now - last_resize >= RESIZE_EVERY:
                                    cmds = resize_commands(rx, ry)
                                    if cmds:
                                        for cmd in cmds:
                                            announce(cmd)
                                        rx -= int(rx)
                                        ry -= int(ry)
                                        last_resize = now
                                        state.update(ax, ay, push, direction_of(dx or rx, dy or ry), "resize")
                                fired = "resize"
                            elif not fired and math.hypot(ax, ay) >= push:
                                fired = direction_of(ax, ay)
                                cmd = command_for(fired, shift)
                                announce(cmd)
                                next_repeat = now + FIRST_REPEAT
                                state.update(ax, ay, push, fired, cmd.split()[0])
                            else:
                                state.update(ax, ay, push)
                        frame = []
                    elif etype in (EV_KEY, EV_REL):
                        if etype == EV_KEY:
                            (buttons.add if value else buttons.discard)(code)
                        frame.append((etype, code, value))
            elif (ax or ay) and now - last_motion >= RELEASE_GAP:
                ax = ay = 0.0       # let go: the next push is a new step
                rx = ry = 0.0
                fired = None
                state.update(0, 0, push, force=True)
            elif fired and fired != "resize" and now >= next_repeat:
                shift, _ctrl = keyboards.held()  # still holding: keep stepping
                cmd = command_for(fired, shift)
                announce(cmd)
                next_repeat = now + REPEAT
                state.update(ax, ay, push, fired, cmd.split()[0])
    finally:
        try:
            fcntl.ioctl(src, EVIOCGRAB, 0)
        except OSError:
            pass
        os.close(src)


def main():
    make_fifo()
    twin = make_twin()
    try:
        while True:
            path = find_device()
            if path:
                try:
                    run(path, twin)
                except OSError:
                    pass
            time.sleep(1)
    finally:
        fcntl.ioctl(twin, UI_DEV_DESTROY)


if __name__ == "__main__":
    main()
