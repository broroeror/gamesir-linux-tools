"""Toggle macros that Deadband plays itself (G502 X "Toggle" playback).

The mouse can't stop a repeating macro from the button that started it (measured
on a G502 X; G HUB's one-button toggle runs on the PC too), and the G502 X has no
button diversion (no HID++ 0x1b04). So a Toggle macro works like this:

* the mouse button sends a key nothing else uses (F24, F23, ... down to F13),
  the TRIGGER, stored on the mouse like any key binding;
* while Deadband runs, a listener watches the mouse's input node for triggers;
  one press starts playing that macro, repeating, and the next press stops it;
* the steps play through ONE virtual keyboard+mouse (uinput), created the first
  time a toggle is configured and kept for the session. Plugging a device in
  mid-game can make a game lose focus, so it's never created per press.

The steps are compiled with the same builder as onboard macros and played from
its opcode list, so a key, click, scroll, media key or typed text does exactly
what it would do from the mouse's own engine. With Deadband closed, the button
just sends its trigger key, which nothing reacts to.
"""
import fcntl
import os
import select
import struct
import threading
import time

from vendors.logitech import config, macros

# --- Linux input codes ----------------------------------------------------
EV_SYN, EV_KEY, EV_REL = 0x00, 0x01, 0x02
SYN_REPORT = 0
REL_X, REL_Y, REL_HWHEEL, REL_WHEEL = 0x00, 0x01, 0x06, 0x08
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE, BTN_SIDE, BTN_EXTRA = 0x110, 0x111, 0x112, 0x113, 0x114

# HID keyboard usage (page 0x07) -> Linux keycode, as drivers/hid/hid-input.c's
# hid_keyboard[] maps it. 0 = no key. Covers every usage the macro editor emits.
_UNK = 0
HID_TO_KEY = [
    0, 0, 0, 0, 30, 48, 46, 32, 18, 33, 34, 35, 23, 36, 37, 38,            # 0x00
    50, 49, 24, 25, 16, 19, 31, 20, 22, 47, 17, 45, 21, 44, 2, 3,          # 0x10
    4, 5, 6, 7, 8, 9, 10, 11, 28, 1, 14, 15, 57, 12, 13, 26,               # 0x20
    27, 43, 43, 39, 40, 41, 51, 52, 53, 58, 59, 60, 61, 62, 63, 64,        # 0x30
    65, 66, 67, 68, 87, 88, 99, 70, 119, 110, 102, 104, 111, 107, 109, 106,  # 0x40
    105, 108, 103, 69, 98, 55, 74, 78, 96, 79, 80, 81, 75, 76, 77, 71,     # 0x50
    72, 73, 82, 83, 86, 127, 116, 117, 183, 184, 185, 186, 187, 188, 189, 190,  # 0x60
    191, 192, 193, 194, 134, 138, 130, 132, 128, 129, 131, 137, 133, 135, 136, 113,  # 0x70
    115, 114,                                                              # 0x80
]
MOD_KEYS = [(0x01, 29), (0x02, 42), (0x04, 56), (0x08, 125),             # left ctrl/shift/alt/meta
            (0x10, 97), (0x20, 54), (0x40, 100), (0x80, 126)]            # right ones
# HID consumer usages the macro editor offers -> Linux keycodes
CONSUMER_TO_KEY = {0xCD: 164, 0xB5: 163, 0xB6: 165, 0xB7: 166, 0xE9: 115, 0xEA: 114,
                   0xE2: 113, 0x192: 140, 0x223: 172, 0x221: 217}
MOUSE_BITS = [(1 << 0, BTN_LEFT), (1 << 1, BTN_RIGHT), (1 << 2, BTN_MIDDLE),
              (1 << 3, BTN_SIDE), (1 << 4, BTN_EXTRA)]

# Trigger keys, most-preferred first: F24 down to F13 (HID usage, Linux keycode)
TRIGGERS = [(0x73 - i, 194 - i) for i in range(12)]
TRIGGER_KEYCODES = {code for _u, code in TRIGGERS}
TRIGGER_NAMES = {usage: f'f{24 - i}' for i, (usage, _c) in enumerate(TRIGGERS)}

PRESS_GAP_S = 0.012     # a press is held at least this long: some games poll
MIN_LOOP_S = 0.015      # a pass with no delays still waits this long (no flooding)


def hid_key(usage):
    return HID_TO_KEY[usage] if 0 <= usage < len(HID_TO_KEY) else _UNK


def compile_steps(macrodef):
    """The macro's opcode list, as the onboard builder would write it, minus
    its repeat and END. Raises ValueError for a macro the builder rejects."""
    body = config.build_macro_body(dict(macrodef, mode='once'))
    ops = [op for op in macros.walk(body, 0) if op[0] not in ('end', 'noop')]
    bad = [op for op in ops if op[0] in ('truncated', 'unknown', 'jump', 'mouse-move')]
    if bad:
        raise ValueError(f'macro step the PC player cannot play: {bad[0][0]}')
    return ops


# --- uinput --------------------------------------------------------------
UI_SET_EVBIT, UI_SET_KEYBIT, UI_SET_RELBIT = 0x40045564, 0x40045565, 0x40045566
UI_DEV_SETUP, UI_DEV_CREATE, UI_DEV_DESTROY = 0x405C5503, 0x5501, 0x5502
BUS_VIRTUAL = 0x06
_EVENT = struct.Struct('llHHi')


def uinput_path():
    return '/dev/uinput'


def can_create_device():
    return os.access(uinput_path(), os.W_OK)


class VirtualInput:
    """One virtual keyboard + mouse, for the session."""

    NAME = b'Deadband virtual input'

    def __init__(self):
        self.fd = os.open(uinput_path(), os.O_WRONLY | os.O_NONBLOCK)
        try:
            for ev in (EV_KEY, EV_REL, EV_SYN):
                fcntl.ioctl(self.fd, UI_SET_EVBIT, ev)
            keys = {k for k in HID_TO_KEY if k} | {k for _b, k in MOD_KEYS}
            keys |= set(CONSUMER_TO_KEY.values()) | {k for _b, k in MOUSE_BITS}
            for k in sorted(keys):
                fcntl.ioctl(self.fd, UI_SET_KEYBIT, k)
            for rel in (REL_X, REL_Y, REL_WHEEL, REL_HWHEEL):
                fcntl.ioctl(self.fd, UI_SET_RELBIT, rel)
            setup = struct.pack('HHHH80sI', BUS_VIRTUAL, 0, 0, 1, self.NAME, 0)
            fcntl.ioctl(self.fd, UI_DEV_SETUP, setup)
            fcntl.ioctl(self.fd, UI_DEV_CREATE)
        except OSError:
            os.close(self.fd)
            raise
        self._lock = threading.Lock()

    def emit(self, events):
        """[(type, code, value), ...] then one SYN_REPORT."""
        with self._lock:
            data = b''.join(_EVENT.pack(0, 0, t, c, v) for t, c, v in events)
            os.write(self.fd, data + _EVENT.pack(0, 0, EV_SYN, SYN_REPORT, 0))

    def close(self):
        try:
            fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        except OSError:
            pass
        os.close(self.fd)


# --- the player -------------------------------------------------------------
class Player(threading.Thread):
    """Plays one macro's ops on repeat until stopped; releases everything it
    pressed when it ends, so a stop mid-press never leaves a key held down."""

    def __init__(self, device, ops):
        super().__init__(daemon=True)
        self.device, self.ops = device, ops
        self.stop_event = threading.Event()
        self._held = set()

    def stop(self):
        self.stop_event.set()

    def _keys(self, codes, value):
        codes = [c for c in codes if c]
        if not codes:
            return
        self.device.emit([(EV_KEY, c, value) for c in codes])
        (self._held.update if value else self._held.difference_update)(codes)

    def _wait(self, seconds):
        return self.stop_event.wait(seconds)

    def run(self):
        try:
            while not self.stop_event.is_set():
                started = time.monotonic()
                for op in self.ops:
                    if self.stop_event.is_set():
                        break
                    name = op[0]
                    if name == 'delay':
                        if self._wait(((op[1] << 8) | op[2]) / 1000.0):
                            break
                    elif name in ('press', 'release'):
                        mods = [k for bit, k in MOD_KEYS if op[1] & bit]
                        key = hid_key(op[2])
                        if name == 'press':
                            self._keys(mods, 1); self._keys([key], 1)
                            if self._wait(PRESS_GAP_S):
                                break
                        else:
                            self._keys([key], 0); self._keys(mods, 0)
                    elif name in ('mouse-press', 'mouse-release'):
                        mask = (op[1] << 8) | op[2]
                        self._keys([k for bit, k in MOUSE_BITS if mask & bit],
                                   1 if name == 'mouse-press' else 0)
                        if name == 'mouse-press' and self._wait(PRESS_GAP_S):
                            break
                    elif name in ('consumer-press', 'consumer-release'):
                        key = CONSUMER_TO_KEY.get((op[1] << 8) | op[2], 0)
                        self._keys([key], 1 if name == 'consumer-press' else 0)
                    elif name in ('wheel', 'hwheel'):
                        delta = op[1] - 256 if op[1] > 127 else op[1]
                        self.device.emit([(EV_REL, REL_WHEEL if name == 'wheel' else REL_HWHEEL, delta)])
                spent = time.monotonic() - started
                if spent < MIN_LOOP_S and self._wait(MIN_LOOP_S - spent):
                    break
        finally:
            if self._held:
                self.device.emit([(EV_KEY, c, 0) for c in sorted(self._held)])
                self._held.clear()


# --- watching the mouse for triggers ----------------------------------------
def mouse_nodes():
    """The G502 X's event nodes (wired or via its receiver)."""
    out = []
    try:
        blocks = open('/proc/bus/input/devices').read().strip().split('\n\n')
    except OSError:
        return out
    for block in blocks:
        if 'Vendor=046d' not in block or 'G502' not in block:
            continue
        for line in block.splitlines():
            if line.startswith('H:'):
                out += ['/dev/input/' + t for t in line.split('=', 1)[1].split() if t.startswith('event')]
    return out


def can_read_mouse():
    nodes = mouse_nodes()
    return bool(nodes) and all(os.access(n, os.R_OK) for n in nodes)


class ToggleService:
    """Owns the virtual device, the trigger listener and the running players.
    `toggles` maps a trigger keycode to its macro def."""

    RESCAN_S = 3.0

    def __init__(self, open_device=VirtualInput, nodes=mouse_nodes):
        self._open_device, self._nodes = open_device, nodes
        self._toggles = {}
        self._players = {}
        self._device = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self.error = ''

    # -- configuration
    def set_toggles(self, toggles):
        """{trigger keycode: macrodef}. Compiles them now so a bad one is
        reported here, not mid-game."""
        compiled = {}
        for code, mdef in toggles.items():
            if code in TRIGGER_KEYCODES:
                try:
                    compiled[code] = compile_steps(mdef)
                except ValueError:
                    continue
        with self._lock:
            for code in list(self._players):
                if code not in compiled:
                    self._players.pop(code).stop()
            self._toggles = compiled
        if compiled:
            self._ensure_running()

    def _ensure_running(self):
        if self._device is None:
            try:
                self._device = self._open_device()
                self.error = ''
            except OSError as e:
                self.error = f'cannot create the virtual keyboard ({e.strerror or e})'
                return
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._listen, daemon=True)
            self._thread.start()

    # -- events
    def trigger(self, code):
        """One press of a trigger: start that macro, or stop it if it's playing."""
        with self._lock:
            ops = self._toggles.get(code)
            player = self._players.pop(code, None)
            if player is not None and player.is_alive():
                player.stop()
                return False
            if ops is None or self._device is None:
                return False
            player = Player(self._device, ops)
            self._players[code] = player
            player.start()
            return True

    def playing(self):
        with self._lock:
            return sorted(c for c, p in self._players.items() if p.is_alive())

    def _listen(self):
        fds = {}
        last_scan = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if now - last_scan >= self.RESCAN_S:
                last_scan = now
                for path in self._nodes():
                    if path not in fds.values():
                        try:
                            fds[os.open(path, os.O_RDONLY | os.O_NONBLOCK)] = path
                        except OSError:
                            pass
            if not fds:
                self._stop.wait(0.5)
                continue
            ready = select.select(list(fds), [], [], 0.5)[0]
            for fd in ready:
                try:
                    data = os.read(fd, _EVENT.size * 64)
                except BlockingIOError:
                    continue
                except OSError:                       # unplugged: forget, rescan
                    os.close(fd); fds.pop(fd, None)
                    continue
                for i in range(0, len(data) - _EVENT.size + 1, _EVENT.size):
                    _s, _u, typ, code, value = _EVENT.unpack_from(data, i)
                    if typ == EV_KEY and value == 1 and code in TRIGGER_KEYCODES:
                        self.trigger(code)
        for fd in fds:
            os.close(fd)

    def stop(self):
        self._stop.set()
        with self._lock:
            for p in self._players.values():
                p.stop()
            self._players.clear()
        if self._thread is not None:
            self._thread.join(2)
        if self._device is not None:
            self._device.close()
            self._device = None
