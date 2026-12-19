"""
GameSir Cyclone 2 - Qt/QML bridge
=================================
The single QObject that QML talks to. It owns NO protocol logic: it polls the
shared `state` dict (filled by the reader thread) on a QTimer and republishes it
as Qt properties/signals, and forwards user actions to the existing command
layer (`gamesir_control`). Everything reverse-engineered stays in its own module
and is reused verbatim.

Two cadences:
  * input  (~60 Hz) - sticks/triggers/buttons, for a fluid live controller view.
  * status (~4  Hz) - connection, battery, profile, firmware, mode warning.
"""

import copy
import json
import os
import re
import threading
import time

from PySide6.QtCore import QObject, Signal, Property, Slot, QTimer, QSettings

from gs_state import state, EXTRA_BTNS
import vendors.gamesir.control as control
import vendors.gamesir.models.cyclone2.led as led
import vendors.gamesir.models.g7_8k.led as led8k
import vendors.gamesir.motion as motion
import vendors.gamesir.macro as macro
import vendors.gamesir.config as cfg
from vendors.gamesir.models.g7pro import protocol as g7pro
from vendors.gamesir.models.g7pro import handoff as g7handoff
from vendors.gamesir.models.g7se import protocol as g7se
from vendors.gamesir.models.supernova import editor as sn_editor
from vendors.gamesir.models.supernova import protocol as supernova
import controller_profile as profiles
import kf_cache
import kwin
import vendors.gamesir.models.cyclone2.factory as factory
import backup
import register_transaction
import button_capture
import report_timing
import save_names

from PySide6.QtCore import QUrl


def _keyframe_lighting():
    """True only when the connected controller uses the Cyclone keyframe/palette
    RGB that the `gamesir_led` module speaks. Every led.* write goes through the
    two helpers below, so this is the single choke point that stops Cyclone LED
    commands from ever reaching a model with a different lighting layout (e.g. the
    8K's bank-0x20 mode/brightness/home-ring) and corrupting it."""
    return (profiles.is_recognized()
            and profiles.active().lighting_style == 'cyclone_keyframe')


def _lighting_feature(name):
    """Whether the active keyframe-lighting model has an optional sub-feature
    ('lighting_power' / 'lighting_slot_select' / 'lighting_playback').

    The Kaleid shares the Cyclone's lighting RECORD format exactly but has none
    of the three -- its 0x0000 selector is a read-back, its power block reads all
    zeros, and the pause command was never tried on it -- so a shared format is
    not a shared feature set, and each led.* call that drives one has to ask."""
    return _keyframe_lighting() and getattr(profiles.active(), name)


def _led_async(fn, *args):
    """Every led.* write is fire-and-forget; run it off the Qt thread."""
    if not _keyframe_lighting():
        return
    threading.Thread(target=lambda: fn(*args), daemon=True).start()


# Friendly key -> (ControllerProfile address-attribute, review-label) for the
# scalar config fields the Sticks/Triggers/Vibration pages edit. Labels are the
# same across models; the actual register ADDRESS is resolved per active profile
# in GamesirBridge._apply_profile (so a G7 uses G7 addresses, Cyclone uses its).
_SCALAR_FIELDS = {
    'st_dz_min':  ('ST_DZ_MIN',  'Left stick deadzone min'),
    'st_dz_max':  ('ST_DZ_MAX',  'Left stick deadzone max'),
    'st_adz_min': ('ST_ADZ_MIN', 'Left stick anti-deadzone min'),
    'st_adz_max': ('ST_ADZ_MAX', 'Left stick anti-deadzone max'),
    'rs_dz_min':  ('RS_DZ_MIN',  'Right stick deadzone min'),
    'rs_dz_max':  ('RS_DZ_MAX',  'Right stick deadzone max'),
    'rs_adz_min': ('RS_ADZ_MIN', 'Right stick anti-deadzone min'),
    'rs_adz_max': ('RS_ADZ_MAX', 'Right stick anti-deadzone max'),
    'lt_dz_min':  ('LT_DZ_MIN',  'LT deadzone min'),
    'lt_dz_max':  ('LT_DZ_MAX',  'LT deadzone max'),
    'lt_adz_min': ('LT_ADZ_MIN', 'LT anti-deadzone min'),
    'lt_adz_max': ('LT_ADZ_MAX', 'LT anti-deadzone max'),
    'rt_dz_min':  ('RT_DZ_MIN',  'RT deadzone min'),
    'rt_dz_max':  ('RT_DZ_MAX',  'RT deadzone max'),
    'rt_adz_min': ('RT_ADZ_MIN', 'RT anti-deadzone min'),
    'rt_adz_max': ('RT_ADZ_MAX', 'RT anti-deadzone max'),
    'vib_l':      ('VIB_L',      'Vibration L'),
    'vib_r':      ('VIB_R',      'Vibration R'),
}
# The deadzone / anti-deadzone scalar keys (everything except vibration). On a
# dz_wide model (8K) these encode as 16-bit big-endian percent×10 instead of a
# plain byte; vibration/poll stay single-byte on every model.
_WIDE_SCALAR_KEYS = {k for k in _SCALAR_FIELDS if k not in ('vib_l', 'vib_r')}
_CURVE_FIELDS = {'st': 'ST_CURVE', 'rs': 'RS_CURVE', 'lt': 'LT_CURVE', 'rt': 'RT_CURVE'}
_TRAJ_FIELDS = {'st': 'ST_TRAJ', 'rs': 'RS_TRAJ'}
_HAIR_FIELDS = {'lt': 'LT_HAIR', 'rt': 'RT_HAIR'}


def _hex(rgb):
    return '#%02X%02X%02X' % (rgb[0] & 0xFF, rgb[1] & 0xFF, rgb[2] & 0xFF)


def _rgb(hexstr):
    h = hexstr.lstrip('#')
    return [int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)]


def _resample_points(pts, n):
    """Resample a list of (x,y) curve control points to exactly n points, linearly
    interpolating y at n evenly-spaced x positions across the input range. Lets the
    3-point custom-curve editor drive a 5-point (8K stick) block without corrupting
    its length."""
    pts = sorted(((int(x), int(y)) for x, y in pts), key=lambda p: p[0])
    if len(pts) < 2:
        pts = [(0, 0), (255, 255)]
    x0, xN = pts[0][0], max(pts[-1][0], pts[0][0] + 1)
    out = []
    for i in range(n):
        x = round(x0 + (xN - x0) * i / (n - 1))
        y = pts[-1][1]
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            if ax <= x <= bx:
                y = ay if bx == ax else ay + (by - ay) * (x - ax) / (bx - ax)
                break
        out.append((max(0, min(255, x)), max(0, min(255, round(y)))))
    return out


class GamesirBridge(QObject):
    # --- change signals (one per property group QML binds to) ---------------
    inputChanged = Signal()
    buttonTransition = Signal(str, bool, float)
    buttonCaptureOverflow = Signal()
    statusChanged = Signal()
    lightsChanged = Signal()
    lightingLoaded = Signal()       # fired when a slot's lighting is read back
    light8kLoaded = Signal()        # 8K simple lighting read back (bank 0x20)
    motionLoaded = Signal()         # 8K motion (Aim/Tilt) read back (profile bank)
    motionSensorsChanged = Signal()
    macroLoaded = Signal()          # per-paddle macros read back (profile bank)
    mouseModeChanged = Signal()
    configLoaded = Signal()         # fired when a profile's config is read back
    pendingChanged = Signal()       # number of queued (unsaved) config edits
    applyStatusChanged = Signal()   # read-back verification of the last Apply
    controllerChanged = Signal()    # detected controller model (Cyclone/G7) changed
    controllersChanged = Signal()   # the set of connected controllers changed
    demoModeChanged = Signal()      # demo mode toggled on/off
    pollRateStateChanged = Signal()
    stickResolutionChanged = Signal()
    backupBusyChanged = Signal()
    backupProgress = Signal(int, int)   # done, total
    backupStatus = Signal(bool, str)    # ok, message
    rumbleTestStatus = Signal(bool, str)
    fwProgress = Signal(str)            # phase text (Entering loader / Writing / …)
    fwVersionsChanged = Signal()        # library changed (e.g. after a backup)
    diagChanged = Signal()              # diagnostics report text / busy changed
    _diagDone = Signal(str)             # worker thread -> GUI (queued delivery)

    def __init__(self, parent=None):
        super().__init__(parent)
        for signal in (self.configLoaded, self.pendingChanged, self.statusChanged,
                       self.controllerChanged, self.controllersChanged,
                       self.backupBusyChanged):
            signal.connect(self.pollRateStateChanged.emit)
        for signal in (self.configLoaded, self.pendingChanged, self.controllerChanged):
            signal.connect(self.stickResolutionChanged.emit)
        # Cached snapshots so we only emit when something actually changes
        # (avoids waking every QML binding 60x/s for nothing).
        self._input_sig = None
        self._status_sig = None
        self._controllers_sig = None

        led.swap_home_profile = QSettings().value('lighting/swapHomeProfile', False, bool)
        # Per-zone display colors for the controller render. Driven by the Lights
        # page; seeded from each zone's factory default so the render looks lit.
        self._light_colors = [_hex(d) for d in led.light_defaults()]
        self._brightness = 100      # 0..100 (device byte range is 0..0x64 == 100)
        self._speed = 10            # 1..20 UI (higher = faster)

        # Lighting read-back: pull the active slot's real state off the device so
        # the Lights page opens reflecting reality (mirrors the Dear PyGui app's
        # auto-load: load once per active-slot change, gathered across polls).
        self._loaded_led_slot = None
        self._led_loading = None        # slot awaiting replies, or None
        self._audio_reactive = False
        self._pickup_wake = False
        self._sleep_label = '10 min'
        self._loaded_frames = []        # list of frames, each = 4 hex strings

        # Lighting is STAGED like every other page: an edit becomes a pending
        # entry keyed ('light', addr) against the bytes last read from the pad,
        # and Save writes it through the same verified path. _light_loaded holds
        # those read-back bytes (bank 0x20 addr -> list). _light_keys is the set
        # of lighting entries pending at the last look, so anything that clears
        # them (Discard, a profile reload, a device switch) puts the page back to
        # what the pad holds -- see _on_pending_changed.
        self._light_loaded = {}
        self._light_keys = set()
        self._led_rec_slot = None       # slot whose record _light_loaded holds

        # Per-profile config read-back + staged edits (Sticks/Triggers/Vibration).
        self._loaded_profile = None
        self._config_loading = None     # bank awaiting replies, or None
        self._config_loading_gen = None
        self._config_generation = None
        self._config = {}               # friendly key -> loaded value
        self._pending = {}              # addr -> {'data','label','display'}
        self._apply_status = ''         # transient Apply read-back result (UI hint)
        self._g7_dock = None
        self._g7_dock_loading = False
        self._diag_report = ''          # last diagnostics report text
        self._diag_busy = False
        self._diagDone.connect(self._on_diag_done)
        self._backup_busy = False
        self._walking = False           # a backup/restore/reset is switching profiles
        self._trigger_rumble_session = None
        self._report_timing = report_timing.TimingTest()
        self.pendingChanged.connect(self._on_pending_changed)

        # 8K simple lighting (bank 0x20). Loaded once per connection and again
        # after a Save; edits are staged like the Cyclone's (see _light_loaded).
        self._l8 = {}
        self._l8_loaded = False
        self._l8_loading = False
        self._l8_prof = None        # the profile whose ring record the page shows

        # 8K motion (gyro Aim/Tilt), per-profile bank. Loaded once per profile.
        # Edits are STAGED like every other config page (Save / Discard): the
        # setters update self._m so the page shows the staged value, and
        # self._m_loaded keeps what was last read from the pad so Discard can
        # put the page back. Motion used to write on every click, the one page
        # (with Macros) where "nothing changes until you Save" wasn't true.
        self._m = {}
        self._m_loaded = {}
        self._m_dirty = False
        self._m_init = {}               # section -> staged full block (blank-block repair)
        self._m_profile = None          # profile the loaded motion state belongs to
        self._m_loading = False
        self._motion_sensors = {'available': False, 'gyro': [], 'accel': []}

        # per-paddle macros, per-profile bank. Loaded once per profile.
        self._macros = {}               # paddle name -> {enable, events}
        self._macro_profile = None
        self._macro_loading = False

        # Which controller's register map we address. Follows the connected
        # controller (Cyclone/G7); the address maps below are rebuilt on change.
        # `_driving` tracks the exact physical unit whose vendor session is OPEN
        # (state['driving']), so a switch between two identical-model controllers
        # still drops the prior unit's staged/loaded config -- and does so only
        # once the reader has actually rebound, not when the picker changes.
        self._controller = None
        self._controller_bcd = None
        self._driving = None
        # Super Nova config arrives from a worker thread as (gen, config, error);
        # the config poll picks it up on the GUI thread.
        self._sn_loaded = None
        # Super Nova battery refresh (_poll_supernova_battery): one get_device_info
        # at a time, never while an Apply is writing.
        self._sn_applying = False
        self._sn_battery_busy = False
        self._sn_battery_at = 0.0       # monotonic time of the last refresh
        self._sn_battery_for = None     # unit it counts for; a new one restarts it
        self._apply_profile(profiles.active())

        self._input_timer = QTimer(self)
        self._input_timer.setInterval(16)        # ~60 Hz
        self._input_timer.timeout.connect(self._poll_input)
        self._input_timer.start()

        self._sensor_timer = QTimer(self)
        self._sensor_timer.setInterval(50)  # 20 Hz; separate from controller redraws
        self._sensor_timer.timeout.connect(self._poll_sensors)
        self._sensor_timer.start()

        self._status_timer = QTimer(self)
        self._status_timer.setInterval(250)      # 4 Hz
        self._status_timer.timeout.connect(self._poll_status)
        self._status_timer.timeout.connect(self._poll_supernova_battery)
        self._status_timer.start()

        self._light_timer = QTimer(self)
        self._light_timer.setInterval(120)       # gather record/config read chunks
        self._light_timer.timeout.connect(self._poll_status)
        self._light_timer.timeout.connect(self._poll_registers)
        self._light_timer.start()

    def _apply_profile(self, prof):
        """Bind the register-address maps to `prof` (the active controller). Only
        fields the model actually has are included (None addresses are dropped),
        so a controller lacking a field simply can't edit it."""
        self._prof = prof
        self._se_rates = {}
        self._se_rate_scope = None
        self._se_rate_deadline = None
        g = lambda a: getattr(prof, a)
        self._scalars = {k: (g(a), lbl) for k, (a, lbl) in _SCALAR_FIELDS.items()
                         if g(a) is not None}
        self._curve_addr = {k: g(a) for k, a in _CURVE_FIELDS.items() if g(a) is not None}
        self._traj_addr = {k: g(a) for k, a in _TRAJ_FIELDS.items() if g(a) is not None}
        self._hair_addr = {k: g(a) for k, a in _HAIR_FIELDS.items() if g(a) is not None}
        self._addr_to_scalar = {addr: key for key, (addr, _l) in self._scalars.items()}
        self._addr_to_curve = {addr: side for side, addr in self._curve_addr.items()}
        self._addr_to_traj = {addr: side for side, addr in self._traj_addr.items()}
        self._addr_to_hair = {addr: side for side, addr in self._hair_addr.items()}
        self._addr_to_remap = {addr: name for name, addr in prof.REMAP_SLOTS}
        self._remap_addr = {name: addr for name, addr in prof.REMAP_SLOTS}
        self._continuous_addr = dict(prof.CONTINUOUS_TRIGGER_SLOTS)
        self._addr_to_continuous = {addr: name for name, addr in prof.CONTINUOUS_TRIGGER_SLOTS}

    # ------------------------------------------------------------------ polls
    def _poll_input(self):
        events, overflow = button_capture.drain()
        for key, down, when in events:
            self.buttonTransition.emit(key, down, when)
        if overflow:
            self.buttonCaptureOverflow.emit()
        sig = (state['lx'], state['ly'], state['rx'], state['ry'],
               state['lt'], state['rt'], state['dpad'],
               state['a'], state['b'], state['x'], state['y'],
               state['lb'], state['rb'], state['ls'], state['rs'],
               state['view'], state['menu'],
               *(state[k] for k in EXTRA_BTNS))
        if sig != self._input_sig:
            self._input_sig = sig
            self.inputChanged.emit()

    def _poll_status(self):
        # Model changed (Cyclone <-> G7 <-> none): rebuild the register-address
        # map and refresh the model-level properties bound to controllerChanged
        # (poll rates, remap sources).
        # SE configuration capabilities can change between two units of the
        # same model, so firmware changes must refresh controller bindings too.
        bcd = state.get('usb_bcd') if profiles.active() is profiles.G7_SE else None
        if state['controller'] != self._controller or bcd != self._controller_bcd:
            self._controller = state['controller']
            self._controller_bcd = bcd
            self._apply_profile(profiles.active())
            self.controllerChanged.emit()

        if state.get('edit_profile') is None and state.get('profile'):
            state['edit_profile'] = state['profile']

        # Driving session changed: a different physical unit's vendor channel is
        # now open (or none). Drop every per-unit cache so nothing from one unit
        # is shown or written against another; the pollers re-read for the newly
        # bound unit. We key on `driving` (the OPEN session, published by the
        # reader) rather than `selected` (the DESIRED unit) so the reset lands
        # when the reader actually rebinds -- keying on `selected` reset ~1s too
        # early, racing the still-open previous unit's session.
        if state['driving'] != self._driving:
            self._driving = state['driving']
            self._reset_device_caches()

        sig = (state['connected'], state['mode_ok'], state['battery'],
               state['charging'], state['profile'], state.get('edit_profile'), state['led_slot'],
               state['firmware'], state['controller'], state['wired'],
               state.get('access'), state.get('config_claimed'), state.get('config_status'),
               state.get('g7_pad_absent'))
        if sig != self._status_sig:
            self._status_sig = sig
            self.statusChanged.emit()

        # live/wired are part of the signature: a pad powering on or off changes
        # only those, and the picker must repaint its status + icon when it does.
        csig = (tuple((c['id'], c['name'], c.get('live'), c.get('wired'))
                      for c in state['controllers']),
                state['selected'])
        if csig != self._controllers_sig:
            self._controllers_sig = csig
            self.controllersChanged.emit()

    SN_BATTERY_INTERVAL = 60.0          # s; each read blocks on the pad's reply

    def _poll_supernova_battery(self):
        """Refresh a Super Nova's battery from get_device_info once a minute.
        The reader sets the first value from its session check; this keeps it
        current. Read-only, on a worker thread (the request blocks on the pad),
        pinned to the session generation, skipped while an Apply or a config
        load is talking to the pad. A failed read keeps the last value."""
        if (state.get('demo') or self._prof is None
                or self._prof.write_style != 'supernova'
                or not state.get('driving') or state['driving'] != state['selected']
                or self._sn_applying or self._sn_battery_busy
                or self._config_loading is not None):
            return
        now = time.monotonic()
        if state['driving'] != self._sn_battery_for:
            # A fresh session: the reader just read it from its own check.
            self._sn_battery_for, self._sn_battery_at = state['driving'], now
            return
        if now - self._sn_battery_at < self.SN_BATTERY_INTERVAL:
            return
        self._sn_battery_at = now
        self._sn_battery_busy = True
        gen, driving = control.generation(), state['driving']

        def run():
            try:
                info = control.supernova_request('get_device_info', gen=gen)
                pct, charging = supernova.battery_from_info(info)
                if gen == control.generation() and state.get('driving') == driving:
                    state['battery'] = pct           # None = no reading
                    state['charging'] = charging
            except Exception:
                pass                    # keep the last value; next tick retries
            finally:
                self._sn_battery_busy = False
        threading.Thread(target=run, daemon=True).start()

    def _poll_sensors(self):
        gyro, accel = state.get('gyro'), state.get('accel')
        stamp = state.get('imu_time', 0.0)
        available = bool(
            profiles.is_recognized() and profiles.active() is self._prof is profiles.G7_PRO
            and state.get('config_claimed') and state.get('driving') is not None
            and state['driving'] == state['selected']
            and gyro is not None and accel is not None
            and stamp > 0 and 0 <= time.monotonic() - stamp <= 0.5)
        values = {'available': available, 'gyro': list(gyro) if available else [],
                  'accel': list(accel) if available else []}
        if values != self._motion_sensors:
            self._motion_sensors = values
            self.motionSensorsChanged.emit()

    def _reset_device_caches(self):
        """Forget the previously-driven unit's config + lighting so nothing from
        one controller is shown or written against another after a switch. The
        pollers re-read for the newly-bound unit; the load signals fire so the
        editor/lighting pages clear to a neutral state immediately instead of
        lingering on the old unit's values until the re-read lands (which, for a
        unit whose registers we can't read -- G7/unrecognised/absent -- is never).
        Lighting resets to the same defaults __init__ seeds, so the render never
        shows one unit's colors/effect on another."""
        # lighting read-back first, so the pending clear below can't "revert"
        # the page to the previous unit's bytes
        self._light_loaded = {}
        self._light_keys = set()
        self._led_rec_slot = None
        # config editor
        self._se_rates = {}
        self._se_rate_scope = None
        self._se_rate_deadline = None
        self._loaded_profile = None
        self._config_loading = None
        self._config_loading_gen = None
        self._config_generation = None
        self._config = {}
        self._g7_dock = None
        self._g7_dock_loading = False
        if self._pending:
            self._pending = {}
            self.pendingChanged.emit()
        self.configLoaded.emit()
        # 8K simple lighting: force a reload for the newly-bound unit
        self._l8 = {}
        self._l8_loaded = False
        self._l8_loading = False
        self._l8_prof = None
        self.light8kLoaded.emit()
        # 8K motion: force a reload for the newly-bound unit / profile
        self._m = {}
        self._m_loaded = {}
        self._m_dirty = False
        self._m_init = {}
        self._m_profile = None
        self._m_loading = False
        self.motionLoaded.emit()
        # macros: force a reload for the newly-bound unit / profile
        self._macros = {}
        self._macro_profile = None
        self._macro_loading = False
        self.macroLoaded.emit()
        # lighting
        self._loaded_led_slot = None
        self._led_loading = None
        self._loaded_frames = []
        # re-seeded from the newly bound model: the light COUNT is per model too
        self._light_colors = [_hex(d) for d in led.light_defaults()]
        self._brightness = 100
        self._speed = 10
        self._audio_reactive = False
        self._pickup_wake = False
        self._sleep_label = '10 min'
        self.lightsChanged.emit()
        self.lightingLoaded.emit()

    def _poll_registers(self):
        """Load whatever page data the active profile/slot still needs. Paused while
        a backup, restore or reset walks the pad through its profiles: each switch
        would queue this profile's reads, wiping values the walk already has, and
        any left when it moves on are never answered and block the queue (#99)."""
        if self._walking:
            return
        self._poll_lighting()
        self._poll_lighting_8k()
        self._poll_motion()
        self._poll_macro()
        self._poll_config()
        self._poll_se_rates()

    def _poll_lighting(self):
        """Read the active lighting slot's real state once, whenever the active
        slot first appears or changes. Reads queue on the reader thread and land
        over several polls; we publish once every chunk + power byte is in."""
        if not _keyframe_lighting():
            return          # unrecognised/absent, or a model whose lighting isn't
                            # the Cyclone keyframe layout (led.* would misread it)
        if state['driving'] != state['selected']:
            return          # selected unit's vendor session not bound yet (or an
                            # evdev model with no vendor channel): don't read
        slot = state['led_slot']
        power = _lighting_feature('lighting_power')
        if (slot is not None and 0 <= slot <= 3
                and slot != self._loaded_led_slot and self._led_loading is None):
            self._loaded_led_slot = slot
            reads = led.record_read_fields(slot, self._prof.read_chunk)
            if power:
                reads = reads + [
                    (led.LED_BANK, led.AUDIO_REACTIVE, 1),
                    (led.LED_BANK, led.PICKUP_WAKE, 1),
                    (led.LED_BANK, led.SLEEP_TIMEOUT, 1),
                ]
            control.request_regs(reads)
            self._led_loading = slot

        slot = self._led_loading
        if slot is None:
            return
        recvals = {addr: control.reg_result(bank, addr)
                   for bank, addr, _ln in led.record_read_fields(
                       slot, self._prof.read_chunk)}
        if any(v is None for v in recvals.values()):
            return                              # still waiting on replies
        if power:
            audio = control.reg_result(led.LED_BANK, led.AUDIO_REACTIVE)
            pickup = control.reg_result(led.LED_BANK, led.PICKUP_WAKE)
            sleep = control.reg_result(led.LED_BANK, led.SLEEP_TIMEOUT)
            if audio is None or pickup is None or sleep is None:
                return
            self._light_loaded[led.AUDIO_REACTIVE] = [audio[0]]
            self._light_loaded[led.PICKUP_WAKE] = [pickup[0]]
            self._light_loaded[led.SLEEP_TIMEOUT] = [sleep[0]]

        self._led_loading = None
        record = led.stitch_record(slot, recvals, self._prof.read_chunk)
        if record is None:
            return
        self._light_loaded[led.record_addr(slot)] = list(record)
        self._led_rec_slot = slot
        self._lighting_ui_from_staged()   # the pad's state plus anything staged

    def _staged_light(self, addr):
        """Bytes at bank-0x20 `addr` as the page should show them: what was read
        from the pad, overlaid with a staged edit if there is one."""
        base = self._light_loaded.get(addr)
        if base is None:
            return None
        out = list(base)
        r = self._pending.get(('light', addr))
        if r is not None:
            out[:len(r['data'])] = r['data']
        return out

    def _lighting_ui_from_staged(self):
        """Rebuild the lighting page's state from the staged bytes and tell QML."""
        if self._is_8k_lighting():
            prof = self._l8_prof or 1
            vals = {a: self._staged_light(a) for _b, a, _ln in led8k.read_fields(prof)}
            if all(v is not None for v in vals.values()):
                self._l8 = self._decode_l8(vals, prof)
                self.light8kLoaded.emit()
            return
        slot = self._led_rec_slot
        record = self._staged_light(led.record_addr(slot)) if slot is not None else None
        if record is None:
            return
        decoded = led.decode_record(record)
        self._speed = decoded['speed']
        self._brightness = decoded['brightness']
        count = max(1, decoded['count'])
        self._loaded_frames = [[_hex(c) for c in fr] for fr in decoded['frames'][:count]]
        if self._loaded_frames:
            self._light_colors = list(self._loaded_frames[0])
        if _lighting_feature('lighting_power'):
            for addr, attr, conv in ((led.AUDIO_REACTIVE, '_audio_reactive', bool),
                                     (led.PICKUP_WAKE, '_pickup_wake', bool),
                                     (led.SLEEP_TIMEOUT, '_sleep_label', led.sleep_label)):
                v = self._staged_light(addr)
                if v is not None:
                    setattr(self, attr, conv(v[0]))
        self.lightsChanged.emit()
        self.lightingLoaded.emit()

    def _on_pending_changed(self):
        """Lighting edits that left the pending list without being saved (Discard,
        a profile reload, a device switch) take the page back to the pad's state.
        _stage_light updates _light_keys itself, so a user's own edit -- including
        one that lands back on the pad's value -- never triggers this."""
        cur = {k for k in self._pending if isinstance(k, tuple) and k[:1] == ('light',)}
        gone = self._light_keys - cur
        self._light_keys = cur
        if gone:
            self._lighting_ui_from_staged()

    def _drop_profile_pending(self):
        """Discard staged PROFILE edits (a profile switch, reload or reset), but
        keep staged lighting: it's global, not part of any profile -- except the
        8K's ring records, one per profile (P1..P4 below 0x80): only the record
        of the profile now edited stays (a reload of the same profile keeps its
        ring edits; a switch drops the old profile's)."""
        ring_end, mine = 0, range(0)
        if self._is_8k_lighting():
            ring_end = led8k.RECORD_LEN * len(led8k.PROFILES)
            base = led8k.record_base(state.get('edit_profile') or state.get('profile'))
            mine = range(base, base + led8k.RECORD_LEN)
        keep = {k: r for k, r in self._pending.items()
                if r.get('kind') == 'lighting' and (r['addr'] >= ring_end or r['addr'] in mine)}
        if len(keep) != len(self._pending):
            self._pending = keep
            self.pendingChanged.emit()

    def _stage_light(self, addr, data, label, display):
        """Stage bank-0x20 bytes at `addr` for Save. Lands back on the pad's value
        = no change (the entry is dropped), so the badge counts real edits only."""
        if not profiles.is_recognized():
            return False
        base = self._light_loaded.get(addr)
        if base is None:
            self._set_apply_status('Lighting is still being read from the controller; try again in a moment')
            return False
        data = list(data)
        key = ('light', addr)
        if base[:len(data)] == data:
            self._pending.pop(key, None)
        else:
            self._pending[key] = {'addr': addr, 'bank': led.LED_BANK, 'data': data,
                                  'label': label, 'display': display, 'kind': 'lighting'}
        self._light_keys = {k for k in self._pending
                            if isinstance(k, tuple) and k[:1] == ('light',)}
        self.pendingChanged.emit()
        return True

    def _is_8k_lighting(self):
        return (profiles.is_recognized()
                and profiles.active().lighting_style == 'simple_8k')

    def _poll_lighting_8k(self):
        """Load the 8K's bank-0x20 lighting/device settings once per connection,
        and again after a Save (which clears _l8_loaded). Staged edits overlay
        the read-back, so a re-read never clobbers one."""
        if not self._is_8k_lighting() or state['driving'] != state['selected']:
            return
        # Each profile has its own ring record: re-read when the edited profile
        # changes, so the page always shows (and edits) the selected profile's.
        prof = state.get('edit_profile') or state.get('profile')
        prof = prof if prof in led8k.PROFILES else 1
        if self._l8_loaded and not self._l8_loading and prof != self._l8_prof:
            self._l8_loaded = False
        if not self._l8_loaded and not self._l8_loading:
            self._l8_prof = prof
            control.request_regs(led8k.read_fields(prof))
            self._l8_loading = True
        if not self._l8_loading:
            return
        vals = {a: control.reg_result(b, a) for b, a, _ln in led8k.read_fields(self._l8_prof)}
        if any(v is None for v in vals.values()):
            return                                  # still waiting on replies
        self._l8_loading = False
        self._l8_loaded = True
        for addr, v in vals.items():
            self._light_loaded[addr] = list(v)
        self._lighting_ui_from_staged()

    @staticmethod
    def _decode_l8(vals, prof=1):
        """The 8K lighting page's state from its bank-0x20 bytes (prof's ring record)."""
        return {
            'mode':        led8k.mode_index(vals[led8k.mode_addr(prof)][0]),
            'bright':      vals[led8k.bright_addr(prof)][0],
            # [hue degrees 0..359, saturation 0..100] per quadrant (hue is 16-bit BE)
            'quads':       [[led8k.quad_hue(vals[a]), vals[a][2]] for a in led8k.home_q(prof)],
            'auto':        bool(vals[led8k.AUTO_ONOFF][0]),
            'sleep':       led8k.sleep_index(vals[led8k.SLEEP_TIMER][0]),
            'dock_mode':   min(vals[led8k.DOCK_MODE][0], 1),
            'dock_bright': vals[led8k.DOCK_BRIGHT][0],
        }

    def _stage8k(self, addr, data, label, display):
        """Stage an 8K lighting/device setting for Save (see _stage_light)."""
        if self._is_8k_lighting():
            self._stage_light(addr, data, label, display)

    def _has_motion(self):
        return profiles.is_recognized() and self._prof.has_motion

    def _poll_motion(self):
        """Load motion for the edited profile; edits wait for Save to Profile."""
        if not self._has_motion() or state['driving'] != state['selected']:
            return
        prof = state.get('edit_profile') or state['profile']
        bank = self._prof.profile_bank(prof)
        mp = self._mp()
        if bank is None or not mp:
            return
        if prof != self._m_profile and not self._m_loading and self._bank_ready(prof):
            control.request_regs([(bank, a, ln) for a, ln in motion.read_addrs(mp)])
            self._m_loading = True
            self._m_profile = prof
        if not self._m_loading:
            return
        vals = {a: control.reg_result(bank, a) for a, _ln in motion.read_addrs(mp)}
        if any(v is None for v in vals.values()):
            return                                  # still waiting on replies
        self._m_loading = False
        self._m = {name: motion.decode_section(mp, vals, off)
                   for name, off in motion.sections(mp)}
        self._m_loaded = copy.deepcopy(self._m)
        self._m_dirty = False
        self._m_init = {}
        self.motionLoaded.emit()

    def _write_motion(self, addr, data, label='Gyro', display=''):
        """STAGE a motion field for the next Save (it used to write immediately).
        Keyed by address like every staged edit, so repeated changes to one field
        -- or to a shared slot -- merge into a single write whose read-back
        verify expects the final value. Tagged kind='motion' so Apply doesn't
        fold it into the stick/trigger config cache, which matches by address."""
        if not self._has_motion():
            return
        if self._stage_into_block(addr, data):
            self._m_dirty = True
            return
        self._queue(addr, list(data), label, display, kind='motion')
        self._m_dirty = True

    def _stage_into_block(self, addr, data):
        """Blank-block repair (G7 Pro). If the section containing `addr` is blank
        on the pad -- or already being repaired in this batch -- fold the edit into
        a complete default block and stage that as ONE write, instead of a lone
        field the firmware would ignore. The section's model is re-decoded from
        the block so the page shows the defaults plus the edit, and the next edit
        lands in the same block. Returns False when the normal path applies."""
        mp = self._mp()
        blocks, n = mp.get('default_blocks'), mp.get('block_len')
        if not blocks or not n:
            return False
        for name, off in motion.sections(mp):
            base = mp['act_method'] + off
            if not base <= addr < base + n or name not in blocks:
                continue
            buf = self._m_init.get(name)
            if buf is None:
                if not motion.is_blank_section(mp, self._m_loaded.get(name)):
                    return False
                buf = bytearray(blocks[name])
                self._m_init[name] = buf
                # drop any single-field entries this block now supersedes
                for k in [k for k, r in self._pending.items()
                          if r.get('kind') == 'motion' and base <= r['addr'] < base + n]:
                    del self._pending[k]
            i = addr - base
            buf[i:i + len(data)] = bytes(data)[:n - i]
            self._m[name] = motion.decode_block(mp, name, off, buf)
            self._queue(base, list(buf), 'Gyro %s · Set up (blank on this controller)' % name,
                        'defaults + your changes', key=('motion_block', name), kind='motion')
            self.motionLoaded.emit()
            return True
        return False

    def _has_macros(self):
        return profiles.is_recognized() and self._prof.has_macros

    def _poll_macro(self):
        """Load every paddle's macro for the active profile, once per profile."""
        if not self._has_macros() or state['driving'] != state['selected']:
            return
        prof = state['profile']
        bank = self._prof.profile_bank(prof)
        if bank is None:
            return
        mx = self._prof.macro_max
        reads = [(bank, a, ln) for _n, base in self._prof.MACRO_SLOTS
                 for a, ln in macro.read_addrs(base, mx)]
        if prof != self._macro_profile and not self._macro_loading and self._bank_ready(prof):
            control.request_regs(reads)
            self._macro_loading = True
            self._macro_profile = prof
        if not self._macro_loading:
            return
        vals = {a: control.reg_result(b, a) for b, a, _ln in reads}
        if any(v is None for v in vals.values()):
            return
        self._macro_loading = False
        self._macros = {name: macro.decode(vals, base, mx)
                        for name, base in self._prof.MACRO_SLOTS}
        self.macroLoaded.emit()

    def _write_macro(self, base, data):
        """Profile-bank macro write with READ-BACK VERIFY + one retry.

        The controller silently drops commands that arrive back-to-back, and a
        dropped chunk used to persist as a half-written macro with no error
        (measured on-device: concurrent unserialized L4+R4 writes corrupted
        3/3 rounds — the "can't set both paddles' macros" field report).
        write_reg is now serialized at the source; this verify catches anything
        that still slips (heartbeat/read adjacency) instead of trusting fire-
        and-forget."""
        if not self._has_macros():
            return
        bank = self._prof.profile_bank(state['profile'])
        if bank is None:
            return
        style = self._prof.write_style
        gen = control.generation()
        payload = list(data)

        def verify():
            """Read the written range back (reader thread pumps the queued
            reads); True if it matches, None on timeout/rebind."""
            reads, off = [], 0
            while off < len(payload):
                ln = min(48, len(payload) - off)
                reads.append((bank, base + off, ln))
                off += ln
            control.request_regs(reads)
            deadline = time.time() + 2.5
            while time.time() < deadline:
                if gen != control.generation():
                    return None                       # device rebound — moot
                got = [control.reg_result(b, a) for b, a, _ln in reads]
                if all(g is not None for g in got):
                    flat = [x for g in got for x in g]
                    return flat[:len(payload)] == payload
                time.sleep(0.05)
            return None

        def run():
            for attempt in (1, 2):
                if not control.write_reg(bank, base, payload,
                                         write_style=style, gen=gen):
                    return                            # rebound/failed — don't retry blind
                ok = verify()
                if ok or ok is None:                  # verified, or unverifiable
                    return
                # mismatch: a chunk was dropped — retry once, then surface it
                if attempt == 2:
                    self._set_apply_status('⚠ macro write didn\'t stick — '
                                           'try that edit again')
        threading.Thread(target=run, daemon=True).start()

    def _se_settings_scope(self):
        return (control.generation(), state.get('selected'), state.get('driving'),
                state.get('edit_profile') or state.get('profile'), state.get('usb_bcd'))

    def _se_editable_session(self):
        edit = state.get('edit_profile') or state.get('profile')
        return (self._prof is profiles.G7_SE and profiles.active() is self._prof
                and self._se_configuration_supported() and not self._backup_busy
                and state.get('connected') and state.get('config_claimed')
                and self._driving == state.get('driving') == state.get('selected')
                and self._driving is not None and edit in g7se.PROFILE_BANKS
                and self._loaded_profile == edit and self._config_loading is None
                and self._config_generation == control.generation())

    def _se_rate_banks(self):
        return g7se.rate_banks(state.get('edit_profile') or state.get('profile'))

    def _poll_se_rates(self):
        # Independent of remap loading: a missing rate reply must not block L4/R4.
        if self._prof is not profiles.G7_SE or self._backup_busy:
            return
        scope = self._se_settings_scope()
        if scope != self._se_rate_scope or not self._se_editable_session():
            control.cancel_se_rate_reads()
            had_rate = 'poll' in self._config
            self._se_rates = {}
            self._se_rate_scope = None
            self._se_rate_deadline = None
            self._config.pop('poll', None)
            if had_rate:
                self.pollRateStateChanged.emit()
        if not self._se_editable_session():
            return
        if self._se_rate_scope is None:
            self._se_rate_scope = scope
            self._se_rate_deadline = time.monotonic() + 3
            control.request_regs([(bank, g7se.POLL_RATE, 1) for bank in self._se_rate_banks()])
        if self._se_rate_deadline is None:
            return
        values = {bank: control.reg_result(bank, g7se.POLL_RATE) for bank in self._se_rate_banks()}
        if any(value is None for value in values.values()):
            if time.monotonic() >= self._se_rate_deadline:
                control.cancel_se_rate_reads()
                self._se_rate_deadline = None  # retry on the next profile/session load
            return
        self._se_rate_deadline = None
        try:
            rates = {bank: g7se.decode_rate(value) for bank, value in values.items()}
        except ValueError:
            return  # unknown values cannot be safely restored; no rate edits
        self._se_rates = rates
        self._config['poll'] = next(iter(rates.values())) if len(set(rates.values())) == 1 else -1
        self.pollRateStateChanged.emit()

    def _bank_ready(self, prof):
        """Whether profile `prof`'s bank can be READ yet. On the Cyclone family a
        bank only answers while its profile is active, and clicking a profile
        sends the switch: reading before the pad confirms it would show the
        previous profile's settings under the new one's name. The G7 Pro and
        G7 SE read any bank directly."""
        if self._prof.write_style != 'cyclone':
            return True
        return control.profile_confirmed(prof)

    def _poll_config(self):
        """Read the selected profile's config once whenever the profile changes.
        Switching profiles discards any unsaved edits (mirrors the DPG app)."""
        if not profiles.is_recognized():
            return          # unrecognised/absent controller: don't read its regs
        if self._prof is profiles.G7_SE and not g7se.CONFIGURATION_VERIFIED:
            return
        if state['driving'] != state['selected']:
            return          # reader hasn't bound the selected unit's vendor
                            # session yet (or an evdev model, e.g. G7, that has no
                            # vendor read channel): don't read/attribute its regs
        prof = state.get('edit_profile') or state['profile']
        bank = self._prof.profile_bank(prof)
        if (bank is not None and prof != self._loaded_profile
                and self._config_loading is None and self._bank_ready(prof)):
            self._loaded_profile = prof
            if self._pending:
                self._drop_profile_pending()
            if self._prof.write_style == 'supernova':
                # No register reads on this pad: whole blocks, read and decoded
                # by its editor on a worker thread (each request blocks on the
                # pad's reply), pinned to this session's generation.
                gen = control.generation()
                self._config_loading_gen = gen
                self._config_loading = bank
                self._sn_loaded = None

                def load():
                    try:
                        config, _blocks = sn_editor.read_config(control.SuperNovaSession(gen))
                        self._sn_loaded = (gen, config, None)
                    except Exception as e:
                        self._sn_loaded = (gen, None, str(e))
                threading.Thread(target=load, daemon=True).start()
                return
            if self._prof is profiles.G7_PRO:
                reqs = g7pro.blob_requests(bank)
                if self._g7_dock is None and not self._g7_dock_loading:
                    reqs += g7pro.blob_requests(0x20, g7pro.DOCK_BLOB_SIZE)
                    self._g7_dock_loading = True
            else:
                # G7 SE 6.64: the profile fields are sliced out of one whole-bank read.
                reqs = [] if self._se_full_view() else [
                    (bank, addr, ln) for addr, ln in self._prof.read_fields()
                    if self._prof is not profiles.G7_SE or addr != g7se.POLL_RATE]
                reqs += [(bank, addr, g7se.remap_len(addr) if self._prof is profiles.G7_SE
                          else self._prof.remap_len(addr))
                         for _n, addr in self._prof.REMAP_SLOTS]
                if self._se_full_view():
                    reqs += g7se.view_requests(bank)
            self._config_loading_gen = control.generation()
            control.request_regs(reqs)
            self._config_loading = bank

        bank = self._config_loading
        if bank is None:
            return
        if self._config_loading_gen != control.generation():
            self._loaded_profile = None
            self._config_loading = None
            self._config_generation = None
            self._config = {}
            self.configLoaded.emit()
            return
        if self._prof.write_style == 'supernova':
            got = self._sn_loaded
            if got is None or got[0] != self._config_loading_gen:
                return
            self._config_loading = None
            if got[1] is None:
                # Not retried automatically (each attempt blocks on timeouts);
                # a reconnect or controller switch reloads it.
                self._set_apply_status(f'⚠ Could not read the Super Nova: {got[2]}')
                return
            self._config = got[1]
            self._config_generation = got[0]
            self.configLoaded.emit()
            return
        if self._prof is profiles.G7_PRO:
            blob = g7pro.stitch_blob(bank, g7pro.PROFILE_BLOB_SIZE, control.reg_result)
            if blob is None:
                return
            if self._g7_dock is None:
                dock = g7pro.stitch_blob(0x20, g7pro.DOCK_BLOB_SIZE, control.reg_result)
                if dock is None:
                    return
                self._g7_dock = g7pro.decode_dock(dock)
                self._g7_dock_loading = False
            self._config_loading = None
            cand = g7pro.decode_profile(blob)
            cand.update(self._g7_dock or {})
            if self._analog_collapsed(cand):
                self._loaded_profile = None
                return
            self._config = cand
            self._config_generation = self._config_loading_gen
            self.configLoaded.emit()
            return
        view = None
        if self._se_full_view():
            view = g7se.stitch_view(bank, control.reg_result)
            if view is None:
                return
            vals = {addr: list(view[addr:addr + ln]) for addr, ln in self._prof.read_fields()
                    if addr != g7se.POLL_RATE}
        else:
            vals = {addr: control.reg_result(bank, addr)
                    for addr, _ln in self._prof.read_fields()
                    if self._prof is not profiles.G7_SE or addr != g7se.POLL_RATE}
        vals.update({addr: control.reg_result(bank, addr)
                     for _n, addr in self._prof.REMAP_SLOTS})
        if any(v is None for v in vals.values()):
            return
        self._config_loading = None
        try:
            cand = self._build_config(vals)
        except ValueError as exc:
            self._config = {}
            self._config_generation = None
            self._set_apply_status(str(exc))
            self.configLoaded.emit()
            return
        if view is not None:
            # G7 SE extras share the G7 Pro encoding (sensitivity, invert X/Y).
            shown = g7pro.decode_profile(view.ljust(g7pro.PROFILE_BLOB_SIZE, b'\0'))
            for key in self._SE_EXTRAS:
                cand[key] = shown[key]
            for key in ('vib_force_l', 'vib_sync_l', 'vib_force_r', 'vib_sync_r'):
                cand[key] = shown[key]      # seeds the (hidden) toggles; never written
        # Guard against a transient/garbage read overwriting a good config (the
        # "triggers 0–0 after a page switch" bug): a deadzone MAX of 0 fully
        # deadzones the axis, which no real profile does — so it signals the
        # firmware answering mid profile-reload (e.g. right after the reload nudge).
        # Drop it and force a fresh re-read next tick, keeping the last good config.
        if self._analog_collapsed(cand):
            self._loaded_profile = None
            return
        self._config = cand
        self._config_generation = self._config_loading_gen
        self.configLoaded.emit()

    @staticmethod
    def _analog_collapsed(c):
        """True if a freshly-read config has an implausible deadzone-max of 0 for
        any axis it has — the signature of a transient read to reject."""
        return any(c.get(k) == 0 for k in
                   ('st_dz_max', 'rs_dz_max', 'lt_dz_max', 'rt_dz_max'))

    def _build_config(self, vals):
        # Only emit fields the model actually has. A field the profile lacks has
        # a None address (so it's absent from `vals` / read_fields), and a model
        # with NO config fields at all (e.g. G7 Pro) would otherwise index
        # vals[None] and raise. Omitted keys read back as undefined in QML, which
        # the editor pages already guard for, exactly like a missing scalar.
        p = self._prof
        g = lambda a: vals[a][0]
        def curve(key, addr):
            blk = vals[addr]
            npts = p.curve_npts(key)
            if p.curve_padded(key):          # [type,int,0,0, pts] (3-point)
                pts = cfg.curve_points(blk)
            else:                            # [type,int, pts] (5-point, no padding)
                pts = ([(blk[2 + 2 * i], blk[3 + 2 * i]) for i in range(npts)]
                       if len(blk) >= 2 + 2 * npts else cfg.curve_points(blk))
            return {'type': cfg.curve_index(blk[0]),
                    'intensity': blk[1] if len(blk) > 1 else 100,
                    'points': [list(pt) for pt in pts]}
        out = {}
        resolution = vals.get(p.SHARED_STICK_RESOLUTION)
        if resolution and resolution[0] in range(5):
            out['stick_resolution'] = 12 - resolution[0]
        if p.ST_TRAJ is not None:  out['st_traj'] = cfg.enum_index(g(p.ST_TRAJ), cfg.TRAJ)
        if p.RS_TRAJ is not None:  out['rs_traj'] = cfg.enum_index(g(p.RS_TRAJ), cfg.TRAJ)
        def hair(side, addr):
            b = vals[addr]           # [mode, min, max]
            out[side + '_hair'] = cfg.enum_index(b[0], cfg.HAIR_MODES)
            out[side + '_hair_min'] = b[1] if len(b) > 1 else 10
            out[side + '_hair_max'] = b[2] if len(b) > 2 else 90
        if p.LT_HAIR is not None:  hair('lt', p.LT_HAIR)
        if p.RT_HAIR is not None:  hair('rt', p.RT_HAIR)
        if p.ST_CURVE is not None: out['st_curve'] = curve('st', p.ST_CURVE)
        if p.RS_CURVE is not None: out['rs_curve'] = curve('rs', p.RS_CURVE)
        if p.LT_CURVE is not None: out['lt_curve'] = curve('lt', p.LT_CURVE)
        if p.RT_CURVE is not None: out['rt_curve'] = curve('rt', p.RT_CURVE)
        if p is profiles.G7_SE:
            if self._se_rate_scope == self._se_settings_scope() and self._se_rates:
                rates = set(self._se_rates.values())
                out['poll'] = next(iter(rates)) if len(rates) == 1 else -1
        elif p.POLL_RATE is not None:
            out['poll'] = min(g(p.POLL_RATE), len(p.POLL_RATES) - 1)
        for key, (addr, _lbl) in self._scalars.items():
            b = vals[addr]
            if p.dz_wide and key in _WIDE_SCALAR_KEYS and len(b) >= 2:
                out[key] = round(((b[0] << 8) | b[1]) / 10.0, 1)   # 16-bit ×10 -> % (0.1)
            else:
                out[key] = b[0]
        remap = {}
        for name, addr in p.REMAP_SLOTS:
            rec = vals[addr]
            # store the raw target CODE (or -1 = unmapped) so keyboard/mouse
            # rebinds share one path; the UI resolves the label via targetLabel().
            if p is profiles.G7_SE:
                code = g7se.decode_remap(rec, addr)
            else:
                code = cfg.decode_remap_record(rec)
                if code >= 0 and p.REMAP_DEFAULTS.get(addr) == code:
                    code = -1
            remap[name] = code
        out['remap'] = remap
        if p.CONTINUOUS_TRIGGER_SLOTS:
            out['continuous_trigger'] = {
                name: cfg.continuous_trigger_state(vals.get(addr))
                for name, addr in p.CONTINUOUS_TRIGGER_SLOTS}
        if 'DPAD_SWAP' in p.extras and p.extras['DPAD_SWAP'] in vals:
            out['dpad_swap'] = bool(g(p.extras['DPAD_SWAP']))
        if 'DPAD_LOCK' in p.extras and p.extras['DPAD_LOCK'] in vals:
            out['dpad_lock'] = bool(g(p.extras['DPAD_LOCK']))
        return out

    # --------------------------------------------------------- input readouts
    # Sticks reported 0..255 with 128 at rest; expose as -1.0..+1.0 for QML.
    def _axis(self, key):
        return (state[key] - 128) / 127.0

    @Property(float, notify=inputChanged)
    def leftStickX(self):
        return self._axis('lx')

    @Property(float, notify=inputChanged)
    def leftStickY(self):
        return self._axis('ly')

    @Property(float, notify=inputChanged)
    def rightStickX(self):
        return self._axis('rx')

    @Property(float, notify=inputChanged)
    def rightStickY(self):
        return self._axis('ry')

    @Property(float, notify=inputChanged)
    def leftTrigger(self):
        return state['lt'] / 255.0

    @Property(float, notify=inputChanged)
    def rightTrigger(self):
        return state['rt'] / 255.0

    @Property(str, notify=inputChanged)
    def dpad(self):
        return state['dpad']

    @Property('QVariantMap', notify=inputChanged)
    def buttons(self):
        """Map of buttonName -> bool, for QML to bind highlights against."""
        keys = ('a', 'b', 'x', 'y', 'lb', 'rb', 'ls', 'rs',
                'view', 'menu') + EXTRA_BTNS
        return {k: bool(state[k]) for k in keys}

    # --------------------------------------------------------- status readouts
    @Property(bool, notify=statusChanged)
    def connected(self):
        return bool(state['connected'])

    @Property(bool, notify=statusChanged)
    def modeOk(self):
        # Demo mode has no real device, so it's always "in mode" — never show the
        # wrong-mode warning for a synthetic controller.
        return bool(state['demo']) or bool(state['mode_ok'])

    @Property(int, notify=statusChanged)
    def battery(self):
        b = state['battery']
        return -1 if b is None else int(b)     # -1 = no reading; the pill hides it

    @Property(bool, notify=statusChanged)
    def charging(self):
        return bool(state['charging'])

    @Property(bool, notify=statusChanged)
    def batteryKnown(self):
        """False while a pad charges without reporting its level (Nova 2 Lite:
        0xFF, #76) -- show "Charging" rather than a made-up percentage."""
        return state['battery'] is not None

    @Property(int, notify=statusChanged)
    def profile(self):
        value = state.get('edit_profile') or state.get('profile')
        return int(value) if value else 0

    @Property(int, notify=statusChanged)
    def activeProfile(self):
        return int(state['profile']) if state.get('profile') else 0

    @Property(bool, notify=controllerChanged)
    def profileResetSupported(self):
        """Any recognized, vendor-writable model can reset its profile: the ones
        with a captured factory image (Cyclone) restore the exact out-of-box bytes;
        the rest get a field-by-field write of documented default values.

        Deleted by accident in 976a62a (removing firmware backup/restore) along
        with profileCount, and missed when profileCount was restored: QML reads
        a missing property as undefined, so the Reset-profile button just never
        appeared, and resetProfileToDefault() would have raised on its own guard.
        smoke_test now checks every bridge.<name> the QML uses exists."""
        return profiles.is_recognized() and self._prof.input_style == 'cyclone_0x12'

    @Property(int, notify=controllerChanged)
    def profileCount(self):
        """How many editable profile banks the active controller has.

        ProfileBar uses this as its Repeater model, so a missing value renders
        ZERO pills and the profile selector silently disappears -- which is what
        happened between this being referenced in QML and existing here. Falls
        back to the default profile's bank count rather than 0 so an unrecognised
        controller still shows a usable bar."""
        prof = self._prof or profiles.DEFAULT
        if prof is profiles.G7_SE and not self._se_configuration_supported():
            return 0
        return len(prof.profile_banks)

    @Property(bool, notify=statusChanged)
    def configClaimed(self):
        return bool(state.get('config_claimed'))

    @Property(str, notify=statusChanged)
    def configStatus(self):
        return state.get('config_status') or ''

    @Property(bool, notify=statusChanged)
    def g7PadAbsent(self):
        """A claimed G7 Pro dongle whose pad has gone quiet (off or asleep):
        Save would only time out, so Apply is held until it's back (#56)."""
        return bool(state.get('g7_pad_absent')) and self._prof is profiles.G7_PRO

    @Property(str, notify=statusChanged)
    def configPhase(self):
        """What configStatus means for the Configure/Release overlay, set by the
        reader alongside the text: '' | 'claiming' | 'claimed' | 'releasing' |
        'released' | 'failed'. The overlay used to infer this from the
        message's first word, which any rewording would have broken."""
        return state.get('config_phase') or ''

    @Property(str, notify=statusChanged)
    def modeMessage(self):
        if profiles.active() is profiles.G7_SE:
            if not g7se.CONFIGURATION_VERIFIED:
                return 'G7 SE configuration is disabled: cold-start configuration replies are unverified.'
            if not self._se_configuration_supported():
                return ('G7 SE remapping is tested only on firmware '
                        + ' and '.join(map(g7se.descriptor_name, g7se.SUPPORTED_DESCRIPTORS))
                        + '; input remains available.')
            if g7se.FULL_VIEW:
                return 'Edit any page, then Save and Release to games.'
            return 'Edit L4/R4 or Poll rate, then Save and Release to games.'
        if profiles.active() is profiles.G7_NATIVE:
            return ('Hold SHARE + MENU (☰) to switch the controller to XInput '
                    'mode. Note this also resets the active profile\'s remaps.')
        if profiles.active() is profiles.G7_SE_OTHER:
            return ('On firmware 6.64 the G7 SE picks its mode when it powers up. '
                    'Hot-plugged on Linux it comes up in an input-only mode '
                    '(DirectInput 1082, or XInput 10a0); plug it in before booting '
                    'and it comes up in its configurable Xbox mode.')
        if profiles.active() is profiles.KALEID_OTHER:
            return ('Press M + Xbox to cycle the controller to Xbox mode, where '
                    'its lighting is editable. The other two modes work in games '
                    'but expose no configuration channel.')
        if profiles.active() is profiles.G7_8K_HID:
            # 10b8: its XInput identity (1034 wired, 1035 receiver) failed
            # Linux's first setup request and it fell back here. The mode
            # buttons alone can't fix that; the usbcore quirk `r` can (#44).
            return ('G7 Pro 8K in plain-HID mode (3537:10b8). Hold View + Menu to '
                    'switch to XInput; if it falls back here again, Linux needs the '
                    'usbcore quirk 3537:1034:r (cable) or 3537:1035:r (receiver) '
                    '(Manual → Troubleshooting).')
        if profiles.active() is profiles.TARANTULA_PRO_8K:
            return ('Not in PC/Xbox mode. Hold Home + X for 2 seconds (until the '
                    'light turns green) to switch to PC mode.')
        if profiles.active() in (profiles.SUPER_NOVA, profiles.SUPER_NOVA_OTHER):
            # The reader says exactly why (no PC mode, pad off, a T3 Pro on the
            # shared dongle, the unverified wired identity); "not in Xbox mode"
            # would be wrong for every one of those.
            return state.get('config_status') or 'Super Nova: input only.'
        return ('Not in Xbox mode. Use the controller\'s Start / pause buttons '
                'to switch to Xbox/XInput mode so the app can read it.')

    @Property(int, notify=statusChanged)
    def ledSlot(self):
        return int(state['led_slot']) if state['led_slot'] is not None else -1

    @Property(str, notify=statusChanged)
    def firmware(self):
        return state['firmware'] or ''

    @Property(str, notify=statusChanged)
    def connectionKind(self):
        """'Wired' / 'Wireless' hint for the current controller ('' if unknown/demo).
        Derived from the USB identity we're talking to (8K wired PID, Cyclone fw
        namespace). A display hint only."""
        if state.get('demo'):
            return ''
        w = state.get('wired')
        return '' if w is None else ('Wired' if w else 'Wireless')

    @Property(bool, notify=statusChanged)
    def onDongle(self):
        """True when we're connected through the wireless dongle (for UI warnings)."""
        return state.get('wired') is False

    @Property(str, notify=statusChanged)
    def controllerName(self):
        """Detected controller model ('Cyclone 2' / 'G7'), or '' if unknown."""
        return state['controller'] or ''

    # ------------------------------------------------ access problem + doctor
    @Property(str, notify=statusChanged)
    def accessProblem(self):
        """'' when device opens work (or nothing is connected). 'no-access' when a
        controller was FOUND but every open is permission-denied (udev rule missing
        or not yet applied); 'backend' when the node is openable but the Python
        hidapi build can't open hidraw paths (libusb backend). Drives the banner —
        the fix for the silent eternal "Searching…" from issue #1."""
        a = state.get('access')
        return a if a in ('no-access', 'backend', 'needs-usb-lib', 'mac-open') else ''

    @Property(bool, constant=True)
    def isNixos(self):
        """NixOS gets declarative-config advice in the access banner (a sudo cp
        into the generated /etc, or a pip install, is the wrong fix there)."""
        import doctor
        return doctor.is_nixos()

    @Property(str, constant=True)
    def accessFixCommand(self):
        """The exact one-time fix that grants device access, with the rule's
        real path on THIS machine (shown in the banner for copy/paste). On
        NixOS: the declarative snippet + rebuild instead of a sudo cp."""
        import doctor
        rule = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            '70-gamesir.rules')
        if not os.path.exists(rule):
            # A packaged install ships the rule to /usr/lib/udev/rules.d and does
            # NOT drop a copy beside the app, so the cp below pointed at a file
            # that was never installed ("cannot stat"). If the packaged rule is
            # already there, copying it achieves nothing anyway -- udev reads both
            # directories -- so the real fix is a newer package, then a replug.
            packaged = '/usr/lib/udev/rules.d/70-gamesir.rules'
            if os.path.exists(packaged):
                return ('The udev rule is installed but does not cover this '
                        'device yet.\n'
                        'Update Deadband (the rule ships with it), then:\n'
                        '  sudo udevadm control --reload-rules && sudo udevadm trigger\n'
                        'then UNPLUG AND REPLUG the controller.')
            return ('The udev rule is missing. Reinstall/update Deadband, then '
                    'unplug and replug the controller.')
        if doctor.is_nixos():
            return (f'services.udev.extraRules = builtins.readFile "{rule}";\n'
                    f'# or use the community flake: {doctor.NIX_FLAKE_URL}\n'
                    '# then: sudo nixos-rebuild switch, and replug the controller')
        return (f'sudo cp "{rule}" /etc/udev/rules.d/\n'
                'sudo udevadm control --reload-rules && sudo udevadm trigger')

    @Property(str, notify=diagChanged)
    def diagReport(self):
        return self._diag_report

    @Property(bool, notify=diagChanged)
    def diagBusy(self):
        return self._diag_busy

    @Slot()
    def runDiagnostics(self):
        """Collect the full doctor report off-thread (it opens device nodes and
        can take a couple of seconds); diagReport updates when done."""
        if self._diag_busy:
            return
        self._diag_busy = True
        self.diagChanged.emit()

        def work():
            try:
                import doctor
                text = doctor.format_report(doctor.collect())
            except Exception as e:
                text = f'diagnostics failed: {e}'
            self._diagDone.emit(text)
        threading.Thread(target=work, daemon=True).start()

    def _on_diag_done(self, text):
        self._diag_report = text
        self._diag_busy = False
        self.diagChanged.emit()

    @Slot(result=bool)
    def g7HandoffInstalled(self):
        """Is the G7 Pro xpad hand-off (#88) installed? A call, not a property:
        the user installs it from a terminal, so re-ask when showing it."""
        return g7handoff.installed()

    @Slot(bool, result=str)
    def g7HandoffCommands(self, install):
        """The commands that install (writing the files they copy first) or
        remove the G7 Pro xpad hand-off. Deadband never runs them itself."""
        if not install:
            return g7handoff.remove_commands()
        try:
            return g7handoff.install_commands(g7handoff.write_files())
        except OSError as exc:
            return f'# Could not write the files: {exc}'

    @Slot(str)
    def copyText(self, text):
        """Copy arbitrary text to the clipboard (the Diagnostics window's
        'Copy report' — QML has no clipboard API of its own)."""
        from PySide6.QtGui import QGuiApplication
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(text)

    @Property(str, notify=controllerChanged)
    def lightingStyle(self):
        """'cyclone_keyframe' / 'simple_8k' / 'none' for the active controller, so
        the UI shows the right lighting page (or hides it) instead of driving the
        Cyclone keyframe controls against a model that doesn't have them."""
        return profiles.active().lighting_style if profiles.is_recognized() else 'none'

    @Property(str, notify=controllerChanged)
    def deviceSettingsStyle(self):
        return profiles.active().device_settings_style if profiles.is_recognized() else 'none'

    @Property(bool, notify=controllerChanged)
    def hairThresholdsSupported(self):
        return bool(profiles.active().supports_hair_thresholds)

    @Property(bool, notify=controllerChanged)
    def isG7Pro(self):
        return profiles.is_recognized() and profiles.active() is profiles.G7_PRO

    @Property(bool, notify=controllerChanged)
    def hasDpadOptions(self):
        return bool(profiles.is_recognized() and 'DPAD_SWAP' in self._prof.extras)

    @Property(bool, notify=controllerChanged)
    def hasKeyboardMouseTargets(self):
        # the Super Nova's verified remap write is gamepad -> gamepad only
        return (self._prof not in (profiles.G7_SE, profiles.NOVA_2_LITE)
                and self._prof.write_style != 'supernova')

    @Property(bool, notify=controllerChanged)
    def hasTriggerCurve(self):
        return self._prof.LT_CURVE is not None

    @Property(bool, notify=controllerChanged)
    def hasTriggerAntiDeadzone(self):
        return self._prof.LT_ADZ_MIN is not None

    def _se_configuration_supported(self):
        return (g7se.CONFIGURATION_VERIFIED
                and state.get('usb_bcd') == g7se.TESTED_DESCRIPTOR)

    @Property(bool, notify=controllerChanged)
    def remapOnly(self):
        return self._prof is profiles.G7_SE

    def _se_full_view(self):
        return (self._prof is profiles.G7_SE and bool(g7se.FULL_VIEW)
                and self._se_configuration_supported())

    @Property(bool, notify=controllerChanged)
    def seFullView(self):
        """G7 SE firmware whose whole bank decodes with the G7 Pro map: the
        Sticks/Triggers/Vibration pages are shown and their SETTINGS fields edit."""
        return self._se_full_view()

    @Property(bool, notify=controllerChanged)
    def g7Layout(self):
        """G7 Pro register layout (its extra stick/vibration fields)."""
        return (profiles.is_recognized() and profiles.active() is profiles.G7_PRO) \
            or self._se_full_view()

    @Property(bool, notify=controllerChanged)
    def hasConfigSession(self):
        """Whether configuring this controller means CLAIMING its USB interface,
        which takes it away from games for as long as the session is open. True
        for the G7 Pro, G7 SE and Kaleid; the hidraw models stream alongside the
        kernel driver and need no such trade-off. Drives the Configure/Release
        button and the released-state overlay, which used to be keyed on
        isG7Pro -- a second claiming model is what separates the two meanings."""
        return (profiles.is_recognized() and profiles.active().transport == 'usb_vendor'
                and (profiles.active() is not profiles.G7_SE
                     or self._se_configuration_supported()))

    @Property(bool, notify=controllerChanged)
    def hasProfileEditor(self):
        """Whether this controller has editable profile banks, i.e. whether the
        Rebinds / Sticks / Triggers / Vibration pages have anything to drive.

        False for a model recognised for one subsystem only -- the Kaleid, whose
        lighting is confirmed while its profile banks are read-confirmed only --
        so those tabs are hidden rather than showing an editor over values the app
        cannot write. True when nothing is recognised, so the empty state keeps
        the layout it has always had. Also True for a model with no banks AND no
        lighting (the G7 Pro's input-only and detect-only identities): hiding the
        editor there would leave it with no tabs at all, where its pages show the
        live view and explain why remapping is unavailable."""
        prof = self._prof or profiles.DEFAULT
        return bool(prof.profile_banks) or prof.lighting_style == 'none'

    @Property(bool, notify=controllerChanged)
    def lightingSlotSelectable(self):
        """Whether the lighting slot pills can SET the slot, or only show it."""
        return bool(_lighting_feature('lighting_slot_select'))

    @Property(bool, notify=controllerChanged)
    def lightingPowerSupported(self):
        return bool(_lighting_feature('lighting_power'))

    @Property(bool, notify=controllerChanged)
    def lightingPlaybackSupported(self):
        return bool(_lighting_feature('lighting_playback'))

    @Property(bool, notify=controllerChanged)
    def lightingRestorable(self):
        """Whether 'Restore presets' has a captured baseline for this model."""
        return bool(self._is_8k_lighting()
                    or (_keyframe_lighting() and self._prof.factory_reset))

    @Property(bool, notify=controllerChanged)
    def hasMotion(self):
        return profiles.is_recognized() and profiles.active().has_motion

    @Property(str, notify=controllerChanged)
    def diagram(self):
        """Which controller drawing the Buttons page shows ('cyclone' -- also used
        for the 8K and G7 Pro -- or 'tarantula'). The default drawing when nothing
        is recognised, so the empty state looks as it always has."""
        return profiles.active().diagram if profiles.is_recognized() else 'cyclone'

    @Property(bool, notify=controllerChanged)
    def hasVibration(self):
        """False for controllers with no rumble motors (e.g. the Tarantula Pro 8K),
        whose profile leaves VIB_L unset -- the Vibration tab is hidden for them.
        True when nothing is recognised, so the default layout is unchanged."""
        return profiles.active().VIB_L is not None

    # --- per-control capabilities ----------------------------------------------
    # Derived from which fields the active profile maps, so a model that has only
    # some of a page's controls (the Super Nova: begin deadzones, no curves) shows
    # just those. True for every older model, whose layouts are unchanged.
    def _maps(self, *fields):
        prof = self._prof or profiles.DEFAULT
        return any(getattr(prof, f) is not None for f in fields)

    @Property(bool, notify=controllerChanged)
    def hasDeadzoneMax(self):
        return self._maps('ST_DZ_MAX', 'LT_DZ_MAX')

    @Property(bool, notify=controllerChanged)
    def hasAntiDeadzone(self):
        return self._maps('ST_ADZ_MIN', 'LT_ADZ_MIN')

    @Property(bool, notify=controllerChanged)
    def hasCurves(self):
        return self._maps('ST_CURVE', 'LT_CURVE')

    @Property(bool, notify=controllerChanged)
    def hasTrajectory(self):
        return self._maps('ST_TRAJ')

    @Property(bool, notify=controllerChanged)
    def hasHairTrigger(self):
        return self._maps('LT_HAIR')

    @Property(bool, notify=controllerChanged)
    def rumbleTestSupported(self):
        """Cyclone/G7: control.rumble's motor commands. Super Nova: the pad's own
        test pulse (control.supernova_vibrate_test)."""
        return (self._prof or profiles.DEFAULT).write_style in (
            'cyclone', 'g7', 'g7se', 't4n2', 'supernova')

    @Property(bool, notify=controllerChanged)
    def rumbleTestPerMotor(self):
        """Whether a test drives one motor. The Super Nova's test pulse runs both
        whichever side it's sent for, so its page tests a strength instead."""
        return (self._prof or profiles.DEFAULT).write_style in ('cyclone', 'g7', 'g7se', 't4n2')

    @Property(bool, notify=controllerChanged)
    def backupSupported(self):
        """Settings-panel backup is register-based; the Super Nova's lives in
        supernova_tool.py (backup / diff / restore)."""
        return (self._prof or profiles.DEFAULT).write_style != 'supernova'

    @Property(bool, notify=controllerChanged)
    def hasMacros(self):
        return profiles.is_recognized() and profiles.active().has_macros

    @Property(bool, notify=controllerChanged)
    def hasBattery(self):
        """False for wired-only controllers with no internal battery (e.g. the
        Tarantula Pro 8K), so the status pill hides the battery percentage."""
        return not profiles.is_recognized() or profiles.active().has_battery

    @Property('QVariantList', notify=controllersChanged)
    def controllers(self):
        """Everything plugged in, for the picker:
        [{id, name, port, label, live, wired, status}].

        Identical models (serials are a shared firmware constant, so they're no help)
        get a compact '#n' suffix to keep the top bar tight; the exact USB port stays
        in `port` for a tooltip / detail. `live` is False for a dongle with nothing
        paired to it — listed as idle rather than hidden, so a plugged-in adapter is
        visible without pretending to be a controller."""
        clist = state['controllers']
        names = [c['name'] for c in clist]
        out = []
        for i, c in enumerate(clist):
            dup = names.count(c['name']) > 1
            n = sum(1 for j in range(i + 1) if clist[j]['name'] == c['name'])
            label = f"{c['name']} #{n}" if dup else c['name']
            live = bool(c.get('live'))
            out.append({'id': c['id'], 'name': c['name'],
                        'port': c['port'], 'label': label,
                        'live': live, 'wired': c.get('wired'),
                        # False for a model named but not configurable (known_ids)
                        'supported': c.get('supported', True),
                        # offer the opt-in xpad hand-off (#88) for this one
                        'g7Handoff': g7handoff.applies(c.get('pid')),
                        'status': 'Connected' if live else 'No controller'})
        return out

    @Property(str, notify=controllersChanged)
    def selectedController(self):
        """id (USB port) of the controller currently being driven."""
        return state['selected'] or ''

    @Slot(str)
    def selectController(self, cid):
        """Switch which connected controller the app drives. The reader picks
        this up on its next scan and reconnects to it. In demo mode there's no
        reader to rebind, so switch the synthetic controller here."""
        if state['demo']:
            if cid and cid != state['selected'] and cid.startswith('demo:'):
                prof = next((p for p in self._DEMO_MODELS
                             if self._demo_id(p) == cid), None)
                if prof is not None:
                    self._bind_demo(prof)
            return
        if cid and cid != state['selected']:
            state['config_wanted'] = True
            state['selected'] = cid

    # ------------------------------------------------------------------ demo mode
    # One synthetic controller per supported model, so users can browse the whole
    # UI (per-controller pages, capability gating, controller render) with no
    # hardware plugged in. Ordered fully-supported first.
    # The raw-USB G7 Pro is excluded from demo for now because its editor reads
    # whole 480-byte semantic blobs; the older synthetic-register demo backend
    # only emulates individual hidraw register reads.
    _DEMO_MODELS = (profiles.CYCLONE, profiles.G7_8K, profiles.TARANTULA_PRO_8K,
                    profiles.KALEID, profiles.NOVA_2_LITE)

    @staticmethod
    def _demo_id(prof):
        return 'demo:' + prof.short

    @staticmethod
    def _default_scalar_bytes(prof, attr, val):
        """Default value as device bytes: 16-bit big-endian ×10 for a deadzone /
        anti-deadzone on a dz_wide model (8K), else a plain byte."""
        if prof.dz_wide and any(attr.endswith(s) for s in
                                ('DZ_MIN', 'DZ_MAX', 'ADZ_MIN', 'ADZ_MAX')):
            w = max(0, min(1000, int(val) * 10))
            return [(w >> 8) & 0xFF, w & 0xFF]
        return [int(val) & 0xFF]

    @staticmethod
    def _default_curve_bytes(prof, key):
        """A default (Linear) curve block in the side's format: 3-point padded
        (Cyclone / 8K triggers) or 5-point (8K sticks)."""
        if prof.curve_npts(key) == 3:
            return cfg.curve_block('Linear')
        return motion.curve_block(prof.curve_npts(key), 0, 100, None)

    def _demo_reg_map(self, prof):
        """(bank, addr) -> default bytes for a profile, so demo config pages show
        sane values (deadzones, linear curves, vibration) instead of zeros. Seeded
        for every profile bank; remaps/motion/macros/lighting fall back to the
        generic demo default (unmapped / off / empty)."""
        regs = {}
        for bank in (prof.profile_banks or (1,)):
            for attr, val in self._DEFAULT_SCALARS.items():
                a = getattr(prof, attr, None)
                if a is not None:
                    regs[(bank, a)] = self._default_scalar_bytes(prof, attr, val)
            for key, attr in (('st', 'ST_CURVE'), ('rs', 'RS_CURVE'),
                              ('lt', 'LT_CURVE'), ('rt', 'RT_CURVE')):
                a = getattr(prof, attr, None)
                if a is not None:
                    regs[(bank, a)] = self._default_curve_bytes(prof, key)
            # hair-trigger is read as a 3-byte [mode, min, max] block, so give the
            # demo a real block (Off, default 10/90 thresholds) instead of one byte.
            for attr in ('LT_HAIR', 'RT_HAIR'):
                a = getattr(prof, attr, None)
                if a is not None:
                    regs[(bank, a)] = [0, 10, 90]
        return regs

    def _bind_demo(self, prof):
        """Point demo state at `prof`: activate its profile, seed its default
        registers, and update `state`. The bridge's own _poll_status then rebinds
        the address map + resets caches, so the pollers reload from the demo regs
        exactly as they would from a real device."""
        profiles.set_active(prof)
        control.set_demo_regs(self._demo_reg_map(prof))
        state['selected'] = self._demo_id(prof)
        state['driving'] = self._demo_id(prof)
        state['controller'] = prof.short
        state['profile'] = 1
        state['edit_profile'] = 1
        state['firmware'] = 'demo'
        state['usb_bcd'] = None

    @Property(bool, notify=demoModeChanged)
    def demoMode(self):
        return bool(state['demo'])

    @Slot(bool)
    def setDemoMode(self, on):
        """Enter/leave demo mode. Session-only (not persisted): a restart always
        comes up on real hardware so a plugged-in controller is never ignored."""
        on = bool(on)
        if on == bool(state['demo']):
            return
        if on:
            state['demo'] = True            # idle the reader FIRST so it can't
            state['connected'] = True        # blank the state we're about to set
            state['mode_ok'] = True
            state['battery'] = 87
            state['charging'] = False
            state['led_slot'] = 0
            # Synthetic units are always "a real controller, wired" — demo has no
            # dongle to be empty, and omitting these would render them all as idle.
            state['controllers'] = [
                {'id': self._demo_id(p), 'name': p.name, 'port': 'demo',
                 'pid': p.usb_products[0], 'live': True, 'wired': True}
                for p in self._DEMO_MODELS]
            self._bind_demo(self._DEMO_MODELS[0])
        else:
            state['demo'] = False
            control.set_demo_regs({})
            # Hand control back to the reader: clear the synthetic controller and
            # let it re-enumerate real hardware (it will re-set the active profile).
            state['controllers'] = []
            state['selected'] = None
            state['driving'] = None
            state['controller'] = None
            state['connected'] = None
            state['mode_ok'] = False
            state['profile'] = None
            state['firmware'] = None
            state['usb_bcd'] = None
            state['led_slot'] = None
            profiles.set_active(None)
        self.demoModeChanged.emit()

    # ------------------------------------------------------------- lighting view
    @Property('QVariantList', notify=controllerChanged)
    def lightNames(self):
        """Addressable light names for labels/callouts. Per model, not constant:
        the Cyclone has four, the Kaleid two, so QML sizes its zone list off this
        rather than assuming a count."""
        return led.light_names()

    @Property(bool, notify=controllerChanged)
    def canSwapHomeProfile(self):
        """Only the Cyclone's own light map has separate Home and Profile lights."""
        return (_keyframe_lighting() and not self._prof.lighting_lights
                and 'Home' in led.light_names())

    @Property(bool, notify=lightsChanged)
    def homeProfileSwapped(self):
        return led.swap_home_profile

    @Slot(bool)
    def setHomeProfileSwapped(self, on):
        """For units whose Home and Profile lights are wired the other way round
        (#48). Re-reads what's loaded through the new map, so the page and any
        staged edit show what the controller will actually light."""
        led.swap_home_profile = bool(on)
        QSettings().setValue('lighting/swapHomeProfile', bool(on))
        self._lighting_ui_from_staged()
        self.lightsChanged.emit()

    @Property('QVariantList', notify=lightsChanged)
    def lightColors(self):
        """Per-zone display colors the controller render binds to."""
        return list(self._light_colors)

    @Slot(int, str)
    def setLight(self, i, color):
        """Set one zone's display color (the Lights page calls this as the user
        edits). Does NOT write to the controller; pushing is a separate action."""
        if 0 <= i < len(self._light_colors):
            self._light_colors[i] = color
            self.lightsChanged.emit()

    @Property('QVariantList', constant=True)
    def presetNames(self):
        return list(led.PATTERN_NAMES)

    @Property('QVariantList', constant=True)
    def sleepOptions(self):
        return [lbl for lbl, _ in led.SLEEP_OPTIONS]

    @Property(int, notify=lightsChanged)
    def brightness(self):
        return self._brightness

    @Property(int, notify=lightsChanged)
    def speed(self):
        return self._speed

    # Read-back state (populated by _poll_lighting; QML refreshes on lightingLoaded)
    @Property(bool, notify=lightingLoaded)
    def audioReactive(self):
        return self._audio_reactive

    @Property(bool, notify=lightingLoaded)
    def pickupWake(self):
        return self._pickup_wake

    @Property(str, notify=lightingLoaded)
    def sleepLabel(self):
        return self._sleep_label

    @Property('QVariantList', notify=lightingLoaded)
    def loadedFrames(self):
        return [list(f) for f in self._loaded_frames]

    # --- lighting edits: staged for Save, like every other page --------------
    def _staged_record(self):
        slot = self._led_rec_slot
        if slot is None or not _keyframe_lighting():
            return None
        return self._staged_light(led.record_addr(slot))

    def _stage_record(self, record):
        slot = self._led_rec_slot
        if slot is None or not _keyframe_lighting():
            return False
        return self._stage_light(led.record_addr(slot), record,
                                 f'Lighting profile {slot + 1}', self._record_display(record))

    @staticmethod
    def _record_display(record):
        bri = round(record[led.REC_BRIGHT_OFF] / 0x64 * 100)
        if bri == 0:
            return 'Off'
        name = led.match_pattern(record)
        what = name or ('custom colours' if record[0] == 1
                        else f'custom animation ({record[0]} frames)')
        return f'{what}, brightness {bri}%'

    @Property(str, notify=lightsChanged)
    def currentPreset(self):
        """What the lighting page is showing, as staged: a preset name, 'Off', or
        '' for custom colours/animation. Matches the record read back from the
        pad, so it names what's on the controller until something is staged."""
        rec = self._staged_record()
        if rec is None:
            return ''
        if rec[led.REC_BRIGHT_OFF] == 0:
            return 'Off'
        return led.match_pattern(rec) or ''

    @Slot()
    def lightsOff(self):
        rec = self._staged_record()
        if rec is None:
            return
        rec[led.REC_BRIGHT_OFF] = 0
        if self._stage_record(rec):
            self._lighting_ui_from_staged()

    @Slot(str)
    def applyPreset(self, name):
        """Stage a named effect (Flow/Rainbow/...) with its own speed. Picking one
        while the lights are off turns them back on at full brightness."""
        bri = self._brightness or 100
        rec = led.pattern_record(name, bri)
        if rec is not None and self._stage_record(rec):
            self._lighting_ui_from_staged()      # page shows the preset's frames

    @Slot(int)
    def setBrightness(self, v):
        rec = self._staged_record()
        if rec is None:
            return
        self._brightness = max(0, min(100, int(v)))
        rec[led.REC_BRIGHT_OFF] = round(self._brightness / 100 * 0x64)
        self._stage_record(rec)
        self.lightsChanged.emit()

    @Slot(int)
    def setSpeed(self, v):
        rec = self._staged_record()
        if rec is None:
            return
        self._speed = max(led.SPEED_MIN, min(led.SPEED_MAX, int(v)))
        rec[led.REC_SPEED_OFF] = led.speed_ui(self._speed)
        self._stage_record(rec)
        self.lightsChanged.emit()

    @Slot(bool)
    def setAudioReactive(self, on):
        if not _lighting_feature('lighting_power'):
            return              # the power block isn't mapped on every model
        self._audio_reactive = bool(on)
        self._stage_light(led.AUDIO_REACTIVE, [1 if on else 0], 'Audio reactive',
                          'On' if on else 'Off')

    @Slot(bool)
    def setPickupWake(self, on):
        if not _lighting_feature('lighting_power'):
            return              # the power block isn't mapped on every model
        self._pickup_wake = bool(on)
        self._stage_light(led.PICKUP_WAKE, [1 if on else 0], 'Pick-up to wake',
                          'On' if on else 'Off')

    @Slot(str)
    def setSleepTimeout(self, label):
        if not _lighting_feature('lighting_power'):
            return              # the power block isn't mapped on every model
        self._sleep_label = label
        self._stage_light(led.SLEEP_TIMEOUT, [led.sleep_raw(label)], 'Sleep timer', label)

    # ---------------------------------------------------- 8K simple lighting view
    @Property('QVariantList', constant=True)
    def light8kModes(self):
        return [n for n, _ in led8k.MODES]

    @Property('QVariantList', constant=True)
    def light8kSleepOptions(self):
        return [n for n, _ in led8k.SLEEP_OPTIONS]

    @Property('QVariantList', constant=True)
    def light8kDockModes(self):
        return [n for n, _ in led8k.DOCK_MODES]

    @Property(int, notify=light8kLoaded)
    def light8kMode(self):
        return self._l8.get('mode', 0)

    @Property(int, notify=light8kLoaded)
    def light8kBrightness(self):
        return self._l8.get('bright', 100)

    @Property('QVariantList', notify=light8kLoaded)
    def light8kQuads(self):
        """Per-quadrant [hue DEGREES 0..359, saturation 0..100] (0 = white). QML
        renders each as Qt.hsva(hue/360, sat/100, 1) — the ring's hue register is
        the angle in degrees, so no conversion is needed."""
        return [list(q) for q in self._l8.get('quads', [[60, 100]] * 4)]

    @Property(bool, notify=light8kLoaded)
    def light8kAuto(self):
        return self._l8.get('auto', False)

    @Property(int, notify=light8kLoaded)
    def light8kSleep(self):
        return self._l8.get('sleep', 0)

    @Property(int, notify=light8kLoaded)
    def light8kDockMode(self):
        return self._l8.get('dock_mode', 0)

    @Property(int, notify=light8kLoaded)
    def light8kDockBright(self):
        return self._l8.get('dock_bright', 100)

    @Slot(int)
    def setLight8kMode(self, idx):
        if 0 <= idx < len(led8k.MODES):
            self._l8['mode'] = idx
            self._stage8k(led8k.mode_addr(self._l8_prof), [led8k.MODES[idx][1]], 'Ring effect',
                          led8k.MODES[idx][0])

    @Slot(int)
    def setLight8kBrightness(self, v):
        v = max(0, min(100, int(v)))
        self._l8['bright'] = v
        self._stage8k(led8k.bright_addr(self._l8_prof), [v], 'Ring brightness', f'{v}%')

    @Slot(int, int, int)
    def setLight8kQuadColor(self, i, hue, sat):
        """Set quadrant i to hue DEGREES (0..359) + saturation (0..100)."""
        self.setLight8kQuads([i], hue, sat)

    @Slot('QVariantList', int, int)
    def setLight8kQuads(self, indices, hue, sat):
        """Set the given quadrants to the same colour — `hue` in DEGREES (0..359),
        `sat` 0..100. Used by BOTH the single-quadrant and multi-select home-ring
        edits. Hue is written as BOTH bytes of the 16-bit register: writing only the
        low byte leaves a stale high byte that offsets the colour by 256deg."""
        if not self._is_8k_lighting():
            return
        hue = max(0, min(led8k.HUE_MAX, int(hue)))
        sat = max(0, min(100, int(sat)))
        idxs = [int(i) for i in indices if 0 <= int(i) < 4]
        if not idxs:
            return
        q = [list(x) for x in self._l8.get('quads', [[60, 100]] * 4)]
        for i in idxs:
            q[i] = [hue, sat]
        self._l8['quads'] = q
        block = led8k.quad_block(hue, sat)
        for i in idxs:
            self._stage8k(led8k.home_q(self._l8_prof)[i], block, f'Home ring quadrant {i + 1}',
                          f'hue {hue}°, saturation {sat}%')

    @Slot(bool)
    def setLight8kAuto(self, on):
        self._l8['auto'] = bool(on)
        self._stage8k(led8k.AUTO_ONOFF, [1 if on else 0], 'Auto on/off', 'On' if on else 'Off')

    @Slot(int)
    def setLight8kSleep(self, idx):
        if 0 <= idx < len(led8k.SLEEP_OPTIONS):
            self._l8['sleep'] = idx
            self._stage8k(led8k.SLEEP_TIMER, [led8k.SLEEP_OPTIONS[idx][1]], 'Sleep timer',
                          led8k.SLEEP_OPTIONS[idx][0])

    @Slot(int)
    def setLight8kDockMode(self, idx):
        if 0 <= idx < len(led8k.DOCK_MODES):
            self._l8['dock_mode'] = idx
            self._stage8k(led8k.DOCK_MODE, [led8k.DOCK_MODES[idx][1]], 'Dock light',
                          led8k.DOCK_MODES[idx][0])

    @Slot(int)
    def setLight8kDockBright(self, v):
        v = max(0, min(100, int(v)))
        self._l8['dock_bright'] = v
        self._stage8k(led8k.DOCK_BRIGHT, [v], 'Dock brightness', f'{v}%')

    # ----------------------------------------------------------- motion (Aim/Tilt)
    def _mp(self):
        return self._prof.motion or {}

    @Property('QVariantList', notify=controllerChanged)
    def motionActMethods(self):
        return [n for n, _ in motion.ACT_METHODS]

    @Property('QVariantList', notify=controllerChanged)
    def motionOutputs(self):
        return [n for n, _ in motion.enum_table(self._mp(), 'output')]

    @Property('QVariantList', notify=controllerChanged)
    def motionXAxisModes(self):
        return [n for n, _ in motion.enum_table(self._mp(), 'xaxis')]

    @Property('QVariantList', notify=controllerChanged)
    def motionCurveTypes(self):
        return [n for n, _ in motion.CURVE_TYPES]

    @Property('QVariantList', notify=controllerChanged)
    def motionButtons(self):
        """Buttons pickable for the activation combo, as {name, code}."""
        return [{'name': n, 'code': c} for n, c in self._mp().get('buttons', motion.ACT_BUTTONS)]

    @Property(bool, notify=controllerChanged)
    def motionHasCurveStrength(self):
        return self._mp().get('curve_strength', True)

    @Property(bool, notify=controllerChanged)
    def motionHasOverlap(self):
        return 'overlap_area' in self._mp()

    @Property(int, notify=controllerChanged)
    def motionDirectionEmpty(self):
        return self._mp().get('direction_empty', 0)

    # --- capability descriptors so the UI adapts to each controller's block ---
    @Property(int, notify=controllerChanged)
    def motionButtonMax(self):
        return len(self._mp().get('act_buttons', ()))     # 8K 3 / Cyclone 1

    @Property('QVariantList', notify=controllerChanged)
    def motionInvertLabels(self):
        return [lbl for lbl, _a in self._mp().get('inverts', ())]

    @Property(bool, notify=controllerChanged)
    def motionHasSens(self):
        return self._mp().get('sens') is not None

    @Property(bool, notify=controllerChanged)
    def motionHasRangeSensitivity(self):
        return bool(self._mp().get('range_sensitivity'))

    @Property(bool, notify=controllerChanged)
    def motionHasTilt(self):
        return self._mp().get('tilt_offset') is not None

    @Property(bool, notify=controllerChanged)
    def motionHasDirMacros(self):
        return bool(self._mp().get('dir_macros'))

    @Property(bool, notify=controllerChanged)
    def motionXAxisGatesInverts(self):
        return bool(self._mp().get('xaxis_gates_inverts'))

    @Property('QVariantMap', notify=motionLoaded)
    def motionAim(self):
        return self._m.get('Aim', {})

    @Property('QVariantMap', notify=motionSensorsChanged)
    def motionSensors(self):
        return self._motion_sensors

    @Property('QVariantMap', notify=motionLoaded)
    def motionTilt(self):
        return self._m.get('Tilt', {})

    # Pending-list labels for motion fields ("Gyro Aim · Deadzone min").
    _MOTION_LABELS = {
        'act_method': 'Activation', 'xaxis': 'Rotation axis', 'output': 'Output',
        'xy_scale': 'X/Y balance', 'sens': 'Sensitivity',
        'dz_min': 'Deadzone min', 'dz_max': 'Deadzone max',
        'adz_min': 'Anti-deadzone min', 'adz_max': 'Anti-deadzone max',
        'overlap_area': 'Overlap area',
    }

    def _motion_off(self, section):
        for name, off in motion.sections(self._mp()):
            if name == section:
                return off
        return None

    @Slot(str, str, int)
    def setMotionEnum(self, section, field, idx):
        """Set an enum field (act_method/xaxis/output) by option index."""
        off = self._motion_off(section); mp = self._mp()
        table = motion.enum_table(mp, field)
        if off is None or table is None or field not in mp or not (0 <= idx < len(table)):
            return
        self._m.get(section, {})[field] = idx
        self._write_motion(mp[field] + off, [table[idx][1]],
                           'Gyro %s · %s' % (section, self._MOTION_LABELS.get(field, field)),
                           table[idx][0])

    @Slot(str, str, int)
    def setMotionValue(self, section, field, value):
        """Set a 0..100 scalar field (xy_scale/sens)."""
        off = self._motion_off(section); mp = self._mp()
        addr = mp.get(field)
        if off is None or addr is None or field not in ('xy_scale', 'sens', 'overlap_area'):
            return
        value = max(0, min(100, int(value)))
        self._m.get(section, {})[field] = value
        self._write_motion(addr + off, [value],
                           'Gyro %s · %s' % (section, self._MOTION_LABELS.get(field, field)),
                           '%d%%' % value)

    @Slot(str, str, int)
    def setMotionDeadzone(self, section, field, pct):
        """Set a deadzone knob (field = dz_min / dz_max / adz_min / adz_max) from a
        0..100% slider. Max is 16-bit /1000 on the 8K, plain byte /100 on the Cyclone."""
        off = self._motion_off(section); mp = self._mp()
        addr = mp.get(field)
        if off is None or addr is None:
            return
        pct = max(0, min(100, int(pct)))
        sec = self._m.get(section)
        if sec is not None:
            sec[field] = pct
        if field.endswith('_max'):
            wide = mp.get('dz_wide' if field == 'dz_max' else 'adz_wide', False)
            data = motion.dz_max_bytes(pct, wide)
        else:
            data = motion.dz_min_bytes(pct)
        self._write_motion(addr + off, data,
                           'Gyro %s · %s' % (section, self._MOTION_LABELS.get(field, field)),
                           '%d%%' % pct)

    @Slot(str, float, result=int)
    def setMotionRangeSensitivity(self, section, multiplier):
        """Stage stick sensitivity using the documented input-range endpoint.

        Preserve activation, the lower deadzone, curve, output range and X/Y
        balance. Return the quantized endpoint so both UI controls agree.
        """
        sec = self._m.get(section)
        if (not self.motionHasRangeSensitivity or sec is None
                or self._motion_off(section) is None or sec.get('output') not in (0, 1)):
            return -1
        high = motion.sensitivity_dz_max(sec.get('dz_min', 100), multiplier)
        if high is None:
            return -1
        self.setMotionDeadzone(section, 'dz_max', high)
        return high

    def _write_curve(self, section, type_idx, intensity, custom_pts=None):
        """Stage the full curve block (type + intensity + points) — the firmware
        shapes from the LUT, so type/intensity bytes alone do nothing.

        Every curve edit, a custom point drag included, stages the WHOLE block at
        the curve's base address. Separate point writes would overlap the block,
        and Apply's read-back verify would then report the block as a mismatch
        (its bytes would include the point's)."""
        off = self._motion_off(section); mp = self._mp()
        if off is None or 'curve' not in mp:
            return
        npts = mp['curve_npts']
        sec = self._m.get(section, {})
        sec['curve_type'] = type_idx
        sec['curve_int'] = intensity
        name = motion.CURVE_TYPES[type_idx][0] if 0 <= type_idx < len(motion.CURVE_TYPES) else '?'
        if 'curve_presets' in mp:
            blk = motion.curve_payload(mp, type_idx)
            if len(blk) > 1:
                sec['curve_int'] = blk[1]
                sec['curve_points'] = [blk[i:i + 2] for i in (4, 6, 8)]
            else:
                # Custom selects the controller's existing shape. A previously
                # staged preset is replaced, so its points will not be written.
                baseline = self._m_loaded.get(section, {})
                sec['curve_int'] = baseline.get('curve_int', intensity)
                sec['curve_points'] = copy.deepcopy(baseline.get('curve_points', []))
            self._write_motion(mp['curve'] + off, blk,
                               'Gyro %s · Response curve' % section, name)
            return
        if type_idx == 3:                      # custom: keep the current points
            pts = sec.get('curve_points') or []
            if len(pts) < npts:                # points never read: type byte only
                self._write_motion(mp['curve'] + off, [motion.CURVE_TYPES[3][1]],
                                   'Gyro %s · Response curve' % section, name)
                return
            blk = list(motion.curve_block(npts, 0, intensity))
            blk[0] = motion.CURVE_TYPES[3][1]
            for i, (x, y) in enumerate(pts[:npts]):
                blk[2 + 2 * i] = x; blk[3 + 2 * i] = y
        else:
            blk = list(motion.curve_block(npts, type_idx, intensity))
            sec['curve_points'] = [[blk[2 + 2 * i], blk[3 + 2 * i]] for i in range(npts)]
        self._write_motion(mp['curve'] + off, blk, 'Gyro %s · Response curve' % section,
                           '%s %d%%' % (name, intensity) if type_idx in (1, 2) else name)

    @Slot(str, int)
    def setMotionCurveType(self, section, idx):
        if 0 <= idx < len(motion.CURVE_TYPES):
            self._write_curve(section, idx, self._m.get(section, {}).get('curve_int', 100))

    @Slot(str, int)
    def setMotionCurveStrength(self, section, v):
        if not self.motionHasCurveStrength:
            return
        sec = self._m.get(section, {})
        self._write_curve(section, sec.get('curve_type', 0), max(0, min(100, int(v))))

    @Slot(str, int, int, int)
    def setMotionCurvePoint(self, section, idx, x, y):
        """Set custom curve control point `idx` to (x, y) — direct 2-byte write."""
        off = self._motion_off(section); mp = self._mp()
        if (off is None or 'curve' not in mp or mp.get('curve_mode_only_custom')
                or not (0 <= idx < mp['curve_npts'])):
            return
        x = max(0, min(255, int(x))); y = max(0, min(255, int(y)))
        sec = self._m.get(section)
        if sec is not None:
            pts = [list(p) for p in sec.get('curve_points', [])]
            if idx < len(pts):
                pts[idx] = [x, y]; sec['curve_points'] = pts
        self._write_curve(section, 3, self._m.get(section, {}).get('curve_int', 100))

    @Slot(str, int, bool)
    def setMotionButton(self, section, code, on):
        """Toggle a button (target code) in/out of the activation combo (writes the
        one changed slot; 0xff = empty; no compaction — holes are fine)."""
        off = self._motion_off(section); mp = self._mp()
        slots_addr = mp.get('act_buttons', ())
        sec = self._m.get(section)
        if off is None or sec is None or not slots_addr:
            return
        if code not in {c for _n, c in mp.get('buttons', motion.ACT_BUTTONS)}:
            return
        if on and len(slots_addr) == 1:
            sec['act_slots'] = [code]
            self._write_motion(slots_addr[0] + off, [code],
                               'Gyro %s · Activation button' % section, self.targetLabel(code))
            return
        slots = list(sec.get('act_slots', [motion.ACT_BTN_EMPTY] * len(slots_addr)))
        if on:
            if code in slots or motion.ACT_BTN_EMPTY not in slots:
                return                            # already set, or all slots full
            i = slots.index(motion.ACT_BTN_EMPTY)
            slots[i] = code
        else:
            if code not in slots:
                return
            i = slots.index(code)
            slots[i] = motion.ACT_BTN_EMPTY
        sec['act_slots'] = slots
        self._write_motion(slots_addr[i] + off, [slots[i]],
                           'Gyro %s · Activation button %d' % (section, i + 1),
                           'none' if slots[i] == motion.ACT_BTN_EMPTY else self.targetLabel(slots[i]))

    @Slot(str, int, bool)
    def setMotionInvert(self, section, idx, on):
        """Toggle invert `idx` (index into the profile's inverts list)."""
        off = self._motion_off(section); inv = self._mp().get('inverts', ())
        if off is None or not (0 <= idx < len(inv)):
            return
        addr = motion.invert_addrs(self._mp(), off)[idx]
        if addr is None:
            return
        self._m.get(section, {})['invert_%d' % idx] = bool(on)
        self._write_motion(addr, [1 if on else 0],
                           'Gyro %s · Invert %s' % (section, inv[idx][0]), 'on' if on else 'off')

    @Slot(str, int, int)
    def setMotionDir(self, section, idx, code):
        """Assign Directional-Macros slot `idx` (0=up 1=down 2=left 3=right) to a
        target CODE (gamepad/keyboard/mouse); code < 0 clears it (0x00)."""
        off = self._motion_off(section); dirs = self._mp().get('dir_macros', ())
        if off is None or not (0 <= idx < len(dirs)):
            return
        code = self.motionDirectionEmpty if code < 0 else (code & 0xff)
        sec = self._m.get(section)
        if sec is not None:
            d = list(sec.get('dir_macros', [0] * len(dirs)))
            if idx < len(d):
                d[idx] = code; sec['dir_macros'] = d
        self._write_motion(dirs[idx] + off, [code],
                           'Gyro %s · Directional %s' % (section, ('up', 'down', 'left', 'right')[idx]
                                                         if idx < 4 else idx),
                           self.targetLabel(code) if code != self.motionDirectionEmpty else 'cleared')

    # ------------------------------------------------------------ macros (paddles)
    @Property('QVariantList', notify=controllerChanged)
    def macroSlots(self):
        return [n for n, _ in self._prof.MACRO_SLOTS]

    @Property('QVariantList', constant=True)
    def macroTargets(self):
        """Buttons pickable as a macro event target, as {name, code}."""
        return [{'name': n, 'code': c} for n, c in macro.TARGETS]

    @Property('QVariantList', notify=controllerChanged)
    def targetCategories(self):
        """Categorized targets for the macro/remap picker: [{name, targets:[{name,code}]}].
        Buttons (gamepad) + Keyboard + Mouse — the controller emits all three."""
        if self._prof in (profiles.G7_SE, profiles.NOVA_2_LITE):
            return [{'name': 'Buttons', 'targets': self.buttonTargets}]
        return [{'name': cat, 'targets': [{'name': n, 'code': c} for n, c in
                (self._prof.REMAP_TARGETS if cat == 'Buttons' else items) if c != 0xff]}
                for cat, items in cfg.TARGET_CATEGORIES]

    @Slot(int, result=str)
    def targetLabel(self, code):
        if code > 0xff:
            return cfg.combo_label(code, self.targetLabel)
        if self._prof is profiles.G7_PRO:
            items = (list(g7pro.GAMEPAD_TARGETS) + list(cfg.KEYBOARD_TARGETS)
                     + list(cfg.NUMPAD_TARGETS) + list(g7pro.MOUSE_TARGETS))
            return dict((c, n) for n, c in items).get(code, '0x%02x' % code)
        own = dict((c, n) for n, c in self._prof.REMAP_TARGETS)
        if self._prof in (profiles.G7_SE, profiles.NOVA_2_LITE):
            return own.get(code, '0x%02x' % code)
        if self._prof.write_style == 'supernova':
            # Its codes are GameSir's own; the Cyclone table would misname them.
            return own.get(code, 'Set in GameSir app')
        return own[code] if code in own else cfg.target_label(code)

    @Property('QVariantList', constant=True)
    def keyboardRows(self):
        """Rows of {name, code, w} for a keyboard-shaped picker."""
        return cfg.keyboard_rows()

    @Property('QVariantList', notify=controllerChanged)
    def numpadRows(self):
        """Rows of {name, code, w} for the numpad/media/nav picker."""
        return cfg.numpad_rows()

    @Property('QVariantList', notify=controllerChanged)
    def mouseTargets(self):
        if self._prof in (profiles.G7_SE, profiles.NOVA_2_LITE):
            return []
        items = g7pro.MOUSE_TARGETS if self._prof is profiles.G7_PRO else cfg.MOUSE_TARGETS
        return [{'name': n, 'code': c} for n, c in items]

    @Property('QVariantList', notify=controllerChanged)
    def buttonTargets(self):
        # Each profile carries its own gamepad target list (the G7 Pro's, the
        # Tarantula's extra View/Menu/Screenshot); Cyclone/8K use the default.
        items = self._prof.REMAP_TARGETS
        return [{'name': n, 'code': c} for n, c in items if c != 0xff]

    @Property(int, notify=controllerChanged)
    def macroMax(self):
        return self._prof.macro_max

    @Property('QVariantMap', notify=macroLoaded)
    def macros(self):
        """Paddle name -> {enable: bool, events: [{target, hold, delay}]}."""
        return self._macros

    def _macro_base(self, paddle):
        for name, base in self._prof.MACRO_SLOTS:
            if name == paddle:
                return base
        return None

    @Slot(str, bool)
    def setMacroEnable(self, paddle, on):
        base = self._macro_base(paddle)
        if base is None:
            return
        self._macros.setdefault(paddle, {'enable': False, 'events': []})['enable'] = bool(on)
        self._write_macro(base + macro.ENABLE_OFF, [1 if on else 0])

    @Slot(str, 'QVariantList')
    def setMacroEvents(self, paddle, events):
        """Replace a paddle's whole event list (count + events written as one block)."""
        base = self._macro_base(paddle)
        if base is None:
            return
        mx = self._prof.macro_max
        evs = [{'target': int(e['target']), 'hold': int(e['hold']), 'delay': int(e['delay'])}
               for e in events][:mx]
        self._macros.setdefault(paddle, {'enable': False, 'events': []})['events'] = evs
        self._write_macro(base + macro.COUNT_OFF, macro.block_bytes(evs, mx))

    @Slot('QVariantList')
    def applyKeyframes(self, frames):
        """`frames` is a list of frames; each frame is one [r,g,b] per light, in
        lightNames order. Stages them as a custom animation at the current
        speed/brightness (one frame = static colours). The page calls this as
        the user edits, so colours are staged the moment they change."""
        try:
            norm = [[[int(c[0]), int(c[1]), int(c[2])] for c in fr] for fr in frames]
        except (TypeError, ValueError, IndexError):
            return              # a frame from before a light-count change (NaN)
        if not norm:
            return
        if self._staged_record() is None:
            self._set_apply_status('Lighting is still being read from the controller; '
                                   'try that edit again in a moment')
            return
        # the brightness the page shows -- 0 when the lights are Off. (It used to
        # be `or 100`: a colour edit while Off silently staged full brightness
        # while the slider still read 0%.)
        rec = led.keyframes_record(norm, self._speed, self._brightness)
        # the page's colours can't express a preset's exact palette, so editing
        # a preset's colours turns it into custom frames -- unless nothing about
        # the frames changed, in which case keep the preset bytes untouched
        cur = self._staged_record()
        if led.decode_record(cur)['frames'][:len(norm)] == led.decode_record(rec)['frames'][:len(norm)] \
                and cur[0] == rec[0]:
            return
        if self._stage_record(rec):
            kf_cache.save(self._led_rec_slot, norm, len(norm))
            self.lightsChanged.emit()

    @Slot(bool, int)
    def setPlayback(self, playing, frame):
        if not _lighting_feature('lighting_playback'):
            return
        _led_async(led.set_playback, playing, frame)

    @Slot(int)
    def selectSlot(self, n):
        """Make lighting slot n active (the lighting profiles are independent of
        the hardware button profiles, so this is its own selector). Forces a
        re-read so the page reflects that slot.

        A no-op where the selector is a read-back (the Kaleid): writing it there
        changes nothing, so claiming otherwise would leave the page showing a slot
        the pad isn't on. Its owner selects one with the M + Y/B/A/X chords and
        the session follows."""
        if not _lighting_feature('lighting_slot_select'):
            return
        state['led_slot'] = n                  # optimistic; the poll confirms it
        self._loaded_led_slot = None           # force _poll_lighting to reload
        _led_async(led.select_slot, n)

    @Slot()
    def restoreLighting(self):
        """Restore the factory lighting baseline for whichever ring the active
        controller has: the Cyclone's keyframe records, or the 8K's bank-0x20
        block (all four quadrants back to yellow). _led_async is keyframe-only, so
        the 8K needs its own path or the button is a no-op."""
        if not self._is_8k_lighting() and not self._prof.factory_reset:
            return              # no captured baseline for this model; the
                                # Cyclone's bytes are a different unit's state
        if self._backup_busy:
            return              # a Save, restore or reset-all walk owns the pad
        # A confirmed, immediate action (like Reset profile): staged lighting
        # edits would be written over the defaults on the next Save, so drop them.
        # On the 8K only the restored record's: the global settings and the other
        # profiles' rings aren't touched by the restore.
        light = [k for k in self._pending if isinstance(k, tuple) and k[:1] == ('light',)]
        if self._is_8k_lighting():
            lo = led8k.record_base(self._l8_prof or 1) + led8k.FACTORY_START
            hi = lo + len(led8k.FACTORY_DATA)       # what the restore writes (not mode/brightness)
            light = [k for k in light if lo <= self._pending[k]['addr'] < hi]
        if light:
            for k in light:
                del self._pending[k]
            self.pendingChanged.emit()
        if self._is_8k_lighting():
            style = self._prof.write_style
            gen = control.generation()
            prof = self._l8_prof or 1       # the record the page shows
            def run():
                if not control.write_reg(led8k.BANK, led8k.record_base(prof) + led8k.FACTORY_START,
                                         list(led8k.FACTORY_DATA),
                                         write_style=style, gen=gen):
                    self._set_apply_status('⚠ Restore lighting wasn\'t written — the controller '
                                           'is docked, asleep or was switched; try again')
                self._l8_loaded = False     # re-read so the page shows the defaults
            threading.Thread(target=run, daemon=True).start()
            return
        style, gen = self._prof.write_style, control.generation()
        def restore():
            led.restore_factory(write_style=style, gen=gen)
            self._loaded_led_slot = None    # re-read so the page shows the defaults
        _led_async(restore)

    # ------------------------------------------------------------- mouse mode
    @Property(bool, constant=True)
    def mouseModeAvailable(self):
        return kwin.available()

    @Property(bool, notify=mouseModeChanged)
    def mouseModeOn(self):
        v = kwin.is_enabled()
        return bool(v) if v is not None else False

    @Slot(bool)
    def setMouseMode(self, on):
        kwin.set_enabled(on)
        self.mouseModeChanged.emit()

    # ------------------------------------------------------------- backup/restore
    @Property(bool, notify=backupBusyChanged)
    def backupBusy(self):
        return self._backup_busy

    @staticmethod
    def _to_path(url_or_path):
        u = QUrl(url_or_path)
        return u.toLocalFile() if u.isLocalFile() else url_or_path

    @Slot(str, str, str, result=str)
    def exportTheme(self, url, colors_json, pattern_json):
        """Save a user theme as a portable, versioned JSON file."""
        try:
            colors = json.loads(colors_json)
            if not isinstance(colors, dict):
                raise ValueError('Theme colors must be a JSON object')
            data = {'format': 'deadband-theme', 'version': 1, 'colors': colors}
            pattern = self._theme_pattern(json.loads(pattern_json))
            if pattern:                       # versions before 0.10 ignore this key
                data['pattern'] = pattern
            with open(self._to_path(url), 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.write('\n')
            return ''
        except (OSError, ValueError, TypeError) as e:
            return str(e)

    @staticmethod
    def _theme_pattern(p):
        """The checked background pattern of a theme file, or None without one."""
        if p is None:
            return None
        num = (int, float)
        if not (isinstance(p, dict) and isinstance(p.get('id'), str)
                and isinstance(p.get('colors'), list) and len(p['colors']) == 4
                and all(isinstance(c, str) and re.fullmatch(r'#[0-9a-fA-F]{6}', c) for c in p['colors'])
                and isinstance(p.get('size'), num) and 0.4 <= p['size'] <= 2.5
                and isinstance(p.get('seed'), num) and 1 <= p['seed'] <= 9999
                and isinstance(p.get('dim'), num) and 0 <= p['dim'] <= 1):
            raise ValueError('Theme contains an invalid background pattern')
        return {k: p[k] for k in ('id', 'colors', 'size', 'seed', 'dim')}

    @Slot(str, result=str)
    def importTheme(self, url):
        """Read and validate a theme file; return {colors, pattern} JSON or an error."""
        try:
            with open(self._to_path(url), 'r', encoding='utf-8') as f:
                data = json.load(f)
            if (not isinstance(data, dict)
                    or data.get('format') != 'deadband-theme'
                    or data.get('version') != 1
                    or not isinstance(data.get('colors'), dict)):
                raise ValueError('Unsupported or malformed Deadband theme file')
            allowed = {'accent', 'bg', 'bgGlow', 'card', 'cardBorder', 'navBar',
                       'button', 'track', 'ringSelect', 'text', 'textDim'}
            colors = data['colors']
            if not colors or any(k not in allowed or not isinstance(v, str)
                                 or not re.fullmatch(r'#[0-9a-fA-F]{6}', v)
                                 for k, v in colors.items()):
                raise ValueError('Theme contains invalid color values')
            return json.dumps({'colors': colors, 'pattern': self._theme_pattern(data.get('pattern'))})
        except (OSError, ValueError, TypeError) as e:
            return 'ERROR:' + str(e)

    @Property(str, constant=True)
    def backupDevice(self):
        """Device part of a backup's suggested name, from the SAME source backup.py
        stamps into the file's `device` field, so it matches what import validates.
        Read on each click (not bound), so constant=True holds."""
        return profiles.active().short or 'Controller'

    @Slot(str, str, str, result=str)
    def suggestFileName(self, folder, what, suffix):
        return save_names.suggest(self._to_path(folder), what, suffix)

    @Slot(str)
    def showFileName(self, name):
        save_names.show(name)

    def _backup_done(self, ok, msg, changed=True):
        # A restore or reset changes the device underneath us: re-read everything.
        # An export changes nothing, so it only restarts the loads it interrupted
        # and leaves unsaved edits alone. Set before the pollers resume.
        if changed or self._config_loading is not None:
            self._loaded_profile = None
            self._config_loading = None
            self._g7_dock_loading = False
        if changed or self._led_loading is not None:
            self._loaded_led_slot = None
            self._led_loading = None
        if changed or self._m_loading:
            self._m_profile = None
            self._m_loading = False
        if changed or self._macro_loading:
            self._macro_profile = None
            self._macro_loading = False
        if changed or self._l8_loading:
            self._l8_loaded = False
            self._l8_loading = False
        self._walking = False
        self._backup_busy = False
        self.backupBusyChanged.emit()
        self.backupStatus.emit(ok, msg)

    @Slot(str)
    def exportBackup(self, url):
        if self._backup_busy or (self._prof is profiles.G7_SE and not self._se_full_view()):
            return
        self._backup_busy = self._walking = True
        self.backupBusyChanged.emit()
        backup.export_async(self._to_path(url),
                            on_progress=lambda d, t: self.backupProgress.emit(d, t),
                            on_done=lambda ok, msg: self._backup_done(ok, msg, changed=False))

    @Slot(str)
    def importBackup(self, url):
        if self._backup_busy or (self._prof is profiles.G7_SE and not self._se_full_view()):
            return
        try:
            data = backup.load(self._to_path(url))
        except (OSError, ValueError) as e:
            self.backupStatus.emit(False, str(e))
            return
        self._backup_busy = self._walking = True
        self.backupBusyChanged.emit()
        # apply_backup validates + flattens the restore plan SYNCHRONOUSLY (and
        # raises on a malformed-but-schema-valid file, or one whose writes escape
        # the register map) before it spawns its worker thread. If that throws,
        # on_done never fires, so clear busy and report it here — otherwise import
        # is wedged "busy" until restart and the Qt slot raises uncaught.
        try:
            backup.apply_backup(data,
                                on_progress=lambda d, t: self.backupProgress.emit(d, t),
                                on_done=self._backup_done)
        except Exception as e:
            self._backup_busy = self._walking = False
            self.backupBusyChanged.emit()
            self.backupStatus.emit(False, f'Backup is not restorable: {e}')

    # ------------------------------------------------------------- config editor
    @Property(int, notify=controllerChanged)
    def vibrationStep(self):
        return self._prof.vibration_step

    @Property('QVariantMap', notify=configLoaded)
    def config(self):
        """The selected profile's read-back config (friendly key -> value). QML
        seeds its controls from this on configLoaded."""
        return dict(self._config)

    @Property(float, notify=controllerChanged)
    def deadzoneStep(self):
        """Deadzone/anti-deadzone slider snap increment: 0.1 on models that store
        them at 16-bit resolution (8K exposes 0.1% steps), else 1 (whole %)."""
        return 0.1 if self._prof.dz_wide else 1.0

    @Property('QVariantList', notify=controllerChanged)
    def pollRates(self):
        if self._prof.POLL_RATE is None or (self._prof is profiles.G7_SE
                and not self._se_configuration_supported()):
            return []
        return list(self._prof.POLL_RATES)

    @Property(bool, notify=pollRateStateChanged)
    def pollRateEditable(self):
        if self._prof is profiles.G7_SE:
            return (self._se_editable_session()
                    and self._se_rate_scope == self._se_settings_scope()
                    and set(self._se_rates) == set(self._se_rate_banks()))
        return bool(self.pollRates and 'poll' in self._config and not self._backup_busy)

    @Property(int, notify=pollRateStateChanged)
    def pollRateIndex(self):
        if self._prof is profiles.G7_SE and self._se_rate_scope != self._se_settings_scope():
            return -1
        for record in self._pending.values():
            if record['addr'] == self._prof.POLL_RATE:
                if self._prof is profiles.G7_SE:
                    return g7se.decode_rate(record['data'])
                return record['data'][0]
        return self._config.get('poll', -1)

    @Property(str, notify=pollRateStateChanged)
    def pollRatePlaceholder(self):
        return 'Mixed' if (self._prof is profiles.G7_SE and self._se_rates
                          and self._se_rate_scope == self._se_settings_scope()
                          and len(set(self._se_rates.values())) > 1) else '—'

    @Property('QVariantList', constant=True)
    def curveNames(self):
        return list(cfg.CURVE_NAMES)        # presets; QML adds "Custom"

    @Property('QVariantMap', constant=True)
    def curvePresets(self):
        """Preset name -> its three [x,y] control points, for the curve editor."""
        return {name: [list(p) for p in cfg.curve_points(blk)]
                for name, blk in cfg.CURVE_BLOCKS}

    @Property('QVariantList', constant=True)
    def hairModes(self):
        return [name for name, _ in cfg.HAIR_MODES]

    @Property(int, notify=pendingChanged)
    def pendingCount(self):
        return len(self._pending_items())

    @Property(bool, notify=pendingChanged)
    def pendingHasProfileEdits(self):
        """Whether anything staged lives in ONE profile. Lighting is global, and
        the G7 SE's poll rate is written to every profile, so a Save of only
        those isn't "to Profile N"."""
        return any(r.get('kind') not in ('lighting', 'se_rate') for r in self._pending.values())

    @Property('QVariantList', notify=pendingChanged)
    def pendingList(self):
        return [label + ': ' + display for label, display in self._pending_items()]

    def _pending_items(self):
        """(label, display) per change as the user sees it. One pending entry is
        one write, but a lighting record carries the effect, its speed and its
        brightness together; each of those the user changed counts on its own."""
        items = []
        for _key, r in sorted(self._pending.items(), key=lambda item: str(item[0])):
            parts = self._record_changes(r) if r.get('kind') == 'lighting' else None
            items += parts if parts else [(r['label'], r['display'])]
        return items

    def _record_changes(self, r):
        """Split a staged lighting RECORD into effect / speed / brightness changes
        against the pad's read-back; None for anything that isn't a record."""
        loaded = self._light_loaded.get(r['addr'])
        data = r['data']
        if (not _keyframe_lighting() or loaded is None or len(data) != led.LED_REC
                or (r['addr'] - 1) % led.LED_REC):
            return None
        label = f'Lighting profile {(r["addr"] - 1) // led.LED_REC + 1}'
        out = []
        if data[:2] != loaded[:2] or data[4:] != loaded[4:]:
            name = led.match_pattern(data)
            out.append((label + ' effect', name or ('custom colours' if data[0] == 1
                                                    else f'custom animation ({data[0]} frames)')))
        if data[led.REC_SPEED_OFF] != loaded[led.REC_SPEED_OFF]:
            out.append((label + ' speed', str(led.speed_ui(data[led.REC_SPEED_OFF]))))
        if data[led.REC_BRIGHT_OFF] != loaded[led.REC_BRIGHT_OFF]:
            bri = round(data[led.REC_BRIGHT_OFF] / 0x64 * 100)
            out.append((label + ' brightness', 'Off' if bri == 0 else f'{bri}%'))
        return out

    def _queue(self, addr, data, label, display, bank=None, key=None, kind=None):
        if not profiles.is_recognized():
            return          # unrecognised/absent controller: never write registers
        edit = state.get('edit_profile') or state.get('profile')
        if bank is None and self._prof.profile_bank(edit) is None:
            return
        bank = bank if bank is not None else self._prof.profile_bank(edit)
        pkey = key if key is not None else (bank, addr)
        if self._prof is profiles.G7_SE and not self._se_editable_session():
            return          # stale or unclaimed SE session: Apply would refuse it anyway
        self._pending[pkey] = {'addr': addr, 'bank': bank, 'data': list(data),
                               'label': label, 'display': str(display), 'kind': kind}
        if self._prof is profiles.G7_SE:
            # Apply pins every SE edit to the session its values were read in.
            self._pending[pkey]['generation'] = self._config_generation
        self.pendingChanged.emit()

    # The write-side slots below no-op when the active profile lacks the field
    # (its address map omits it), mirroring the read side (_build_config): without
    # them a partially-mapped model would KeyError in the Qt slot, and setPoll
    # would stage a None address that crashes the Apply worker at `addr + i`.
    @Slot(str, float)
    def setScalar(self, key, value):
        if key not in self._scalars:
            return
        addr, label = self._scalars[key]
        data, disp = self._scalar_bytes(key, value)
        # A value equal to what's on the pad is NOT a change: cancel any pending
        # edit for it instead of staging one. Range sliders report both handles on
        # every drag, so moving only the min used to stage "max = (unchanged)" too
        # -- "2 changes" for one edit -- and dragging a value back to where it
        # started left a pending no-op write.
        loaded = self._config.get(key)
        if not self._backup_busy and loaded is not None and self._scalar_bytes(key, loaded)[0] == data:
            edit = state.get('edit_profile') or state.get('profile')
            pkey = (self._prof.profile_bank(edit), addr)
            if self._pending.pop(pkey, None) is not None:
                self.pendingChanged.emit()
            return
        self._queue(addr, data, label, disp)

    def _scalar_bytes(self, key, value):
        """(device bytes, display text) for a scalar field's value."""
        if key in ('vib_l', 'vib_r') and self._prof.vibration_step > 1:
            step = self._prof.vibration_step
            value = max(0, min(100, int(float(value) / step + 0.5) * step))
        if self._prof.dz_wide and key in _WIDE_SCALAR_KEYS:
            w = max(0, min(1000, int(round(float(value) * 10))))   # percent (0.1 steps) -> 16-bit ×10
            return [(w >> 8) & 0xFF, w & 0xFF], '%.1f' % (w / 10.0)
        v = max(0, min(255, int(round(float(value)))))
        return [v], str(v)

    @Slot(str, int)
    def setTraj(self, side, index):
        if side not in self._traj_addr:
            return
        name, code = cfg.TRAJ[index]
        self._queue(self._traj_addr[side], [code],
                    ('Left' if side == 'st' else 'Right') + ' stick trajectory', name)

    @Slot(str, int)
    def setHair(self, side, index):
        if side not in self._hair_addr:
            return
        name, data = cfg.HAIR_MODES[index]
        if self._prof in (profiles.G7_PRO, profiles.G7_SE):
            data = [data[0]]                 # mode byte only on the G7 family
        self._queue(self._hair_addr[side], list(data), side.upper() + ' hair-trigger', name)

    @Slot(str, int)
    def setHairMin(self, side, value):
        """Hair-trigger min threshold (byte at the hair block +1)."""
        if side not in self._hair_addr or not self._prof.supports_hair_thresholds:
            return
        v = max(0, min(100, int(value)))
        self._queue(self._hair_addr[side] + 1, [v], side.upper() + ' hair min', v)

    @Slot(str, int)
    def setHairMax(self, side, value):
        """Hair-trigger max threshold (byte at the hair block +2)."""
        if side not in self._hair_addr or not self._prof.supports_hair_thresholds:
            return
        v = max(0, min(100, int(value)))
        self._queue(self._hair_addr[side] + 2, [v], side.upper() + ' hair max', v)

    @Property('QVariantList', constant=True)
    def hairModePresets(self):
        """Per-mode [min, max] the mode preset writes, or null if the mode keeps the
        current thresholds (Fixed). Lets the editor snap the min/max sliders when a
        mode is picked, matching what the device just stored."""
        out = []
        for _name, block in cfg.HAIR_MODES:
            out.append([block[1], block[2]] if len(block) >= 3 else None)
        return out

    @Slot(int)
    def setStickResolution(self, bits):
        addr = self._prof.SHARED_STICK_RESOLUTION
        edit = state.get('edit_profile') or state.get('profile')
        loaded = self._config.get('stick_resolution')
        if (addr is None or loaded is None or bits not in range(8, 13)
                or self._backup_busy or self._loaded_profile != edit
                or self._config_loading is not None or self._config_generation != control.generation()
                or self._prof is not profiles.active()):
            return
        if bits == loaded:
            if self._pending.pop((edit, addr), None) is not None:
                self.pendingChanged.emit()
            return
        self._queue(addr, [12 - bits], 'Stick resolution (both sticks)', f'{bits}-bit')

    @Property(int, notify=stickResolutionChanged)
    def stickResolution(self):
        edit = state.get('edit_profile') or state.get('profile')
        pending = self._pending.get((edit, self._prof.SHARED_STICK_RESOLUTION))
        if pending:
            return 12 - pending['data'][0]
        return self._config.get('stick_resolution', -1)

    @Slot(int)
    def setPoll(self, index):
        if self._prof.POLL_RATE is None or not 0 <= index < len(self._prof.POLL_RATES):
            return
        if self._prof is profiles.G7_SE:
            if not self.pollRateEditable:
                return
            key = ('se_rate',)
            if all(value == index for value in self._se_rates.values()):
                self._pending.pop(key, None)
                self.pendingChanged.emit()
                return
            self._queue(g7se.POLL_RATE, [g7se.RATE_CODES[index]],
                        'Poll rate' if g7se.RATE_PER_PROFILE else 'Poll rate (all profiles)',
                        g7se.POLL_RATES[index], key=key, kind='se_rate')
            self._pending[key]['generation'] = control.generation()
            return
        self._queue(self._prof.POLL_RATE, [index], 'Poll rate', self._prof.POLL_RATES[index])

    @Slot(str, result=bool)
    def canCombo(self, source):
        """Whether this button can hold a key combo (#30): the Cyclone-protocol
        pads' full records, verified on a Cyclone 2."""
        addr = self._remap_addr.get(source)
        return (addr is not None and profiles.is_recognized()
                and self._prof.remap_len(addr) == 1 + cfg.COMBO_MAX_KEYS)

    @Property('QVariantList', notify=controllerChanged)
    def remapSources(self):
        if self._prof is profiles.G7_SE and not self._se_configuration_supported():
            return []
        return [name for name, _ in self._prof.REMAP_SLOTS]

    @Property(bool, notify=controllerChanged)
    def hasContinuousTrigger(self):
        return bool(self._prof.CONTINUOUS_TRIGGER_SLOTS)

    @Slot(str, bool, result=bool)
    def setContinuousTrigger(self, source, on):
        """Stage one onboard flag only after this unit/profile has been read."""
        edit = state.get('edit_profile') or state.get('profile')
        addr = self._continuous_addr.get(source)
        flags = self._config.get('continuous_trigger', {})
        if (addr is None or self._prof is not profiles.CYCLONE
                or profiles.active() is not self._prof or not profiles.is_recognized()
                or self._backup_busy or not state.get('connected')
                or self._driving != state.get('driving')
                or state.get('driving') != state.get('selected')
                or self._loaded_profile != edit or self._config_loading is not None
                or self._config_generation != control.generation()
                or flags.get(source, -1) not in (0, 1)):
            return False
        if source in dict(self._prof.MACRO_SLOTS):
            if (self._macro_profile != edit or self._macro_loading
                    or source not in self._macros or self._macros[source]['enable']):
                return False
        gen = self._config_generation
        self._queue(addr, [int(on)], 'Continuous Trigger ' + source,
                    'On — tap to hold/release' if on else 'Off — hold normally',
                    kind='continuous_trigger')
        self._pending[(edit, addr)]['generation'] = gen
        return True

    @Property('QVariantList', constant=True)
    def remapTargets(self):
        targets = self._prof.REMAP_TARGETS
        return [cfg.REMAP_NONE] + [name for name, _code in targets]

    @Slot(str, str)
    def setRemap(self, source, target):
        if self._prof in (profiles.G7_SE, profiles.NOVA_2_LITE):
            code = dict(self._prof.REMAP_TARGETS).get(target)
            if target == cfg.REMAP_NONE:
                code = -1
            if code is not None:
                self.setRemapCode(source, code)
            return
        addr = self._remap_addr.get(source)
        if addr is not None:
            if target == cfg.REMAP_NONE and addr in self._prof.REMAP_DEFAULTS:
                self.setRemapCode(source, -1)
                return
            self._queue(addr, self._remap_record(addr, cfg.remap_write_bytes(target)),
                        'Remap ' + source, target)

    @Slot(str, int)
    def setRemapCode(self, source, code):
        """Rebind a source to any target CODE — gamepad, keyboard or mouse (they
        all write [type=0x01, code]); code < 0 clears it to Default ([00 00] or
        the slot's factory self-code if declared in REMAP_DEFAULTS)."""
        addr = self._remap_addr.get(source)
        if addr is None:
            return
        if self._prof is profiles.G7_SE:
            edit = state.get('edit_profile') or state.get('profile')
            if (not g7se.CONFIGURATION_VERIFIED or profiles.active() is not self._prof or self._backup_busy
                    or not state.get('connected') or not state.get('config_claimed')
                    or self._driving != state.get('driving')
                    or state.get('driving') != state.get('selected')
                    or self._loaded_profile != edit or self._config_loading is not None
                    or self._config_generation != control.generation()
                    or source not in self._config.get('remap', {})):
                return
            try:
                data = g7se.remap_record(code, addr)
            except ValueError:
                return
            self._queue(addr, data, 'Rebind ' + source,
                        cfg.REMAP_NONE if code == -1 else self.targetLabel(code), kind='se_remap')
            self._pending[(edit, addr)]['generation'] = self._config_generation
            return
        if self._prof is profiles.NOVA_2_LITE:
            # T4N2 encodes a button mapped to itself as Default and reads it
            # back as [00 00]. Stage that same value so Save can verify it.
            code = -1 if code < 0 else code & 0xff
            targets = dict(self._prof.REMAP_TARGETS)
            if code != -1 and code not in targets.values():
                return
            if code == targets.get(source):
                code = -1
            # Save may already be applying a different snapshot. Keep a newer
            # selection pending even when it matches the old loaded value.
            if not self._backup_busy and self._config.get('remap', {}).get(source) == code:
                edit = state.get('edit_profile') or state.get('profile')
                pkey = (self._prof.profile_bank(edit), addr)
                if self._pending.pop(pkey, None) is not None:
                    self.pendingChanged.emit()
                return
        if code < 0:
            default_code = self._prof.REMAP_DEFAULTS.get(addr)
            data = [0x01, default_code] if default_code is not None else [0x00, 0x00]
        elif code > 0xff:
            if not self.canCombo(source):
                return                                  # this slot holds one key only
            keys = cfg.unpack_combo(code)
            data = [0x01] + keys + [0x00] * (cfg.COMBO_MAX_KEYS - len(keys))
        else:
            data = [0x01, code & 0xff]
        label = cfg.REMAP_NONE if code < 0 else self.targetLabel(code)
        self._queue(addr, self._remap_record(addr, data), 'Rebind ' + source, label)

    def _remap_record(self, addr, data):
        """The bytes a rebind writes. Cyclone-protocol pads also get their combo
        keys cleared (cfg.full_remap_record); the G7 Pro's records differ."""
        if self._prof.remap_len(addr) == 4:
            return cfg.full_remap_record(data)
        return data

    _SE_EXTRAS = ('st_sensitivity', 'rs_sensitivity', 'st_invert_x', 'st_invert_y',
                  'rs_invert_x', 'rs_invert_y', 'vib_trigger_l', 'vib_trigger_r')

    @Slot(str, int)
    def setG7Extra(self, name, value):
        """Stage one approved G7-only (or Nova 2 Lite D-pad) setting."""
        if self._prof is profiles.NOVA_2_LITE and name in ('dpad_swap', 'dpad_lock'):
            x = self._prof.extras
            addr = x['DPAD_SWAP' if name == 'dpad_swap' else 'DPAD_LOCK']
            encoded = 1 if value else 0
            self._queue(addr, [encoded], name.replace('_', ' ').title(),
                        'On' if encoded else 'Off')
            return
        if self._prof is profiles.G7_SE:
            if not self._se_full_view() or name not in self._SE_EXTRAS:
                return
        elif self._prof is not profiles.G7_PRO:
            return
        x = self._prof.extras
        profile = self._prof.profile_bank(state.get('edit_profile') or state.get('profile'))
        enc = {
            'vib_trigger_l': ('VIB_TRIG_L', lambda v: max(0, min(100, v))),
            'vib_trigger_r': ('VIB_TRIG_R', lambda v: max(0, min(100, v))),
            'st_sensitivity': ('ST_SENS', lambda v: max(0, min(100, v))),
            'rs_sensitivity': ('RS_SENS', lambda v: max(0, min(100, v))),
            'st_resolution': ('ST_RESOLUTION', lambda v: 12 - max(8, min(12, v))),
            'rs_resolution': ('RS_RESOLUTION', lambda v: 12 - max(8, min(12, v))),
            'st_invert_x': ('ST_INVERT_X', lambda v: 1 if v else 0),
            'st_invert_y': ('ST_INVERT_Y', lambda v: 1 if v else 0),
            'rs_invert_x': ('RS_INVERT_X', lambda v: 1 if v else 0),
            'rs_invert_y': ('RS_INVERT_Y', lambda v: 1 if v else 0),
            'dpad_swap': ('DPAD_SWAP', lambda v: 1 if v else 0),
            'dpad_lock': ('DPAD_LOCK', lambda v: 1 if v else 0),
        }
        # only the registers this model has (the G7 SE maps a subset)
        simple = {k: (x[reg], f(value)) for k, (reg, f) in enc.items() if reg in x}
        if name in simple:
            addr, encoded = simple[name]
            self._config[name] = value
            self._queue(addr, [encoded], name.replace('_', ' ').title(), value,
                        bank=profile, key=('g7', profile, name))
            return
        if name in ('vib_force_l', 'vib_sync_l', 'vib_force_r', 'vib_sync_r'):
            side = name[-1]
            self._config[name] = bool(value)
            force = bool(self._config.get('vib_force_' + side))
            sync = bool(self._config.get('vib_sync_' + side))
            addr = x['VIB_MODE_L' if side == 'l' else 'VIB_MODE_R']
            encoded = (1 if force else 0) | (2 if sync else 0)
            self._queue(addr, [encoded], side.upper() + ' trigger Force/Sync',
                        ('Force ' if force else '') + ('Sync' if sync else ''),
                        bank=profile, key=('g7', profile, 'vib_flags_' + side))
            return
        if name in ('dock_auto', 'dock_brightness'):
            addr = x['DOCK_AUTO' if name == 'dock_auto' else 'DOCK_BRIGHT']
            encoded = (1 if value else 0) if name == 'dock_auto' else max(0, min(100, value))
            self._config[name] = value
            self._queue(addr, [encoded], name.replace('_', ' ').title(), value,
                        bank=0x20, key=('g7', 0x20, name))
        if name == 'sleep_minutes' and 'DOCK_SLEEP' in x:
            minutes = int(value)
            if not 1 <= minutes <= 255:
                return          # 0 is untested on the G7 Pro; one byte holds the rest
            self._config[name] = minutes
            self._queue(x['DOCK_SLEEP'], [minutes], 'Sleep timer', f'{minutes} min',
                        bank=0x20, key=('g7', 0x20, name))

    def _curve_block(self, key, name, intensity=100, points=None):
        """Build the curve block for `key` in the ACTIVE profile's format: a
        3-point padded block ([type,int,0,0,pts], Cyclone + 8K triggers) or a
        5-point block ([type,int,pts], 8K sticks). Custom points from the (3-point)
        editor are resampled to the block's point-count so the block is always the
        right length."""
        npts = self._prof.curve_npts(key)
        if npts == 3:
            if name == 'Custom':
                pts = [(int(p[0]), int(p[1])) for p in (points or [])]
                return cfg.custom_curve_block(pts)
            blk = cfg.preset_curve_block(name, intensity)
            return blk if blk is not None else cfg.curve_block(name)
        # 5-point (8K sticks): motion-style block, resample custom points to npts.
        type_idx = 3 if name == 'Custom' else cfg.CURVE_NAMES.index(name)
        cpts = _resample_points([(int(p[0]), int(p[1])) for p in points], npts) \
            if (name == 'Custom' and points) else None
        return motion.curve_block(npts, type_idx, intensity, cpts)

    @Slot(str, str, 'QVariantList')
    def setCurve(self, key, name, points):
        if key not in self._curve_addr:
            return
        self._queue(self._curve_addr[key], self._curve_block(key, name, 100, points),
                    key.upper() + ' curve', name)

    @Slot(str, str, int)
    def setCurveIntensity(self, key, name, intensity):
        """Write a preset curve warped to `intensity` (0..100): 100 = standard
        preset, 0 = inverse, 50 = linear. Matches the official app, which stores
        the strength in the block's byte +1 and in the (re-warped) control points."""
        if key not in self._curve_addr:
            return
        self._queue(self._curve_addr[key], self._curve_block(key, name, intensity),
                    key.upper() + ' curve', '%s %d%%' % (name, intensity))

    def _fold(self, addr, data):
        """Mirror a written value back into the cached config snapshot so the
        editor doesn't re-seed a stale value after Save (the 'second edit reverts
        the first' bug: the device was correct, but our cache wasn't)."""
        if addr in self._addr_to_scalar:
            self._config[self._addr_to_scalar[addr]] = data[0]
        elif addr in self._addr_to_curve:
            self._config[self._addr_to_curve[addr] + '_curve'] = {
                'type': cfg.curve_index(data[0]),
                'points': [list(p) for p in cfg.curve_points(data)]}
        elif addr in self._addr_to_traj:
            self._config[self._addr_to_traj[addr] + '_traj'] = cfg.enum_index(data[0], cfg.TRAJ)
        elif addr in self._addr_to_hair:
            side = self._addr_to_hair[addr]
            self._config[side + '_hair'] = cfg.enum_index(data[0], cfg.HAIR_MODES)
            if len(data) >= 3:                       # full [mode,min,max] block write
                self._config[side + '_hair_min'] = data[1]
                self._config[side + '_hair_max'] = data[2]
        elif (addr - 1) in self._addr_to_hair:       # individual min-threshold byte
            self._config[self._addr_to_hair[addr - 1] + '_hair_min'] = data[0]
        elif (addr - 2) in self._addr_to_hair:       # individual max-threshold byte
            self._config[self._addr_to_hair[addr - 2] + '_hair_max'] = data[0]
        elif addr == self._prof.POLL_RATE:
            self._config['poll'] = data[0]
        elif addr == self._prof.SHARED_STICK_RESOLUTION:
            self._config['stick_resolution'] = 12 - data[0]
        elif addr in self._addr_to_remap:
            rec = self._config.setdefault('remap', {})
            if self._prof is profiles.G7_SE:
                code = g7se.decode_remap(data, addr)
            else:
                code = cfg.decode_remap_record(data)
                if code >= 0 and self._prof.REMAP_DEFAULTS.get(addr) == code:
                    code = -1
            rec[self._addr_to_remap[addr]] = code
        elif addr in self._addr_to_continuous:
            self._config.setdefault('continuous_trigger', {})[
                self._addr_to_continuous[addr]] = cfg.continuous_trigger_state(data)
        elif 'DPAD_SWAP' in self._prof.extras and addr == self._prof.extras['DPAD_SWAP']:
            self._config['dpad_swap'] = bool(data[0])
        elif 'DPAD_LOCK' in self._prof.extras and addr == self._prof.extras['DPAD_LOCK']:
            self._config['dpad_lock'] = bool(data[0])

    @Slot()
    def applyConfig(self):
        # Every controller on the family register protocol saves through ONE
        # path: snapshot -> recovery file -> write -> read-back verify ->
        # rollback on failure (register_transaction). It used to be reserved for
        # Continuous Trigger batches (#22) while everything else took the path
        # below; two save paths drift. The G7 Pro keeps the path below -- its
        # writes go over its own enveloped channel with per-field quirks.
        if self._prof.write_style in ('cyclone', 'g7se', 'gip', 't4n2'):
            self._apply_transactional()
            return
        if self._prof.write_style == 'supernova':
            self._apply_supernova()
            return
        if self._prof is profiles.G7_PRO and state.get('g7_pad_absent'):
            # keep the staged edits: they apply once the pad answers again
            self._set_apply_status("Apply refused: the controller isn't answering "
                                   'the dongle. Turn it on, then Apply again.')
            return
        if self._backup_busy or not self._pending:
            return
        # Edits stay staged until their write lands (#88, found by @Marcio2AA):
        # this path used to fold every edit into the cache and clear the queue
        # BEFORE writing, so a refused first write (no claimed session, e.g.
        # the udev rule missing) lost every edit with no message, and a write
        # failing midway reported only the writes before it ("Applied 2/2").
        if (self._prof is profiles.G7_PRO
                and (not state.get('config_claimed') or state.get('driving') is None
                     or state.get('driving') != state.get('selected'))):
            reason = ('no permission to open it over USB; install the udev rule and replug it'
                      if state.get('access') == 'no-access' else state.get('config_status') or '')
            self._set_apply_status("Apply refused: the controller isn't open for configuration"
                                   + (f' ({reason})' if reason else '')
                                   + '. Your edits are kept.')
            return
        edit = state.get('edit_profile') or state.get('profile')
        default_bank = self._prof.profile_bank(edit)
        if default_bank is None:
            self._set_apply_status('Apply refused: no profile selected to edit. '
                                   'Your edits are kept.')
            return
        snapshot_pending = copy.deepcopy(self._pending)
        snapshot_motion = copy.deepcopy(self._m) if self._m_dirty else None
        jobs = [(key, r, r.get('bank', default_bank), r['addr'], list(r['data']))
                for key, r in snapshot_pending.items()]
        kb_keys = set()
        if self._prof is profiles.G7_PRO and g7pro.keyboard_binds_limited(state.get('firmware')):
            # Keyboard/mouse binds on firmware 2.55 (#88; see protocol.py): never
            # wired, never on the running profile, one per session, after the
            # other edits.
            kb = [(key, bank, g7pro.keyboard_bind_name(addr, data))
                  for key, _r, bank, addr, data in jobs]
            kb = [(key, bank, name) for key, bank, name in kb if name]
            if kb:
                names = ', '.join(name for _key, _bank, name in kb)
                if state.get('wired'):
                    self._set_apply_status(
                        f'Apply refused: on this firmware, keyboard and mouse binds ({names}) '
                        'can only be saved through the wireless dongle. Connect the '
                        'controller by its dongle and Save again. Your edits are kept.')
                    return
                if any(bank == self._prof.profile_bank(state.get('profile'))
                       for _key, bank, _name in kb):
                    self._set_apply_status(
                        f'Apply refused: on this firmware, keyboard and mouse binds ({names}) '
                        "can't be saved to the profile the controller is using. Edit "
                        'another profile, Save, then switch the controller to it. Your '
                        'edits are kept.')
                    return
                kb_keys = {key for key, _bank, _name in kb}
                jobs.sort(key=lambda job: job[0] in kb_keys)    # stable: kb binds last

        prof = self._prof
        style = prof.write_style           # capture: don't reframe if we switch
        gen = control.generation()         # pin to the live device session
        self._backup_busy = True           # one Apply at a time
        self.backupBusyChanged.emit()
        self._set_apply_status('Applying…')
        def run():
            written, failed_at = [], None
            kb_written = []
            session = gen
            verified = False
            try:
                if kb_keys:
                    state['g7_kb_writing'] = True
                for key, r, bank, addr, data in jobs:
                    if key in kb_keys:
                        if not kb_written:
                            # confirm the other edits while the pad still answers
                            self._verify_applied(written, session)
                            verified = True
                        else:
                            # the pad refuses everything after a keyboard bind
                            # until a new session: reopen it before the next one
                            session = self._g7_new_session(session)
                            if session is None:
                                failed_at = addr
                                break
                    # write_reg refuses once the handle is rebound, so a controller
                    # switch mid-Apply drops the remaining edits rather than writing
                    # them to the newly-selected unit.
                    if not control.write_reg(bank, addr, list(data), write_style=style,
                                             gen=session):
                        failed_at = addr
                        break
                    # landed: it's the new baseline; unstage it unless the user
                    # staged the same field again meanwhile
                    if r.get('kind') != 'motion':      # motion isn't in the config cache
                        self._fold(addr, data)
                    if self._pending.get(key) == r:
                        del self._pending[key]
                    expected = list(data)
                    if (prof is profiles.G7_PRO and addr in g7pro.TRIGGER_REMAPS
                            and expected[:2] == [0, 0]):
                        expected = [0]
                    elif (prof is profiles.G7_PRO
                          and addr in {a for _n, a in g7pro.REMAP_SLOTS}
                          and expected[:2] == [0, 0]):
                        expected = [0]
                    (kb_written if key in kb_keys else written).append((bank, addr, expected))
                    time.sleep(0.03)   # these controllers DROP back-to-back vendor
                                       # commands (a multi-byte curve block right after
                                       # another edit is the classic casualty); pace
                                       # each write like the reset path already does
                if failed_at is None:
                    if snapshot_motion is not None:    # staged motion is the baseline
                        self._m_loaded = snapshot_motion
                        self._m_dirty = self._m != snapshot_motion
                    self._m_init = {}                  # the staged full blocks went out
                if kb_written:
                    # read the keyboard binds back in a fresh session too
                    fresh = self._g7_new_session(session) if session is not None else None
                    if fresh is not None:
                        self._verify_applied(written + kb_written, fresh)
                    else:
                        self._set_apply_status('⚠ Keyboard binds sent, but the controller '
                                               "didn't reconnect to confirm them.")
                elif not verified:
                    self._verify_applied(written, gen)
                written = written + kb_written
                if failed_at is not None:
                    self._set_apply_status(
                        f'⚠ Save stopped at {self._addr_name(failed_at)}: '
                        f'{len(written)} of {len(jobs)} written, the other '
                        f'{len(jobs) - len(written)} kept. Check the controller is '
                        'connected, then Save again.')
                if prof is profiles.G7_PRO:
                    # a re-read discards staged edits: only once none are left
                    if not self._pending:
                        self._loaded_profile = None
                    if any(bank == 0x20 for bank, _addr, _data in written):
                        self._g7_dock = None
            except Exception as e:
                self._set_apply_status(f'Apply failed: {e}. Unsaved edits are kept.')
            finally:
                state['g7_kb_writing'] = False
                self._backup_busy = False
                self.backupBusyChanged.emit()
                self.pendingChanged.emit()
        threading.Thread(target=run, daemon=True).start()

    def _g7_new_session(self, gen, timeout=10.0):
        """Have the reader close the G7 session and open a new one (firmware
        2.55 refuses everything after a keyboard bind until then, #88), and
        wait for it. Returns the new session's generation, or None."""
        state['g7_restart'] = True
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            new = control.generation()
            if (new != gen and state.get('config_claimed')
                    and state.get('driving') is not None
                    and state.get('driving') == state.get('selected')):
                time.sleep(0.5)            # a few heartbeats before writing
                return new if control.generation() == new else None
            time.sleep(0.05)
        state.pop('g7_restart', None)
        return None

    def _apply_transactional(self):
        if self._backup_busy or not self._pending:
            return
        if self._prof is profiles.G7_SE and not g7se.CONFIGURATION_VERIFIED:
            self._set_apply_status('Apply refused: G7 SE cold-start replies remain unverified')
            return
        if (self._prof.write_style not in ('cyclone', 'g7se', 'gip', 't4n2') or profiles.active() is not self._prof
                or not profiles.is_recognized() or not state.get('connected')
                or self._driving != state.get('driving')
                or state.get('driving') != state.get('selected')):
            self._set_apply_status('Apply refused: controller selection changed; reload its settings')
            return
        snapshot_pending = copy.deepcopy(self._pending)
        snapshot_motion = copy.deepcopy(self._m) if self._m_dirty else None
        changes = [(r['bank'], r['addr'], list(r['data'])) for r in snapshot_pending.values()]
        try:
            for r in snapshot_pending.values():
                if self._prof is profiles.G7_SE:
                    edit = state.get('edit_profile') or state.get('profile')
                    if (r.get('generation') != control.generation() or r['bank'] != edit
                            or self._loaded_profile != edit or not state.get('config_claimed')):
                        raise ValueError('G7 SE settings belong to an older session/profile; reload')
                    if r.get('kind') == 'se_rate':
                        if r['addr'] != g7se.POLL_RATE or not self.pollRateEditable:
                            raise ValueError('G7 SE report-rate values must be reloaded')
                        g7se.rate_write(1, r['bank'], r['data'])
                    else:
                        g7se.settings_write(1, r['bank'], r['addr'], r['data'])
                if r.get('kind') == 'continuous_trigger':
                    edit = state.get('edit_profile') or state.get('profile')
                    if (r.get('generation') != control.generation()
                            or r['bank'] != edit or self._loaded_profile != edit):
                        raise ValueError('Continuous Trigger settings belong to an older session/profile; reload')
            if self._prof is not profiles.G7_SE:
                backup._validate_writes(changes)
        except ValueError as e:
            self._set_apply_status(f'Apply refused: {e}')
            return
        if self._prof is profiles.G7_SE:
            control.cancel_se_rate_reads()
            self._se_rate_deadline = None
            # One user edit, four captured writes. Remaps precede rate changes.
            changes = [(r['bank'], r['addr'], list(r['data'])) for r in snapshot_pending.values()
                       if r.get('kind') != 'se_rate']
            for r in snapshot_pending.values():
                if r.get('kind') == 'se_rate':
                    changes.extend((bank, g7se.POLL_RATE, list(r['data']))
                                   for bank in g7se.rate_banks(r['bank']))
        prof, gen = self._prof, control.generation()
        edit_profile = state.get('edit_profile') or state.get('profile')
        original_profile = control.expected_profile()
        switched = [False]          # did select() move off the user's profile?
        self._backup_busy = True
        self.backupBusyChanged.emit()
        self._set_apply_status('Backing up and applying…')

        def check_session():
            if (gen != control.generation() or self._prof is not prof
                    or profiles.active() is not prof
                    or not state.get('connected')
                    or (state.get('edit_profile') or state.get('profile')) != edit_profile
                    or self._driving != state.get('driving')
                    or state.get('driving') != state.get('selected')):
                raise OSError('device session changed')

        def select(bank):
            check_session()
            if prof is profiles.G7_SE:
                return  # SE bank reads/writes do not require activating the bank.
            if bank in prof.profile_banks:
                # the shared confirmed switch (never a raw 0x07: set_profile
                # refuses models where it's destructive, e.g. the Kaleid). It
                # returns at once, without settling, when the pad has already
                # confirmed `bank`.
                if not control.profile_confirmed(bank):
                    switched[0] = True
                if not control.switch_profile(bank, gen=gen, check=check_session):
                    raise OSError('could not switch to the edited profile')

        def read(bank, addr, length):
            select(bank)
            # One reply carries at most read_chunk bytes, and a lighting record is
            # 124: read it in the same pieces the lighting poll uses.
            step = prof.read_chunk
            parts = [(bank, addr + off, min(step, length - off))
                     for off in range(0, length, step)]
            control.request_regs(parts)
            out = {}
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and len(out) < len(parts):
                check_session()
                for _b, a, _ln in parts:
                    if a not in out:
                        raw = control.reg_result(bank, a)
                        if raw is not None:
                            out[a] = list(raw)
                time.sleep(0.04)
            if len(out) < len(parts):
                raise OSError(f'no register reply at 0x{addr:04x}')
            raw = [b for _b, a, ln in parts for b in out[a][:ln]]
            if prof is profiles.G7_SE:
                g7se.settings_write(1, bank, addr, raw)   # refuses a record it can't decode
            if (bank in prof.profile_banks and addr in self._addr_to_continuous
                    and length == 1 and cfg.continuous_trigger_state(raw) < 0):
                raise OSError(f'unknown Continuous Trigger flag at 0x{addr:04x}; write refused')
            return raw

        def write(bank, addr, data):
            select(bank)
            ok = control.write_reg(bank, addr, data, write_style=prof.write_style, gen=gen)
            time.sleep(0.03)
            return ok

        def run():
            try:
                base = os.environ.get('XDG_DATA_HOME') or os.path.expanduser('~/.local/share')
                # poll rate: written last, no read-back -- the 8K and Tarantula
                # re-enumerate on this change (seen in USB captures and live)
                # (the G7 SE doesn't re-enumerate, so its rate is read back)
                unverified = ({(b, a) for b, a, _d in changes
                               if a == prof.POLL_RATE and b in prof.profile_banks}
                              if prof.POLL_RATE is not None and prof is not profiles.G7_SE else set())
                ok, message = register_transaction.apply(
                    changes, read, write, os.path.join(base, 'deadband', 'controller-backups'),
                    prof.name, unverified=unverified, recovery_blocks=prof.write_style == 't4n2')
                if ok:
                    for key, r in snapshot_pending.items():
                        if r.get('kind') == 'lighting':
                            # the pad now holds it: it's the new read-back
                            base = self._light_loaded.get(r['addr'])
                            if base is not None:
                                base[:len(r['data'])] = r['data']
                        elif r.get('kind') != 'motion':
                            self._fold(r['addr'], r['data'])
                        if self._pending.get(key) == r:
                            del self._pending[key]
                    if snapshot_motion is not None:
                        self._m_loaded = snapshot_motion
                        self._m_dirty = self._m != snapshot_motion
                    self._m_init = {}
                    # A fresh poll discards pending edits. Defer it if the user
                    # staged another edit while this batch was being applied.
                    if not self._pending:
                        self._loaded_profile = None
                        self._config_loading = None
                if prof is profiles.G7_SE and any(r.get('kind') == 'se_rate'
                                                     for r in snapshot_pending.values()):
                    self._se_rate_scope = None
                    self._se_rates = {}
                    self._config.pop('poll', None)
                    self.pollRateStateChanged.emit()
                self._set_apply_status(message)
                self.pendingChanged.emit()
            except Exception as e:
                self._set_apply_status(f'Apply refused: {e}')
            finally:
                # back to the user's profile -- only if Save left it, and
                # confirmed, so the next Save can't trust a stale answer
                if (switched[0] and prof is not profiles.G7_SE
                        and original_profile in prof.profile_banks and gen == control.generation()
                        and self._prof is prof and profiles.active() is prof
                        and self._driving == state.get('driving') == state.get('selected')):
                    if not control.switch_profile(original_profile, gen=gen):
                        self._set_apply_status(self._apply_status + '  · the controller may still '
                                               f'be on another profile; switch back to {original_profile}')
                self._backup_busy = False
                self.backupBusyChanged.emit()
        threading.Thread(target=run, daemon=True).start()

    def _apply_supernova(self):
        """Apply staged Super Nova edits through its editor: per block, the read
        bytes with only the edited field changed, written, read back, rolled
        back across blocks on any failure, then saved once (editor.apply_edits).
        Edits stay staged until the Apply succeeds, as on the other pads; then
        the config is re-read, so the pages show what the pad holds."""
        if self._backup_busy or self._sn_applying or not self._pending:
            return
        if (profiles.active() is not self._prof or not profiles.is_recognized()
                or self._driving != state.get('driving')
                or state.get('driving') != state.get('selected')):
            self._set_apply_status('Apply refused: controller selection changed; reload its settings')
            return
        snapshot_pending = copy.deepcopy(self._pending)
        edits = {r['addr']: bytes(r['data']) for r in snapshot_pending.values()}
        gen = control.generation()           # pin to the live device session
        self._sn_applying = True              # the battery poll stays off the pad
        self._backup_busy = True              # one Apply at a time
        self.backupBusyChanged.emit()
        self._set_apply_status('Applying…')

        def run():
            try:
                written = sn_editor.apply_edits(control.SuperNovaSession(gen), edits)
            except Exception as e:
                self._set_apply_status(f'⚠ Nothing saved: {e} (your edits are still staged)')
            else:
                for key, r in snapshot_pending.items():
                    if self._pending.get(key) == r:
                        del self._pending[key]
                # A re-read discards pending edits. Defer it if the user staged
                # another edit while this batch was being applied.
                if not self._pending:
                    self._loaded_profile = None   # re-read what the pad now holds
                self._set_apply_status(
                    'Applied ✓  %d block(s) written, read back and saved' % len(written)
                    if written else 'No changes to apply')
                self.pendingChanged.emit()
            finally:
                self._sn_applying = False
                self._backup_busy = False
                self.backupBusyChanged.emit()
        threading.Thread(target=run, daemon=True).start()

    def _set_apply_status(self, msg):
        self._apply_status = msg
        self.applyStatusChanged.emit()

    def _verify_applied(self, written, gen):
        """Read every just-written register straight back and compare to what we
        sent — the only way to KNOW an edit landed on the hardware (a write that's
        silently dropped, e.g. the pad not in Xbox mode or a dongle that doesn't
        forward vendor writes, looks identical to a successful one otherwise).
        Surfaces a pass/mismatch summary to the UI and the console."""
        import sys
        if not written or gen != control.generation():
            self._set_apply_status('')
            return
        # queue fresh reads (clears any stale cached value for these addrs)
        control.request_regs([(bank, addr, len(data)) for bank, addr, data in written])
        pending = {(bank, addr) for bank, addr, _ in written}
        got = {}
        deadline = time.time() + 2.5
        while pending and time.time() < deadline and gen == control.generation():
            for bank, addr, data in written:
                if (bank, addr) in pending:
                    r = control.reg_result(bank, addr)
                    if r is not None:
                        got[(bank, addr)] = list(r)
                        pending.discard((bank, addr))
            time.sleep(0.04)

        ok, bad, unknown = 0, [], 0
        for bank, addr, data in written:
            r = got.get((bank, addr))
            if r is None:
                unknown += 1
            elif r[:len(data)] == data:
                ok += 1
            else:
                bad.append((bank, addr, data, r[:len(data)]))

        total = len(written)
        for bank, addr, data, r in bad:
            print('[apply] MISMATCH @%s bank%d: wrote %s, read %s'
                  % (self._addr_name(addr), bank,
                     ' '.join('%02x' % b for b in data),
                     ' '.join('%02x' % b for b in r)), file=sys.stderr)
        if unknown:
            print('[apply] %d/%d writes could not be read back (no reply)'
                  % (unknown, total), file=sys.stderr)
        print('[apply] verified %d/%d writes confirmed on device' % (ok, total),
              file=sys.stderr)

        if ok == total:
            self._set_apply_status('Applied ✓  %d/%d confirmed' % (ok, total))
        elif ok == 0 and unknown == total and state.get('g7_rejecting'):
            self._set_apply_status('⚠ The controller refused this setting and stopped '
                                   'answering. Unplug and replug it; the setting was '
                                   'not saved.')
        elif ok == 0 and unknown == total:
            self._set_apply_status('⚠ Could not confirm — no read-back '
                                   '(is the controller in Xbox mode?)')
        else:
            self._set_apply_status('⚠ %d/%d confirmed, %d not applied'
                                   % (ok, total, total - ok))

    def _addr_name(self, addr):
        if addr in self._addr_to_scalar:
            return self._addr_to_scalar[addr]
        if addr in self._addr_to_curve:
            return self._addr_to_curve[addr] + '_curve'
        if addr in self._addr_to_traj:
            return self._addr_to_traj[addr] + '_traj'
        if addr in self._addr_to_hair:
            return self._addr_to_hair[addr] + '_hair'
        return '0x%04x' % addr

    @Property(str, notify=applyStatusChanged)
    def applyStatus(self):
        return self._apply_status

    @Slot()
    def clearApplyStatus(self):
        self._set_apply_status('')

    @Slot()
    def discardConfig(self):
        self._pending = {}
        self.pendingChanged.emit()
        self.configLoaded.emit()        # snap controls back to last-loaded values
        self._m_init = {}
        if self._m_dirty:               # motion edits live in self._m: restore it
            self._m = copy.deepcopy(self._m_loaded)
            self._m_dirty = False
            self.motionLoaded.emit()

    # Documented default analog config (shared across the vendor family). Used to
    # reset a profile on models WITHOUT a captured factory image (e.g. the 8K).
    # Remaps are intentionally NOT auto-cleared here: the correct "default record"
    # differs per slot (face buttons keep a self/default record, paddles are blank)
    # and a wrong write could disable a button -- clearing remaps is a separate,
    # per-slot action. Stick DZ min uses the RE'd Cyclone default (10); revisit if
    # an 8K factory capture shows otherwise.
    _DEFAULT_SCALARS = {
        'VIB_L': 75, 'VIB_R': 75, 'POLL_RATE': 2,
        'ST_DZ_MIN': 5, 'ST_DZ_MAX': 100, 'ST_ADZ_MIN': 0, 'ST_ADZ_MAX': 100,
        'RS_DZ_MIN': 5, 'RS_DZ_MAX': 100, 'RS_ADZ_MIN': 0, 'RS_ADZ_MAX': 100,
        'LT_DZ_MIN': 5, 'LT_DZ_MAX': 95, 'LT_ADZ_MIN': 0, 'LT_ADZ_MAX': 100,
        'RT_DZ_MIN': 5, 'RT_DZ_MAX': 95, 'RT_ADZ_MIN': 0, 'RT_ADZ_MAX': 100,
        'ST_TRAJ': 0, 'RS_TRAJ': 0, 'LT_HAIR': 0, 'RT_HAIR': 0,
    }

    def _write_generic_defaults(self, bank, style, gen):
        # These controllers DROP back-to-back vendor commands, so pace each write
        # (else a field like LT adz-max silently doesn't land and stays at 0).
        p = self._prof
        ok = [True]
        def w(addr, data):
            if addr is not None and ok[0]:
                ok[0] = control.write_reg(bank, addr, data, write_style=style, gen=gen)
                time.sleep(0.03)
        for attr, val in self._DEFAULT_SCALARS.items():
            w(getattr(p, attr, None), self._default_scalar_bytes(p, attr, val))
        for key, attr in (('st', 'ST_CURVE'), ('rs', 'RS_CURVE'),
                          ('lt', 'LT_CURVE'), ('rt', 'RT_CURVE')):
            w(getattr(p, attr, None), self._default_curve_bytes(p, key))
        return ok[0]        # False once a write is refused (and the rest skipped)

    @Slot()
    def resetProfileToDefault(self):
        """Reset the active profile to defaults, then re-read so every page
        reflects it. Models with a captured factory image (Cyclone) restore the
        exact out-of-box bytes; others (8K) get a field-by-field default write."""
        if not self.profileResetSupported or self._backup_busy:
            return          # a Save, restore or reset-all walk is switching profiles
        bank = self._prof.profile_bank(state['profile'])
        if bank is None:
            return
        self._drop_profile_pending()

        prof = self._prof
        style = prof.write_style            # capture: pin framing + session, so a
        gen = control.generation()          # mid-reset switch can't misroute writes
        def run():
            if prof.factory_reset:
                factory.restore_default_profile(bank, write_style=style, gen=gen)
            else:
                self._write_generic_defaults(bank, style, gen)
            self._loaded_profile = None     # force config re-read after writes land
            self._loaded_led_slot = None    # and lighting re-read
        threading.Thread(target=run, daemon=True).start()

    @Slot()
    def resetAllProfiles(self):
        """Reset ALL profile banks to defaults. A bank is only writable while its
        profile is active, so switch to each profile, reset its bank, then restore
        whichever profile was active. Reports through the backup status channel (it
        lives in the same Backup & Restore panel)."""
        if not self.profileResetSupported or self._backup_busy:
            return
        prof = self._prof
        banks = prof.profile_banks
        if not banks:
            return
        self._drop_profile_pending()
        self._backup_busy = self._walking = True
        self.backupBusyChanged.emit()
        style = prof.write_style
        gen = control.generation()
        original = control.expected_profile() or banks[0]
        def run():
            try:
                def stop(why, n):
                    left = (f"profile {n} wasn't" if n == banks[-1]
                            else f"profiles {n}–{banks[-1]} weren't")
                    if gen != control.generation():
                        why = 'The controller disconnected, or another one was selected'
                    else:
                        control.switch_profile(original, gen=gen)
                    self._backup_done(False, f'{why}, so {left} reset. Try again.')
                for i, n in enumerate(banks):
                    # confirmed: an unconfirmed switch would write profile n's
                    # defaults into whichever profile is still active
                    if not control.switch_profile(n, gen=gen):
                        return stop(f"The controller didn't switch to profile {n}", n)
                    # the lighting record is shared by every profile: write it once
                    if prof.factory_reset:
                        done = factory.restore_default_profile(n, lighting=(i == 0),
                                                               write_style=style, gen=gen)
                    else:
                        done = self._write_generic_defaults(n, style, gen)
                    if not done:
                        return stop(f"Profile {n}'s defaults couldn't all be written", n)
                    # still on n? an on-pad switch mid-write lands elsewhere
                    if state.get('profile') != n:
                        return stop(f'The controller changed profile while profile {n} '
                                    'was being reset', n)
                    self.backupProgress.emit(i + 1, len(banks))
                back = control.switch_profile(original, gen=gen)
                self._backup_done(True, 'Reset all %d profiles to defaults.' % len(banks)
                                  + ('' if back else ' The controller may still be on another '
                                     f'profile; switch it back to profile {original}.'))
            except Exception as e:
                self._backup_done(False, 'Reset all profiles failed: %s' % e)
        threading.Thread(target=run, daemon=True).start()

    # ------------------------------------------------------------- user actions
    @Slot(int)
    def setProfile(self, n):
        if n not in self._prof.profile_banks:
            return
        if self._prof is profiles.G7_SE and not self._se_configuration_supported():
            return
        if self._prof in (profiles.G7_PRO, profiles.G7_SE):
            state['edit_profile'] = n
            self._loaded_profile = None
            self._config_loading = None
            self._m = {}
            self._m_loaded = {}
            self._m_dirty = False
            self._m_init = {}
            self._m_profile = None
            self._m_loading = False
            self.motionLoaded.emit()
            if self._pending:
                self._drop_profile_pending()
            self.statusChanged.emit()
        else:
            state['edit_profile'] = n
            control.set_profile(n)

    @Slot(bool)
    def setConfigClaimed(self, claimed):
        """Claim/release the selected USB interface; the reader performs cleanup."""
        if not self.hasConfigSession or self._backup_busy:
            return
        state['config_wanted'] = bool(claimed)
        state['config_status'] = ('Connecting configuration…' if claimed
                                  else 'Releasing controller to games…')
        state['config_phase'] = 'claiming' if claimed else 'releasing'
        self.statusChanged.emit()

    @Slot(bool)
    def setButtonCapture(self, enabled):
        button_capture.enable(enabled)

    @Slot()
    def startReportTiming(self):
        self._report_timing.start(state.get('selected'))

    @Slot()
    def stopReportTiming(self):
        self._report_timing.stop()

    @Slot(result='QVariantMap')
    def reportTimingSnapshot(self):
        return self._report_timing.snapshot()

    @Slot()
    def rumbleTest(self):
        if self._prof is not None and self._prof.write_style == 'supernova':
            # Its test pulse always runs both motors; the per-slider tests cover it.
            self.rumbleTestStatus.emit(False, 'Use the test under each strength slider.')
            return
        control.rumble_test(on_done=self.rumbleTestStatus.emit)

    @Slot(int, int, int, int)
    def rumbleTriggers(self, left, right, trigger_left, trigger_right):
        """Refresh a bounded trigger preview; zero stops only its own session."""
        left, right, trigger_left, trigger_right = (
            max(0, min(255, v)) for v in (left, right, trigger_left, trigger_right))
        if (not profiles.is_recognized() or not self.hasVibration
                or profiles.active() is not self._prof
                or not state.get('connected') or state.get('demo')
                or (self.hasConfigSession and (not state.get('config_claimed')
                                              or not state.get('config_wanted')))
                or not state.get('driving')
                or state.get('selected') != state.get('driving')):
            left = right = trigger_left = trigger_right = 0
        if not (left or right or trigger_left or trigger_right):
            if self._trigger_rumble_session is not None:
                gen, style = self._trigger_rumble_session
                control.rumble(0, 0, gen=gen, write_style=style)
                self._trigger_rumble_session = None
            return
        if self._trigger_rumble_session is None:
            self._trigger_rumble_session = (control.generation(), self._prof.write_style)
        gen, style = self._trigger_rumble_session
        control.rumble(left, right, gen=gen, write_style=style,
                       trigger_left=trigger_left, trigger_right=trigger_right)

    @Slot(str, int)
    def rumbleMotorTest(self, motor, strength):
        """Preview one motor at the slider's percentage without saving settings."""
        if motor not in ('left', 'right', 'left_trigger', 'right_trigger'):
            self.rumbleTestStatus.emit(False, 'Unknown vibration motor.')
            return
        if motor.endswith('_trigger') and self._prof is not profiles.G7_PRO \
                and not self._se_full_view():
            self.rumbleTestStatus.emit(False, 'Trigger tests require a supported G7 Pro.')
            return
        percent = max(0, min(100, int(strength)))
        if self._prof is not None and self._prof.write_style == 'supernova':
            if self._sn_applying:
                self.rumbleTestStatus.emit(False, 'Wait for Apply to finish, then test.')
                return
            control.supernova_vibrate_test(motor, percent, on_done=self.rumbleTestStatus.emit)
            return
        amplitude = (percent * 255 + 50) // 100
        control.rumble_test(on_done=self.rumbleTestStatus.emit, motor=motor, strength=amplitude)
