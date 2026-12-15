"""QML bridge for the original GameSir Tarantula Pro (dongle 3537:103e).

The pad speaks its own command protocol (vendors/gamesir/models/t3pro), not the
register map the main GamesirBridge drives, so it gets its own small device
bridge beside it, the same way MouseBridge does for the G502 X.

Every change is written straight to the pad, saved, and read back. Device I/O
runs on one worker thread, so the UI never blocks on the dongle. The dongle id is
shared with the Super Nova: `present` turns true only once the pad has reported
the Tarantula Pro's device type, and every job confirms it again before anything
else is sent.
"""
import os
import queue
import threading
import time

from PySide6.QtCore import Property, QCoreApplication, QObject, QTimer, Signal, Slot

from vendors.gamesir.models.t3pro import protocol as p

MODE_NAMES = ['Off', 'Solid', 'Breathing', 'Phantom', 'Streamer', 'Radar']
ZONES = [  # (wire id, label, led count)
    (p.ZONE_ABXY, 'A / B / X / Y', 4),
    (p.ZONE_HOME, 'Home', 1),
    (p.ZONE_BAR, 'Bar', 1),
    (p.ZONE_BAYX, 'Switch layout (BAYX)', 4),
]
PAD_TARGETS = ['A', 'B', 'X', 'Y', 'LB', 'RB', 'LT', 'RT', 'L3', 'R3', 'UP', 'DOWN', 'LEFT',
               'RIGHT', 'VIEW', 'MENU', 'CAMERA', 'L4', 'R4']
REMAP_KEYS = list(p.APP_KEYS)


def tr(text):
    return QCoreApplication.translate('UI', text)


def _hex(h, s, v):
    from colorsys import hsv_to_rgb
    r, g, b = hsv_to_rgb(h / 255.0, s / 100.0, v / 100.0)
    return '#%02x%02x%02x' % (round(r * 255), round(g * 255), round(b * 255))


CHORD_EDGE_MS = 80


def steps_from_events(events):
    """Macro steps from recorded [(ms, buttons held from then on)], one step per
    stretch of time with the same buttons down.

    Two thumbs never land on the same millisecond, so pressing X+Y records a few
    ms of X first. Such an edge joins the chord it leads into (or out of) when it
    is short and less than half as long as the chord. A roll like down, down +
    right, right has the same shape but even timing, and keeps its steps."""
    runs = []
    for (start, held), (end, _) in zip(events, events[1:]):
        if held and end > start:
            runs.append([frozenset(held), start, end])

    def joins(edge, chord):
        size = edge[2] - edge[1]
        return edge[0] < chord[0] and size < CHORD_EDGE_MS and size * 2 < chord[2] - chord[1]

    i = 0
    while i < len(runs):
        cur = runs[i]
        nxt = runs[i + 1] if i + 1 < len(runs) and runs[i + 1][1] == cur[2] else None
        prev = runs[i - 1] if i and runs[i - 1][2] == cur[1] else None
        if nxt and joins(cur, nxt):
            nxt[1] = cur[1]
        elif prev and joins(cur, prev):
            prev[2] = cur[2]
        else:
            i += 1
            continue
        del runs[i]
        i = 0                                # the chord grew: look at its other edges again
    runs = runs[:p.MACRO_MAX_STEPS]
    return [{'kind': 'pad', 'names': sorted(names)[:4], 'hold': max(10, end - start),
             'delay': max(0, (runs[i + 1][1] if i + 1 < len(runs) else end) - end)}
            for i, (names, start, end) in enumerate(runs)]


class T3ProBridge(QObject):
    presenceChanged = Signal()
    stateChanged = Signal()
    busyChanged = Signal()
    recordingChanged = Signal()
    recorded = Signal(str, list)         # macro key, steps for the editor
    message = Signal(str, bool)          # text, is_error
    _done = Signal(object)               # worker -> main thread

    def __init__(self, parent=None):
        super().__init__(parent)
        self._present = False
        self._nodes = ()                 # dongle nodes at the last poll
        self._other_model = False        # they answered, and it's not this pad
        self._identifying = False
        self._busy = False
        self._recording = ''
        self._rec_stop = threading.Event()
        self._info = {}
        self._light = {'mode': 0, 'brightness': 0, 'speed': 0}
        self._zones = {}                 # wire id -> [(h,s,v)...]
        self._macros = {}                # key -> {...}
        self._remaps = {}                # key -> {...}
        self._motion = {}
        self._layout = 1
        self._vib = [0, 0]
        self._pending = 0
        self._jobs = queue.Queue()
        self._done.connect(self._on_done)
        threading.Thread(target=self._worker, daemon=True).start()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._timer.start(2000)
        QTimer.singleShot(0, self._poll)

    # ---------------------------------------------------------------- worker
    def _worker(self):
        while True:
            fn, ok_msg, identify, nodes = self._jobs.get()
            result = {'ok_msg': ok_msg, 'identify': identify, 'nodes': nodes}
            try:
                with p.open_pad(timeout=0.4) as t:
                    result.update(fn(t) or {})
            except p.NotATarantulaPro as e:
                result.update(error=str(e), other_model=True)
            except (p.ProtocolError, OSError) as e:
                result['error'] = str(e)
            self._done.emit(result)

    def _submit(self, fn, ok_msg='', identify=False):
        self._pending += 1
        self._set_busy(True)
        self._jobs.put((fn, ok_msg, identify, self._nodes))

    def _set_busy(self, b):
        if b != self._busy:
            self._busy = b
            self.busyChanged.emit()

    @Slot(object)
    def _on_done(self, r):
        self._pending = max(0, self._pending - 1)
        self._set_busy(self._pending > 0)
        # an answer about a dongle that has since been swapped says nothing
        same_dongle = r['nodes'] == self._nodes
        if r.get('identify'):
            self._identifying = False
            if 'error' not in r and same_dongle:
                self._set_present(True)
        if r.get('other_model') and same_dongle:    # e.g. a Super Nova now behind the dongle
            self._other_model = True
            self._set_present(False)
        st = r.get('state')
        if st:
            self._info = st.get('info', self._info)
            self._light = st.get('light', self._light)
            self._zones.update(st.get('zones', {}))
            self._macros.update(st.get('macros', {}))
            self._remaps.update(st.get('remaps', {}))
            self._motion = st.get('motion', self._motion)
            self._layout = st.get('layout', self._layout)
            self._vib = st.get('vib', self._vib)
            self.stateChanged.emit()
        if 'recorded' in r:
            key, steps = r['recorded']
            self._recording = ''
            self.recordingChanged.emit()
            self.recorded.emit(key, steps)
        if 'error' in r:
            if self._recording:              # a recording that died must not stay "on"
                self._recording = ''
                self.recordingChanged.emit()
            if not r.get('identify'):        # probing a silent pad is not news
                self.message.emit(r['error'], True)
        elif r.get('mismatch'):
            self.message.emit(r['mismatch'], True)
        elif r.get('ok_msg'):
            self.message.emit(tr(r['ok_msg']), False)

    # ---------------------------------------------------------------- reads
    @staticmethod
    def _macro_model(m, vacant):
        steps = m['steps']
        out = []
        for i, (kind, names, s, e) in enumerate(steps):
            nxt = steps[i + 1][2] if i + 1 < len(steps) else e
            out.append({'kind': kind, 'names': names, 'hold': max(10, e - s),
                        'delay': max(0, nxt - e)})
        active = vacant and bool(out)
        return {'steps': out if active else [], 'hold': m['hold'], 'loop': m['loop'],
                'loopTime': m['loop_time'], 'active': active}

    def _read_macro(self, t, key, remap=None):
        remap = remap or t.get_remap(key)
        return self._macro_model(t.get_macro(key), remap['vacant'])

    def _read_all(self, t):
        info = t.device_info()
        remaps = {k: t.get_remap(k) for k in REMAP_KEYS}
        st = {
            'info': info,
            'light': t.get_light_param(),
            'zones': {z: t.get_light_color(z) for z, _, _ in ZONES},
            'remaps': remaps,
            'macros': {k: self._read_macro(t, k, remaps[k]) for k in p.MACRO_KEYS},
            'motion': {k: v for k, v in t.get_motion().items() if k != '_curve_raw'},
            'layout': t.get_layout(),
            'vib': list(t.get_vibrate_level()),
        }
        return {'state': st}

    def _set_present(self, present):
        if present != self._present:
            self._present = present
            if not present:
                self._info = {}
            self.presenceChanged.emit()
            self.stateChanged.emit()

    @staticmethod
    def _current_nodes():
        """Nodes plus their creation time, so a replug under the same name counts."""
        out = []
        for path in p.find_nodes():
            try:
                out.append((path, os.stat(path).st_ctime_ns))
            except OSError:
                pass
        return tuple(out)

    def _poll(self):
        nodes = self._current_nodes()
        if nodes != self._nodes:
            self._nodes = nodes
            self._other_model = False
            self._set_present(False)
        # a pad that is off or asleep gets asked again on the next poll
        if nodes and not self._present and not self._other_model and not self._identifying:
            self._identifying = True
            self._submit(self._read_all, identify=True)

    # ---------------------------------------------------------------- properties
    @Property(bool, notify=presenceChanged)
    def present(self):
        return self._present

    @Property(bool, notify=busyChanged)
    def busy(self):
        return self._busy

    @Property(str, notify=recordingChanged)
    def recording(self):
        return self._recording

    @Property(int, notify=stateChanged)
    def battery(self):
        pct = self._info.get('battery')
        return -1 if pct is None else pct

    @Property(str, notify=stateChanged)
    def firmware(self):
        return self._info.get('firmware', '')

    @Property(str, notify=stateChanged)
    def mac(self):
        return self._info.get('mac', '')

    @Property(list, constant=True)
    def modeNames(self):
        return MODE_NAMES

    @Property(int, notify=stateChanged)
    def lightMode(self):
        return self._light.get('mode', 0)

    @Property(int, notify=stateChanged)
    def brightness(self):
        return self._light.get('brightness', 0)

    @Property(int, notify=stateChanged)
    def speed(self):
        return self._light.get('speed', 0)

    @Property(int, notify=stateChanged)
    def layout(self):
        return self._layout

    @Property(list, notify=stateChanged)
    def zones(self):
        out = []
        for z, label, n in ZONES:
            leds = self._zones.get(z, [(0, 0, 0)] * 4)[:n]
            out.append({'id': z, 'label': label,
                        'leds': [{'h': h, 's': s, 'v': v, 'hex': _hex(h, s, v)} for h, s, v in leds]})
        return out

    @Property('QVariantMap', notify=stateChanged)
    def ledColors(self):
        """Colours for the drawing: A B X Y of the active layout, HOME, BAR."""
        def col(zone, i):
            leds = self._zones.get(zone) or []
            if i < len(leds):
                h, s, v = leds[i]
                return _hex(h, s, max(v, 35) if v else 0)   # dim LEDs still visible
            return '#000000'
        z = p.ZONE_BAYX if self._layout == 2 else p.ZONE_ABXY
        return {'A': col(z, 0), 'B': col(z, 1), 'X': col(z, 2), 'Y': col(z, 3),
                'HOME': col(p.ZONE_HOME, 0), 'BAR': col(p.ZONE_BAR, 0)}

    @Property(list, constant=True)
    def macroKeys(self):
        return list(p.MACRO_KEYS)

    @Property(list, constant=True)
    def remapKeys(self):
        return REMAP_KEYS

    @Property('QVariantMap', constant=True)
    def keyCodes(self):
        return {k: v for k, v in p.KEYS.items()}

    @Property(list, constant=True)
    def padTargets(self):
        return PAD_TARGETS

    @Property(list, constant=True)
    def kbKeys(self):
        return p.KB_MODS + list(p.KB_KEYS)

    @Property(list, constant=True)
    def mouseOutputs(self):
        return p.MOUSE_BUTTONS + list(p.MOUSE_WHEEL)

    @Property(list, constant=True)
    def mediaKeys(self):
        return p.MEDIA_KEYS

    @Property('QVariantMap', notify=stateChanged)
    def macros(self):
        return self._macros

    @Property('QVariantMap', notify=stateChanged)
    def remaps(self):
        return self._remaps

    @Property('QVariantMap', notify=stateChanged)
    def motion(self):
        return self._motion

    @Property(int, notify=stateChanged)
    def vibLeft(self):
        return self._vib[0]

    @Property(int, notify=stateChanged)
    def vibRight(self):
        return self._vib[1]

    # ---------------------------------------------------------------- slots
    @Slot()
    def refresh(self):
        if self._present:
            self._submit(self._read_all)

    @Slot(int, int, int)
    def setLight(self, mode, brightness, speed):
        want = {'brightness': max(0, min(100, brightness)), 'speed': max(0, min(100, speed)),
                'mode': max(0, min(5, mode))}

        def job(t):
            t.set_light_param(**want)
            t.save()
            time.sleep(0.15)
            got = t.get_light_param()
            r = {'state': {'light': got}}
            if got != want:
                r['mismatch'] = tr('The pad kept different light settings')
            return r
        self._light = dict(want)
        self.stateChanged.emit()
        self._submit(job, 'Lights saved')

    @Slot(int, int, int, int, int)
    def setLed(self, zone, index, h, s, v):
        """index -1 = every LED of the zone."""
        n = next((c for z, _, c in ZONES if z == zone), 4)
        cur = list(self._zones.get(zone, [(0, 0, 0)] * 4))
        cur += [(0, 0, 0)] * (4 - len(cur))
        hsv = (max(0, min(255, h)), max(0, min(100, s)), max(0, min(100, v)))
        for i in (range(n) if index < 0 else [index]):
            cur[i] = hsv
        self._zones[zone] = cur
        self.stateChanged.emit()

        def job(t):
            t.set_light_color(zone, cur[:4])
            t.save()
            time.sleep(0.15)
            got = t.get_light_color(zone)
            r = {'state': {'zones': {zone: got}}}
            if not all(abs(g[0] - w[0]) <= 2 and g[1:] == w[1:] for g, w in zip(got[:n], cur[:n])):
                r['mismatch'] = tr('The pad stored a different colour')
            return r
        self._submit(job, 'Colour saved')

    @Slot(int)
    def setLayout(self, layout):
        def job(t):
            t.set_layout(layout)
            t.save()
            time.sleep(0.15)
            return {'state': {'layout': t.get_layout()}}
        self._layout = layout
        self.stateChanged.emit()
        self._submit(job, 'Button layout saved')

    @Slot(str, list, bool, bool, int)
    def setMacro(self, key, steps, hold, loop, loop_time):
        """steps: [{kind, names, hold, delay}] as the UI edits them."""
        if key not in p.MACRO_KEYS:
            return
        seq, t0 = [], 0
        for s in steps[:p.MACRO_MAX_STEPS]:
            names = [n for n in (s.get('names') or []) if n]
            if not names:
                continue
            h = max(10, int(s.get('hold', 60)))
            seq.append((s.get('kind', 'pad'), names, t0, t0 + h))
            t0 += h + max(0, int(s.get('delay', 40)))
        try:
            for kind, names, _, _ in seq:
                p.encode_output(kind, names)
        except p.ProtocolError as e:
            self.message.emit(str(e), True)
            return

        def job(t):
            if seq:
                t.set_macro(key, seq, hold_to_trigger=hold, loop=loop, loop_time_ms=loop_time)
            else:
                t.clear_macro(key)
            t.save()
            time.sleep(0.15)
            remap = t.get_remap(key)
            got = self._read_macro(t, key, remap)
            r = {'state': {'macros': {key: got}, 'remaps': {key: remap}}}
            if len(got['steps']) != len(seq):
                r['mismatch'] = tr('Macro read back with a different number of steps')
            return r
        self._submit(job, 'Macro saved' if seq else 'Macro cleared')

    @Slot(str)
    def clearMacro(self, key):
        self.setMacro(key, [], False, False, 0)

    @Slot(str, str, list, bool, int)
    def setRemap(self, key, kind, names, toggle, turbo):
        names = [n for n in names if n]
        try:
            if kind != 'pad' or names:
                p.encode_output(kind, names)
        except p.ProtocolError as e:
            self.message.emit(str(e), True)
            return

        def job(t):
            if key in p.MACRO_KEYS:
                t.request(0x01, 0x01, bytes([p.KEYS[key], 0xFF]) + bytes(14))
            t.set_key_mapping(key, names, toggle=toggle, turbo=turbo, kind=kind)
            t.save()
            time.sleep(0.15)
            got = t.get_remap(key)
            st = {'remaps': {key: got}}
            if key in p.MACRO_KEYS:
                st['macros'] = {key: self._read_macro(t, key, got)}
            return {'state': st}
        self._submit(job, 'Button saved')

    @Slot(str)
    def resetRemap(self, key):
        self.setRemap(key, 'pad', [key], False, 0)

    @Slot('QVariantMap')
    def setMotion(self, m):
        want = dict(self._motion)
        want.update({k: m[k] for k in m})

        def job(t):
            cur = t.get_motion()
            cur.update({k: v for k, v in want.items() if k in cur and k != '_curve_raw'})
            t.set_motion(cur)
            t.save()
            time.sleep(0.15)
            return {'state': {'motion': {k: v for k, v in t.get_motion().items() if k != '_curve_raw'}}}
        self._motion = want
        self.stateChanged.emit()
        self._submit(job, 'Gyro settings saved')

    @Slot(int, int)
    def setVibration(self, left, right):
        # the pad stores 5 levels (0/25/50/75/100 %)
        snap = lambda v: max(0, min(100, int(round(v / 25.0)) * 25))  # noqa: E731
        want = (snap(left), snap(right))
        self._vib = list(want)
        self.stateChanged.emit()

        def job(t):
            t.set_vibrate_level(*want)
            t.save()
            time.sleep(0.15)
            got = t.get_vibrate_level()
            r = {'state': {'vib': list(got)}}
            if tuple(got) != want:
                r['mismatch'] = tr('The pad kept a different vibration level')
            return r
        self._submit(job, 'Vibration level saved')

    @Slot()
    def testRumble(self):
        def job(t):
            t.vibrate_test(200, 200)
            time.sleep(0.6)
            t.vibrate_test(0, 0)
        self._submit(job)

    # ---- recording a macro from the pad itself -----------------------------
    REC_BUTTONS = ['A', 'B', 'X', 'Y', 'LB', 'RB', 'LT', 'RT', 'L3', 'R3', 'VIEW', 'MENU',
                   'UP', 'DOWN', 'LEFT', 'RIGHT']

    @Slot(str)
    def startRecord(self, key):
        if self._recording or not self._present:
            return
        self._recording = key
        self._rec_stop.clear()
        self.recordingChanged.emit()
        bits = {n: p.STATE_BITS[n] for n in self.REC_BUTTONS}
        home_byte, home_bit = p.STATE_BITS['HOME']

        def job(t):
            t.set_gamepad_state_report(1)
            events, prev, t0 = [], frozenset(), None
            end = time.time() + 30
            try:
                while time.time() < end and not self._rec_stop.is_set():
                    try:
                        r = os.read(t.fd, 64)
                    except BlockingIOError:
                        time.sleep(0.002)
                        continue
                    if r[:4] != p.STATE_HEADER:
                        continue
                    e = r[4:]
                    if e[home_byte] >> home_bit & 1:  # HOME ends the recording
                        break
                    cur = frozenset(n for n, (i, b) in bits.items() if e[i] >> b & 1)
                    now = time.time()
                    if cur != prev:
                        if t0 is None:
                            t0 = now
                        events.append((int((now - t0) * 1000), cur))
                        prev = cur
            finally:
                t.set_gamepad_state_report(0)
            if prev:                         # still held when the recording stopped
                events.append((int((time.time() - t0) * 1000), frozenset()))
            out = steps_from_events(events)
            return {'recorded': (key, out)}
        self._submit(job, '')

    @Slot()
    def stopRecord(self):
        self._rec_stop.set()
