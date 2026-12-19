"""
GameSir Cyclone 2 - read / connection loop
==========================================
The background side: keep the controller open, maintain the heartbeat, poll the
profile + lighting slot, and parse the 0x12 enhanced stream into shared `state`.

Survives unplugging the cable (it keeps working over the 2.4GHz dongle), mode
switches, and hidraw node renumbering on re-enumeration.
"""

import errno
import fcntl
import math
import os
import select
import struct
import sys
import threading
import time
import hidcompat as hid   # either python HID library; see hidcompat.py

from gs_common import (find_controllers, pick_live_node, firmware_version,
                       device_bcd, evdev_port, has_live_pad)
from vendors.gamesir.enhanced import parse_enhanced
from gs_state import state
import button_capture
import vendors.gamesir.control as control
import controller_profile as profiles
from vendors.gamesir.models.g7pro import protocol as g7pro
from vendors.gamesir.models.g7pro import handoff as g7handoff
from vendors.gamesir.models.kaleid import protocol as kaleid
from vendors.gamesir.models.g7se import protocol as g7se
from vendors.gamesir import known_ids
from vendors.gamesir.models.g7se import input as g7se_input
from vendors.gamesir.models.nova2lite import protocol as nova2lite
from vendors.gamesir.models.supernova import protocol as supernova


_active_usb_handle = None
_g7_transition_last = {}
# ⚠ DO NOT REDUCE. Upstream g7ctl calls this HANDSHAKE_MIN_INTERVAL and documents
# what it prevents: "Rapid re-enumeration is what wedges this firmware's read
# path: reads stop answering entirely while heartbeats and writes carry on, and
# nothing in software clears it -- not a host reboot, not dev.reset(), not a
# cable replug, not even the manual's own pinhole reset." The only cure is a
# physical Share+Menu -- which is also the combo that reaches a config
# identity, but erases every non-native binding on the active profile and
# the Shift layer. Five seconds of waiting is cheap next to that.
_G7_TRANSITION_INTERVAL = 5.0
_G7_TRANSITION_TIMEOUT = 10.0


def release_controller():
    """Best-effort synchronous release used by the GUI shutdown hook."""
    global _active_usb_handle
    state['config_wanted'] = False
    g7handoff.drop_lock()
    handle = _active_usb_handle
    if handle is not None:
        try:
            handle.close()
        except Exception:
            pass
        _active_usb_handle = None


def _is_wired(prof, pid, bcd):
    """Best-effort 'is this the WIRED controller vs its wireless dongle?' in NORMAL
    mode (True wired / False dongle / None unknown). The authoritative discriminator
    is the flash-header identity (GS_C2_Dongle vs GS_C2_ADC_DEVICE) but it's only
    readable in the loader; here we tell them apart from the USB identity we already
    opened. Used only for a DISPLAY hint + a firmware-panel warning — never to gate a
    flash (the in-loader identity guard does that).
      * 8K: each edition ships its own (wired, dongle) PID pair, so the profile
        declares which ids are the wired face (an idle dongle reads 0x0575).
      * Cyclone: the controller's own firmware is the 3.x namespace, the dongle's is
        1.x — so a bcdDevice >= 2.0 is the wired controller, below it is the dongle."""
    if prof is profiles.G7_PRO:
        return g7pro.connection_kind(pid)
    if prof is not None and prof.wired_products:
        return pid in prof.wired_products
    if prof is profiles.CYCLONE and bcd:
        return bcd >= 0x0200
    return None


def maintenance_loop(alive):
    """Sustained heartbeat (keeps Xbox-mode enhanced reports + command channel
    alive) plus periodic queries so the displayed gamepad profile AND lighting
    slot track reality, including changes made via the M + right-stick gesture.

    The two queries are ALTERNATED, never sent back-to-back: the controller
    drops the second command when they arrive too close together, which silently
    starves whichever query is sent second."""
    last_query = 0.0
    toggle = 0
    # These are session-maintenance probes (heartbeat + state queries), not app
    # writes, so they pass probe=True to bypass the recognized-model guard in
    # send_cmd -- they keep the stream alive and read state without changing it.
    while alive[0]:
        control.send_cmd(0x0F, 0xF2, probe=True)
        now = time.time()
        if now - last_query > 0.45:
            if toggle == 0:
                control.send_cmd(0x0F, 0x0B, probe=True)                          # profile -> 0x10 0x0C
            else:
                control.send_cmd(0x0F, 0x04, 0x20, 0x00, 0x00, 0x01, probe=True)  # lighting slot -> 0x10 0x05
            toggle ^= 1
            last_query = now
        time.sleep(0.5)


_live_cache = {}       # device identity -> bool (see _probe_live)


def _live_key(ctrl):
    return (ctrl['port'], ctrl['pid'], ctrl.get('product') or '')


def _probe_live(ctrl, prof=None):
    """Is a controller actually behind this device (vs an empty dongle)?

    Probing opens the node for ~1s, so results are CACHED per device identity and
    only re-probed when that identity changes. That's enough, because a pad powering
    on/off re-enumerates its dongle (Cyclone 0x0575<->0x100b, 8K 0x0575<->0x10c8),
    which changes the key on exactly the transitions that matter."""
    if state.get('driving') == ctrl['id']:
        return True                       # we're streaming it right now
    if prof is None:
        prof = profiles.detect_one(ctrl['pid'], ctrl.get('product'))
    # The G7 family speaks GIP over evdev and NEVER emits the 0x12 vendor stream,
    # so the probe can't see it and would brand a perfectly live pad an empty
    # dongle. We have no empty-vs-live signal for those — assume live.
    if prof is not None and prof.input_style in ('evdev', 'g7_usb', 'gip_usb'):
        return True
    if prof is profiles.NOVA_2_LITE and ctrl['pid'] in nova2lite.WIRED_PIDS:
        return True
    key = _live_key(ctrl)
    if key not in _live_cache:
        if prof is profiles.NOVA_2_LITE:
            _live_cache[key] = any(nova2lite.streams_live_data(n)
                                   for n in (ctrl['nodes'] or []))
        else:
            _live_cache[key] = has_live_pad(ctrl['nodes'])
    return _live_cache[key]


def _label(ctrl):
    """Public shape of a controller for the UI picker. Uses the product-aware
    detect_one (not PID-only) so the 8K's wireless dongle — which shares the
    Cyclone's 0x0575 PID but reports product 'Gamepad' — is labelled 'G7 Pro 8K PC',
    not a third 'Cyclone 2'.

    `live` distinguishes a real controller from a plugged-in but EMPTY dongle (which
    otherwise shows as a phantom controller); `wired` drives the connection icon."""
    prof = profiles.detect_one(ctrl['pid'], ctrl.get('product'))
    bcd = ctrl.get('bcd') or (device_bcd(ctrl['nodes'][0]) if ctrl['nodes'] else None)
    # A model we can name but not configure (known_ids) is listed by name and
    # flagged, and never probed: it doesn't speak the protocols the probe uses.
    known = None if prof else known_ids.model(ctrl['pid'])
    name = prof.short if prof else (known or 'Unknown')
    if prof is profiles.G7_PRO and g7pro.is_candidate(ctrl['pid'], ctrl.get('product')):
        name += ' (untested edition)'
    return {'id': ctrl['id'], 'name': name,
            'port': ctrl['port'], 'pid': ctrl['pid'],
            'live': True if known else _probe_live(ctrl, prof),
            'supported': not known,
            'wired': _is_wired(prof, ctrl['pid'], bcd)}


def _publish_controllers(controllers):
    if state.get('demo'):
        return                       # demo mode owns the (synthetic) controller list
    state['controllers'] = [_label(c) for c in controllers]


def _pick_selected(controllers):
    """Drive the user's selected controller if it's still connected, otherwise
    default to the first one with a real controller behind it.

    An empty dongle is still driveable on purpose: `live` is False both for a dongle
    with nothing paired AND for a pad in a non-Xbox mode (the vendor channel is
    Xbox-only), so refusing to drive it would silence the "switch to Xbox mode"
    warning. Preferring a live unit just means an idle dongle never steals focus
    from a working controller."""
    sel = state.get('selected')
    for c in controllers:
        if c['id'] == sel:
            return c
    live = [c for c in controllers if _probe_live(c)]
    # An input-only identity (including an idle receiver) must not take the
    # initial selection away from a controller this app can configure.
    return next((c for c in live
                 if profiles.detect_one(c['pid'], c.get('product'))
                 not in (None, profiles.G7_NATIVE, profiles.G7_PRO_OTHER,
                         profiles.G7_PRO_LOCKED, profiles.G7_SE,
                         profiles.G7_SE_OTHER, profiles.G7_8K_HID,
                         profiles.SUPER_NOVA_OTHER)),
                (live or controllers)[0])


def read_session_t4n2(device, driving_id):
    """Read one Nova 2 Lite (T4N2) over its 0xFF7A vendor hidraw interface."""
    control.set_device(device)
    state['driving'] = driving_id
    state['mode_ok'] = True
    state['profile'] = 1
    state['profile_seq'] = state.get('profile_seq', 0) + 1
    state['edit_profile'] = 1
    control.send_cmd(*nova2lite.device_info_packet(), probe=True, padded=False)
    time.sleep(0.02)
    control.send_cmd(*nova2lite.enable_stream_packet(), probe=True, padded=False)
    last_scan = time.time()
    last_info = time.time()
    try:
        while not sys.is_finalizing():
            if state.get('demo'):
                break
            control.pump_reads()
            now = time.time()
            if now - last_scan > 1.0:
                last_scan = now
                ids = [c['id'] for c in _rescan()]
                if driving_id not in ids:
                    break
                sel = state.get('selected')
                if sel in ids and sel != driving_id:
                    break
            info_interval = 5.0 if nova2lite.device_info_verified() else 0.5
            if now - last_info > info_interval and (not nova2lite.device_info_verified() or control.reads_idle()):
                last_info = now
                control.send_cmd(*nova2lite.device_info_packet(), probe=True, padded=False)
            data = device.read(64, timeout_ms=100)
            if state.get('demo') or sys.is_finalizing():
                break
            if not data:
                continue
            if data[0] == 0x01:
                info = nova2lite.parse_device_info(data)
                if info:
                    state.update(info)
                continue
            if data[0] == 0xF4:
                parsed = nova2lite.parse_input(data)
                if parsed:
                    state['mode_ok'] = True
                    state.update(parsed)
                    button_capture.record(driving_id)
                continue
            control.store_t4n2_reply(data)
    except Exception as exc:
        if not sys.is_finalizing():
            print(f'[reader] T4N2 vendor session for {driving_id} ended: {exc!r}', flush=True)
    finally:
        if not sys.is_finalizing():
            try:
                control.send_cmd(*nova2lite.disable_stream_packet(), probe=True, padded=False)
            except Exception:
                pass
            control.clear_device()
            if not state.get('demo'):
                state['driving'] = None


def read_session(device, driving_id):
    """Read one open controller until it errors, is unplugged, or the user
    selects a DIFFERENT controller. Returns so read_controller can reconnect.

    `driving_id` is the controller we opened; we rescan ~1 Hz to keep the picker
    list fresh and to notice an unplug / a selection change without blocking."""
    control.set_device(device)
    state['driving'] = driving_id      # this unit's vendor session is now open
    alive = [True]
    threading.Thread(target=maintenance_loop, args=(alive,), daemon=True).start()
    last_scan = 0.0
    try:
        while not sys.is_finalizing():
            if state.get('demo'):      # demo mode took over: release the live
                break                   # device so read_controller can idle it
            control.pump_reads()   # keep queued register reads moving
            now = time.time()
            if now - last_scan > 1.0:
                last_scan = now
                ids = [c['id'] for c in _rescan()]
                if driving_id not in ids:           # our controller unplugged
                    break
                sel = state.get('selected')
                if sel in ids and sel != driving_id:  # user switched controllers
                    break
            data = device.read(64, timeout_ms=200)
            if state.get('demo') or sys.is_finalizing():  # demo flipped on during the blocking
                break                       # read — bail before stamping any state
            if not data:
                continue
            if data[0] == 0x10 and data[1] == 0x0C:     # get-profile reply
                state['profile'] = data[2]
                state['profile_seq'] = state.get('profile_seq', 0) + 1   # see control.profile_confirmed
                state['edit_profile'] = data[2]
                continue
            if data[0] == 0x10 and data[1] == 0x05:     # read-register reply
                bank = data[2]
                addr = (data[3] << 8) | data[4]
                ln = data[5]
                control.store_reg_result(bank, addr, list(data[6:6 + ln]))
                if bank == 0x20 and addr == 0x0000:     # lighting selector
                    state['led_slot'] = data[6]
                continue
            if data[0] != 0x12:
                continue
            # Outside Xbox mode the 0x12 report streams all-zeros (sticks read 0,
            # not the 128 rest value). Treat that as "wrong mode".
            if data[1] == 0 and data[2] == 0 and data[3] == 0 and data[4] == 0:
                state['mode_ok'] = False
                continue
            state['mode_ok'] = True
            state.update(parse_enhanced(data))
            button_capture.record(driving_id)
    except Exception as exc:
        # The session ends either way (unplug, EIO, a short report); say why
        # instead of the pad just blinking out and back with nothing logged.
        if not sys.is_finalizing():
            print(f'[reader] vendor session for {driving_id} ended: {exc!r}', flush=True)
    finally:
        alive[0] = False
        if not sys.is_finalizing():
            control.clear_device()
            if not state.get('demo'):      # in demo the bridge owns driving
                state['driving'] = None    # vendor session closed


def _rescan():
    """Re-enumerate controllers and publish the list; returns the controllers.

    Empty dongles are listed (flagged `live: False`) rather than hidden, so a
    plugged-in adapter with nothing paired to it is visible AS an idle dongle
    instead of masquerading as a controller."""
    controllers = find_controllers()
    _prune_live_cache(controllers)
    _publish_controllers(controllers)
    return controllers


def _prune_live_cache(controllers):
    """Forget probe results for devices that are gone, so the cache can't grow
    without bound across replugs."""
    keys = {_live_key(c) for c in controllers}
    for k in [k for k in _live_cache if k not in keys]:
        _live_cache.pop(k, None)


def read_controller():
    """Continuously enumerate controllers, open the SELECTED one, and read it;
    reconnect on drop or when the user picks a different controller."""
    last_id = None      # id of the unit we last drove; used to blank the profile
                        # only when the driven UNIT changes (not on every reconnect)
    while True:
        # the opt-in G7 xpad hand-off's helper leaves the pad alone while this
        # says Deadband wants to configure it (#88); a no-op unless installed
        g7handoff.sync_lock(bool(state.get('config_wanted', True)) and not state.get('demo'))
        # Demo mode: the bridge owns `state` (a synthetic controller) and there's
        # no hardware to read, so idle here instead of scanning/blanking it, and
        # answer the bridge's queued register reads with defaults.
        if state.get('demo'):
            control.pump_demo_reads()
            time.sleep(0.05)
            continue
        # Every pass starts with no battery reading (None = unknown, hidden): a
        # session fills it in from its own source, and a model without one
        # (Kaleid, a Super Nova that hasn't answered yet) never shows a stale or
        # made-up 0 %.
        state['battery'] = None
        state['charging'] = False
        controllers = _rescan()
        if not controllers:
            if state.get('demo'):       # demo flipped on during the scan: the
                time.sleep(0.3)         # bridge owns state now — don't blank it
                continue
            state['connected'] = False
            state['mode_ok'] = False
            state['controller'] = None
            state['wired'] = None
            state['selected'] = None
            state['driving'] = None
            state['access'] = None      # nothing found ≠ found-but-blocked
            state['edit_profile'] = None
            state['config_claimed'] = False
            state['config_status'] = ''
            state['config_phase'] = ''
            state['usb_bcd'] = None
            profiles.set_active(None)   # nothing connected: mark unrecognised
            time.sleep(1.0)
            continue

        sel = _pick_selected(controllers)
        state['selected'] = sel['id']
        if sel['id'] != last_id:
            state['profile'] = None    # different unit: don't carry the old one's
            state['edit_profile'] = None
            state['config_status'] = ''
            state['config_phase'] = ''
            last_id = sel['id']        # profile number onto it (drives bank select)
        prof = profiles.detect_one(sel['pid'], sel.get('product'))
        # Pin the version to THIS physical unit (bcdDevice on one of its nodes),
        # not the first device with this pid — matters with two identical units.
        _bcd = sel.get('bcd') or (device_bcd(sel['nodes'][0]) if sel['nodes'] else None)
        if prof is profiles.G7_SE and g7se.select(_bcd):
            profiles.apply_g7se_layout()               # before the bridge sees it
        elif prof is profiles.G7_HE and g7se.select_he(_bcd):
            profiles.apply_g7he_layout()               # same SE-family channel
        profiles.set_active(prof)                      # rest of app follows this
        state['controller'] = prof.short if prof else None
        state['usb_bcd'] = _bcd
        state['firmware'] = (firmware_version(sel['nodes'][0]) if sel['nodes'] else None) or (
            f'{_bcd >> 8:x}.{_bcd & 0xff:02x}' if _bcd else None)   # no sysfs (macOS)
        state['wired'] = _is_wired(prof, sel['pid'], _bcd)   # wired / dongle hint

        # These configure over raw USB located through sysfs (usb_transport),
        # which macOS doesn't have, so they can't be opened that way there yet.
        if (prof in (profiles.G7_PRO, profiles.KALEID, profiles.G7_SE, profiles.G7_HE)
                and not sys.platform.startswith('linux')):
            state['connected'] = True
            state['mode_ok'] = False
            state['config_status'] = (f'Configuring the {prof.short} is Linux-only for now '
                                      '(its settings channel is reached a different way)')
            state['config_phase'] = 'failed'
            time.sleep(1.0)
            continue

        if prof is profiles.G7_PRO:
            state['connected'] = True
            if state.get('config_wanted', True):
                if sel['pid'] in g7pro.TRANSITION_PIDS:
                    transition_g7_identity(sel)
                else:
                    read_session_g7usb(sel)
            else:
                state['config_status'] = 'Released to games'
                state['config_phase'] = 'released'
                read_session_evdev(sel['id'])
            if state.get('demo'):
                continue
            state['connected'] = False
            state['mode_ok'] = False
            time.sleep(0.3)
            continue

        if prof is profiles.KALEID:
            state['connected'] = True
            if state.get('config_wanted', True):
                read_session_kaleid(sel)
            else:
                state['config_status'] = 'Released to games'
                state['config_phase'] = 'released'
                read_session_evdev(sel['id'])
            if state.get('demo'):
                continue
            state['connected'] = False
            state['mode_ok'] = False
            time.sleep(0.3)
            continue

        # A Super Nova behind its dongle. Configuring never takes it from games
        # (hidraw on interface 1 leaves xpad on interface 0 bound), so there is
        # no claim/release: the session runs whenever the pad is selected.
        if prof is profiles.SUPER_NOVA:
            state['connected'] = True
            read_session_supernova(sel)
            if state.get('demo'):
                continue
            state['connected'] = False
            state['mode_ok'] = False
            time.sleep(0.3)
            continue

        # A Kaleid in one of its two non-GIP modes. Input works (xpad or usbhid
        # binds it); only configuration needs the other identity, and the chord is
        # the only way to get there.
        if prof is profiles.KALEID_OTHER:
            state['connected'] = True
            state['mode_ok'] = False
            state['config_status'] = ('Press M + Xbox to cycle the controller to '
                                      'Xbox mode, where its lighting is editable')
            state['config_phase'] = 'failed'
            read_session_evdev(sel['id'], force_wrong_mode=True)
            state['connected'] = False
            time.sleep(0.3)
            continue

        if prof is profiles.G7_NATIVE:
            state['connected'] = True
            state['mode_ok'] = False
            state['config_status'] = ('Hold SHARE + MENU (☰) for XInput mode '
                                      '(resets the active profile\'s remaps)')
            state['config_phase'] = 'failed'
            read_session_evdev(sel['id'], force_wrong_mode=True)
            state['connected'] = False
            time.sleep(0.3)
            continue

        # G7 SE / G7 HE: verified rear-button remapping and report-rate
        # configuration over the shared SE-family channel. The HE's tested list
        # is just 6.64 -- SUPPORTED_DESCRIPTORS would advertise the SE's 6.30
        # too, which has never been probed on an HE.
        if profiles.is_se_family(prof):
            state['connected'] = True
            if (g7se.CONFIGURATION_VERIFIED and state.get('config_wanted', True)
                    and _bcd == g7se.TESTED_DESCRIPTOR):
                read_session_seusb(sel)
            else:
                state['config_wanted'] = False
                descriptors = ((g7se.HE_DESCRIPTOR,) if prof is profiles.G7_HE
                               else g7se.SUPPORTED_DESCRIPTORS)
                if not g7se.CONFIGURATION_VERIFIED:
                    state['config_status'] = (f'{prof.short} configuration disabled: '
                                              'cold-start replies unverified')
                    state['config_phase'] = 'failed'
                elif _bcd != g7se.TESTED_DESCRIPTOR:
                    state['config_status'] = (f'{prof.short} remapping is tested only on firmware '
                                              + ' and '.join(map(g7se.descriptor_name, descriptors)))
                    state['config_phase'] = 'failed'
                elif not state.get('config_status', '').startswith(
                        (f'{prof.short} configuration ended',
                         f'{prof.short} input restoration failed')):
                    state['config_status'] = 'Released to games'
                    state['config_phase'] = 'released'
                read_session_evdev(sel['id'], force_wrong_mode=True)
            state['connected'] = False
            time.sleep(0.3)
            continue

        # G7 Pro 8K (1034/1035 units) in plain-HID mode: its XInput identity
        # failed Linux's first setup request; a kernel setting keeps it there.
        if prof is profiles.G7_8K_HID:
            state['connected'] = True
            state['mode_ok'] = False
            state['config_status'] = ('G7 Pro 8K in plain-HID mode: hold View + Menu to switch to '
                                      'XInput (needs a kernel setting; Manual → Troubleshooting)')
            state['config_phase'] = 'failed'
            read_session_evdev(sel['id'], force_wrong_mode=True)
            state['connected'] = False
            time.sleep(0.3)
            continue

        # G7 SE firmware 6.64 hot-plugged on Linux: its host auto-detect falls
        # back from 10a0 to DirectInput 1082. Only 1069 (Xbox GIP) configures.
        if prof is profiles.G7_SE_OTHER:
            state['connected'] = True
            state['mode_ok'] = False
            # 1082 (DirectInput) usually, or 10a0 (XInput) with a usbcore quirk
            # (#41) -- both input-only, so don't name one of them
            state['config_status'] = ('G7 SE in an input-only mode: plug it in before '
                                      'booting to get its configurable Xbox mode')
            state['config_phase'] = 'failed'
            read_session_evdev(sel['id'], force_wrong_mode=True)
            state['connected'] = False
            time.sleep(0.3)
            continue

        # A G7 Pro edition we can name but have never driven. Input still works;
        # only configuration is off the table.
        if prof is profiles.G7_PRO_OTHER:
            edition = g7pro.edition_name(sel['pid']) or 'unrecognised edition'
            state['connected'] = True
            state['mode_ok'] = False
            state['config_status'] = (
                f'G7 Pro ({edition}) — config isn\'t supported for this edition '
                f'yet; input works. An issue naming {g7pro.VID:04x}:'
                f'{sel["pid"]:04x} would help get it added.')
            state['config_phase'] = 'failed'
            read_session_evdev(sel['id'], force_wrong_mode=True)
            state['connected'] = False
            time.sleep(0.3)
            continue

        # A configurable G7 Pro in a mode that won't answer: say how to leave it.
        if prof is profiles.G7_PRO_LOCKED:
            mode, combo = g7pro.LOCKED_MODES[sel['pid']]
            state['connected'] = True
            state['mode_ok'] = False
            state['config_status'] = (f'G7 Pro {mode} can\'t be configured: hold {combo} '
                                      'on the controller to switch back (#17)')
            state['config_phase'] = 'failed'
            read_session_evdev(sel['id'], force_wrong_mode=True)
            state['connected'] = False
            time.sleep(0.3)
            continue

        # A Super Nova identity with no verified write path (the wired 100e):
        # named, input-only, nothing opened for configuration.
        if prof is profiles.SUPER_NOVA_OTHER:
            kind = supernova.identity_name(sel['pid']) or 'unrecognised identity'
            state['connected'] = True
            state['mode_ok'] = False
            state['config_status'] = (
                f'Super Nova ({kind}) — config isn\'t supported yet; input works. '
                f'An issue with `lsusb -v -d {supernova.VID:04x}:{sel["pid"]:04x}` '
                'output would help get it added.')
            state['config_phase'] = ''           # no claim session on this pad
            read_session_evdev(sel['id'], force_wrong_mode=True)
            state['connected'] = False
            time.sleep(0.3)
            continue

        # A model Deadband can name but not configure (known_ids): input only.
        # Nothing is opened for configuration and no command is sent, because
        # its protocol and layout haven't been confirmed by an owner.
        if prof is None and known_ids.model(sel['pid']):
            state['connected'] = True
            state['mode_ok'] = False
            state['config_status'] = (
                f'{known_ids.model(sel["pid"])} — Deadband can\'t configure this model '
                'yet; input works. An issue with the output of `deadband --doctor` '
                'would help get it added.')
            state['config_phase'] = ''           # no claim session on this pad
            read_session_evdev(sel['id'], force_wrong_mode=True)
            state['connected'] = False
            time.sleep(0.3)
            continue

        # G7-family: input arrives over evdev (standard gamepad), not a vendor
        # hidraw stream, so read that instead of the Cyclone 0x12 path.
        if prof is not None and prof.input_style == 'evdev':
            state['connected'] = True
            read_session_evdev(sel['id'])   # blocks until drop / switch
            if state.get('demo'):           # demo took over: leave its state alone
                continue
            state['connected'] = False
            state['mode_ok'] = False
            time.sleep(0.3)
            continue

        # Nova 2 Lite (T4N2) or Cyclone family: vendor hidraw stream.
        if prof is profiles.NOVA_2_LITE:
            devnode = nova2lite.pick_vendor_node(sel['nodes'])
        else:
            devnode = pick_live_node(sel['nodes'])
        if not devnode:
            state['connected'] = False
            time.sleep(1.0)
            continue
        try:
            device = hid.device()
            device.open_path(devnode.encode())
            device.set_nonblocking(True)
        except Exception:
            state['connected'] = False
            # Say WHY it failed: a found-but-unopenable controller looked like
            # an eternal "Searching…" (issue #1) when it was really a udev-
            # permission (or hidapi-backend) problem. The bridge shows a banner
            # with the one-time fix.
            try:
                from doctor import classify_open_failure
                state['access'] = classify_open_failure(devnode)
            except Exception:
                state['access'] = None
            time.sleep(1.0)
            continue

        state['access'] = 'ok'
        state['connected'] = True
        if prof is profiles.NOVA_2_LITE:
            read_session_t4n2(device, sel['id'])
        else:
            read_session(device, sel['id'])   # blocks until drop / switch
        try:
            device.close()
        except Exception:
            pass
        if state.get('demo'):             # demo took over mid-session: don't blank
            continue                       # the bridge-owned state on the way out
        state['connected'] = False
        state['mode_ok'] = False
        time.sleep(0.3)   # brief pause before reconnecting


# --- evdev input path (G7 family) -------------------------------------------
# struct input_event { struct timeval time; __u16 type, code; __s32 value; }
# 64-bit timeval = 2*long -> 24 bytes total. (Shared with press_select_loop.)
_EV_FMT = 'llHHi'
_EV_SIZE = struct.calcsize(_EV_FMT)
_EV_KEY, _EV_ABS = 1, 3


# EVIOCGABS(code) = _IOR('E', 0x40+code, struct input_absinfo) — read an axis's
# min/max so we can normalise it to the app's 0..255 (sticks) / 0..255 (triggers).
def _eviocgabs(code):
    return (2 << 30) | (24 << 16) | (ord('E') << 8) | (0x40 + code)


# 0x133/0x134 are the well-known Linux gamepad trap, and this table had them
# backwards. The kernel header defines BTN_X = BTN_NORTH = 0x133 and
# BTN_Y = BTN_WEST = 0x134. Those *names* are wrong for an Xbox face layout,
# where X is the west button and Y is the north one -- which is why a positional
# reading (north = Y) looks correct and is not. What decides it is what the
# driver EMITS, and xpad emits the literal aliases:
#
#     input_report_key(dev, BTN_X, data[3] & 0x40);   /* XInput X = 0x4000 */
#     input_report_key(dev, BTN_Y, data[3] & 0x80);   /* XInput Y = 0x8000 */
#
# so 0x133 is the physical X button. Reported swapped on issues #10 and #17;
# fixed here to match xpad.
#
# WHICH LAYOUT a node uses is not assumed -- _key_map() probes for it, the same
# way _axis_map() probes axes. Two conventions exist:
#
#   STANDARD    0x132 (BTN_C) ABSENT. The canonical gamepad set, what xpad and
#               a well-formed HID gamepad descriptor produce. The table below.
#   SEQUENTIAL  0x132 PRESENT. hid-input.c maps HID button n to BTN_SOUTH + n
#               for a bare gamepad collection, so all 15 codes come up
#               contiguously and every name shifts. Our own Tarantula 8K does
#               this (verified from its capabilities/key bitmap).
#
# Exception: the G7 Pro native 1022 advertises BTN_C too, but physical
# A/B/X/Y, LB/RB, View/Menu and stick clicks emit the STANDARD codes below
# (Wuchang owner-guided capture, 2026-10-29). Advertising unused codes does
# not prove a shifted physical layout; diagnostics account for this PID.
#
# So SEQUENTIAL is deliberately NOT given a mapping here. Guessing one means
# guessing the descriptor's button ORDER too, which varies by pad, and a wrong
# guess is indistinguishable from a working one until someone presses a button.
# It is detected and surfaced in the diagnostics instead.
_KEY_TO_STATE = {           # Linux gamepad button codes -> state keys
    0x130: 'a', 0x131: 'b', 0x133: 'x', 0x134: 'y',
    0x136: 'lb', 0x137: 'rb', 0x13a: 'view', 0x13b: 'menu',
    0x13c: 'home', 0x13d: 'ls', 0x13e: 'rs',
    0x138: 'lt_d', 0x139: 'rt_d',
}
BTN_C = 0x132               # the discriminator; see above


# EVIOCGBIT(EV_KEY, len) = _IOR('E', 0x20 + EV_KEY, len)
def _eviocgbit_key(length):
    return (2 << 30) | (length << 16) | (ord('E') << 8) | (0x20 + _EV_KEY)


def keybits(fd):
    """The set of EV_KEY codes this node advertises, or an empty set if the
    ioctl fails. Read passively -- no button has to be pressed."""
    nbytes = (0x2ff // 8) + 1
    buf = bytearray(nbytes)
    try:
        fcntl.ioctl(fd, _eviocgbit_key(nbytes), buf, True)
    except OSError:
        return set()
    return {i for i in range(nbytes * 8) if buf[i // 8] >> (i % 8) & 1}


def _key_map(present, pid=None):
    """Diagnostic layout, accounting for verified physical-code exceptions."""
    if BTN_C in present and pid != g7pro.PID_NATIVE:
        return _KEY_TO_STATE, 'sequential'
    return _KEY_TO_STATE, 'standard'


# ABS axis codes we care about (ignoring the HAT dpad, handled separately).
_ABS_CANDIDATES = (0, 1, 2, 3, 4, 5, 9, 10)
_HAT = {(0, 0): 'neutral', (0, -1): 'up', (1, -1): 'up-right', (1, 0): 'right',
        (1, 1): 'down-right', (0, 1): 'down', (-1, 1): 'down-left',
        (-1, 0): 'left', (-1, -1): 'up-left'}


def _axis_map(present):
    """Map a device's PRESENT ABS codes to state keys, handling both gamepad
    conventions: classic (right stick = RX/RY 3/4, triggers = Z/RZ 2/5) and
    modern (right stick = Z/RZ 2/5, triggers = GAS/BRAKE 9/10, as on the G7 Pro).
    Left stick is always X/Y."""
    m = {}
    if 0 in present:
        m[0] = 'lx'
    if 1 in present:
        m[1] = 'ly'
    if 3 in present and 4 in present:       # classic: RS on RX/RY
        m[3] = 'rx'; m[4] = 'ry'
        if 2 in present:
            m[2] = 'lt'
        if 5 in present:
            m[5] = 'rt'
    else:                                   # modern: RS on Z/RZ
        if 2 in present:
            m[2] = 'rx'
        if 5 in present:
            m[5] = 'ry'
    if 9 in present:                        # ABS_GAS = RT
        m[9] = 'rt'
    if 10 in present:                       # ABS_BRAKE = LT
        m[10] = 'lt'
    return m


def _scale(value, lo, hi):
    """Normalise an evdev axis value in [lo,hi] to 0..255."""
    if hi <= lo:
        return 128
    return max(0, min(255, round((value - lo) * 255 / (hi - lo))))


def _absinfo(fd, code):
    """(min, max) for an axis on this fd, or None if it lacks the axis."""
    buf = bytearray(24)
    try:
        fcntl.ioctl(fd, _eviocgabs(code), buf, True)
    except OSError:
        return None
    _v, mn, mx, _f, _fl, _r = struct.unpack('6i', bytes(buf))
    return (mn, mx) if mx > mn else None


def read_session_evdev(driving_id, force_wrong_mode=False):
    """Read one G7-family controller's live input over evdev until it errors, is
    unplugged, or the user selects another controller. Maps standard gamepad
    events into the shared `state` (sticks/triggers normalised to 0..255)."""
    from gs_common import parse_devices, VENDOR_VID
    fds = {}                # fd -> path
    axmap = {}              # fd -> {abs_code: state_key} for this device
    ranges = {}             # (fd, code) -> (min, max)
    for d in parse_devices():
        if d['vendor'] != VENDOR_VID:
            continue
        for ev in d['events']:
            if evdev_port(ev) != driving_id:
                continue
            try:
                fd = os.open(ev, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                continue
            fds[fd] = ev
            present = {}     # code -> (min, max) for axes this node actually has
            for code in _ABS_CANDIDATES:
                r = _absinfo(fd, code)
                if r:
                    present[code] = r
            axmap[fd] = _axis_map(set(present))
            for code, rng in present.items():
                ranges[(fd, code)] = rng
    if not fds:
        state['mode_ok'] = False    # no live evdev node: don't leave a stale True
        time.sleep(1.0)
        return

    state['mode_ok'] = not force_wrong_mode
    hat = {'x': 0, 'y': 0}
    last_scan = time.time()
    try:
        while True:
            if state.get('demo'):                       # demo mode took over
                break
            if profiles.active().transport == 'usb_vendor' and state.get('config_wanted'):
                break
            now = time.time()
            if now - last_scan > 1.0:
                last_scan = now
                ids = [c['id'] for c in _rescan()]
                if driving_id not in ids:               # unplugged
                    break
                sel = state.get('selected')
                if sel in ids and sel != driving_id:    # user switched
                    break
            r, _, _ = select.select(list(fds), [], [], 0.2)
            for fd in r:
                try:
                    data = os.read(fd, _EV_SIZE * 64)
                except BlockingIOError:
                    continue
                except OSError:
                    return                               # node vanished
                for i in range(0, len(data) - _EV_SIZE + 1, _EV_SIZE):
                    sec, usec, etype, code, value = struct.unpack(_EV_FMT, data[i:i + _EV_SIZE])
                    if etype == _EV_KEY:
                        k = _KEY_TO_STATE.get(code)
                        if k:
                            state[k] = bool(value)
                    elif etype == _EV_ABS:
                        key = axmap[fd].get(code)
                        if key:
                            rng = ranges.get((fd, code))
                            if rng:
                                state[key] = _scale(value, *rng)
                        elif code == 16:                 # ABS_HAT0X
                            hat['x'] = (value > 0) - (value < 0)
                            state['dpad'] = _HAT.get((hat['x'], hat['y']), 'neutral')
                        elif code == 17:                 # ABS_HAT0Y
                            hat['y'] = (value > 0) - (value < 0)
                            state['dpad'] = _HAT.get((hat['x'], hat['y']), 'neutral')
                    if etype in (_EV_KEY, _EV_ABS):
                        button_capture.record(driving_id, sec * 1000 + usec / 1000)
    except Exception:
        pass
    finally:
        for fd in list(fds):
            try:
                os.close(fd)
            except OSError:
                pass
        state['mode_ok'] = False


def _connected_age(sysfs):
    """Seconds since this USB identity enumerated, or None if unavailable."""
    try:
        with open(os.path.join(sysfs, 'power', 'connected_duration')) as stream:
            return int(stream.read().strip()) / 1000.0
    except (OSError, ValueError):
        try:
            return max(0.0, time.time() - os.stat(sysfs).st_ctime)
        except OSError:
            return None


def transition_g7_identity(ctrl):
    """Move the G7's 100a HID identity to wired 109b or dongle 109c."""
    global _active_usb_handle
    usbmeta = ctrl.get('usb') or {}
    now = time.monotonic()
    age = _connected_age(usbmeta.get('sysfs', ''))
    wait = max(0.0, _g7_transition_last.get(ctrl['id'], 0.0)
               + _G7_TRANSITION_INTERVAL - now)
    if age is not None:
        wait = max(wait, _G7_TRANSITION_INTERVAL - age)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if not state.get('config_wanted', True) or state.get('demo'):
            return False
        remaining = deadline - time.monotonic()
        state['config_status'] = (
            f'Preparing configuration transition… {math.ceil(remaining)}s')
        state['config_phase'] = 'claiming'
        time.sleep(min(0.1, max(0.0, remaining)))

    handle = None
    state['config_status'] = 'Switching controller to configuration identity…'
    state['config_phase'] = 'claiming'
    _g7_transition_last[ctrl['id']] = time.monotonic()
    try:
        handle = g7pro.open_transition_device(
            usbmeta['bus'], usbmeta['address'], usbmeta['sysfs'])
        _active_usb_handle = handle
        state['config_claimed'] = True
        state['access'] = 'ok'
        g7pro.send_handshake(handle)
    except Exception as exc:
        state['config_status'] = 'Configuration transition failed: ' + str(exc)
        state['config_phase'] = 'failed'
        state['access'] = ('no-access' if getattr(exc, 'errno', None)
                           in (errno.EACCES, errno.EPERM) else None)
        state['config_wanted'] = False
        return False
    finally:
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass
        if _active_usb_handle is handle:
            _active_usb_handle = None
        state['config_claimed'] = False

    state['config_status'] = 'Waiting for controller to re-enumerate…'
    state['config_phase'] = 'claiming'
    deadline = time.monotonic() + _G7_TRANSITION_TIMEOUT
    while time.monotonic() < deadline:
        if not state.get('config_wanted', True) or state.get('demo'):
            return False
        devices = _rescan()
        current = next((item for item in devices if item['id'] == ctrl['id']), None)
        if current is not None:
            if (current['pid'] in g7pro.CONFIG_PIDS
                    or g7pro.is_candidate(current['pid'], current.get('product'))):
                state['config_status'] = 'Connecting configuration…'
                state['config_phase'] = 'claiming'
                return True
            if current['pid'] == g7pro.PID_NATIVE:
                state['config_status'] = (
                    'Hold SHARE + MENU (☰) for XInput mode (resets remaps)')
                state['config_phase'] = 'failed'
                state['config_wanted'] = False
                return False
            if current['pid'] not in g7pro.TRANSITION_PIDS:
                state['config_status'] = (
                    f'Controller reappeared with unsupported USB ID '
                    f'{g7pro.VID:04x}:{current["pid"]:04x}')
                state['config_phase'] = 'failed'
                state['config_wanted'] = False
                return False
        time.sleep(0.2)
    state['config_status'] = (
        'Timed out waiting for the controller\'s configuration identity')
    state['config_phase'] = 'failed'
    state['config_wanted'] = False
    return False


def read_session_seusb(ctrl):
    """Own an SE-family (G7 SE / G7 HE) configuration channel; release xpad on
    every exit path."""
    global _active_usb_handle
    handle = None
    startup = None
    short = profiles.active().short   # 'G7 SE' / 'G7 HE'; every message below
    try:
        meta = ctrl['usb']
        handle = g7se.open_device(meta['bus'], meta['address'], meta['sysfs'])
        _active_usb_handle = handle
        from vendors.gamesir.models.g7se.startup import Startup
        state.update(config_claimed=True, mode_ok=False,
                     config_status=f'Initializing {short} rear-button configuration…')
        startup = Startup(handle, meta['bus'], meta['address'], meta['sysfs'],
            active=lambda: state.get('config_wanted') and not state.get('demo')
                and state.get('selected') in (None, ctrl['id'])
                and profiles.is_se_family(profiles.active()))
        startup.run()
        state.update(driving=ctrl['id'], config_claimed=True, mode_ok=True, access='ok',
                     config_status='Configuring rear buttons · controller unavailable to games')
        state['profile'] = None
        state['edit_profile'] = None
        control.set_device(handle)
        gen = control.generation()
        last_heartbeat = last_query = last_scan = 0
        query_sequence = None
        while state.get('config_wanted') and not state.get('demo'):
            if state.get('selected') not in (None, ctrl['id']) or not profiles.is_se_family(profiles.active()):
                break
            startup.check_identity()
            now = time.monotonic()
            if now - last_heartbeat >= 0.25:
                if control.se_send(2, b'\xf2\x00', gen) is None:
                    raise OSError('SE heartbeat refused; device/session changed')
                last_heartbeat = now
            if now - last_query >= 2:
                query_sequence = control.se_send(1, b'\x0b', gen)
                last_query = now
            if now - last_scan >= 1:
                current = next((c for c in _rescan() if c['id'] == ctrl['id']), None)
                if current is None or current.get('usb') != meta:
                    break
                last_scan = now
            control.pump_reads()
            report = handle.read(64, timeout_ms=100)
            if len(report) >= 9 and report[:2] == b'\x10\x00' and report[3:5] == b'\x3c\x05':
                control.store_se_reply(report)
            elif (len(report) == 64 and report[:2] == b'\x10\x00'
                    and g7se.reply_sequence_ok(report, query_sequence)
                    and report[3:5] == b'\x3c\x0c'
                    and report[5] in g7se.PROFILE_BANKS):
                state['profile'] = report[5]
                state['profile_seq'] = state.get('profile_seq', 0) + 1
                if state.get('edit_profile') is None:
                    state['edit_profile'] = report[5]
            elif len(report) >= 18 and report[0] == 0x20:
                values = g7se_input.decode(report)
                if values is not None:
                    state.update(values)
                    button_capture.record(ctrl['id'])
    except Exception as exc:
        state['config_status'] = f'{short} configuration ended: ' + str(exc)
        state['config_phase'] = 'failed'
        state['access'] = 'no-access' if getattr(exc, 'errno', None) in (errno.EACCES, errno.EPERM) else None
        state['config_wanted'] = False
    finally:
        control.clear_device()
        if handle is not None:
            try:
                if startup is not None:
                    startup.restore_input()
            except Exception as exc:
                state['config_status'] = f'{short} input restoration failed: ' + str(exc)
                state['config_phase'] = 'failed'
            finally:
                handle.close()
        if _active_usb_handle is handle:
            _active_usb_handle = None
        state.update(driving=None, config_claimed=False, mode_ok=False)
        if not state.get('config_wanted') and not state.get('config_status', '').startswith((f'{short} configuration ended', f'{short} input restoration failed')):
            state['config_status'] = 'Released to games'
            state['config_phase'] = 'released'


_G7_CANDIDATE_TIMEOUT = 4.0     # s an untested edition gets to answer (#72)
# A paired pad streams ~62 telemetry frames a second even when idle (measured on
# an Amazon-edition dongle). Silence this long on a DONGLE means no pad behind
# it: some dongles stay on USB with their pad off (#56), and Save would only
# time out. Wired pads are the USB device themselves, so they aren't checked.
_G7_PAD_SILENCE = 2.0
G7_STATUS_CLAIMED = 'Configuring · controller unavailable to games'
G7_STATUS_NO_PAD = ("The dongle is connected, but the controller isn't answering. "
                    'Turn the controller on.')


G7_STATUS_REJECTING = ('The controller rejected a setting and stopped answering. '
                       'Unplug and replug it, then Save again.')


def _iface0_is_vendor(sysfs):
    """Is the USB device's interface 0 vendor class (0xff), as on every G7 Pro
    configuration identity? Unknown (no sysfs, e.g. macOS) counts as yes, so
    nothing changes where it can't be checked."""
    if not sysfs:
        return True
    real = os.path.realpath(sysfs)
    try:
        with open(os.path.join(real, f'{os.path.basename(real)}:1.0', 'bInterfaceClass'),
                  encoding='ascii') as stream:
            return int(stream.read().strip(), 16) == 0xFF
    except (OSError, ValueError):
        return True


def read_session_g7usb(ctrl):
    """Own a ready G7 vendor interface and multiplex config/live input."""
    global _active_usb_handle
    usbmeta = ctrl.get('usb') or {}
    candidate = (ctrl['pid'] if g7pro.is_candidate(ctrl['pid'], ctrl.get('product'))
                 else None)
    if candidate is not None and not _iface0_is_vendor(usbmeta.get('sysfs')):
        # A G7 Pro in a plain-HID game mode (#88: firmware 2.55's 6700/6701,
        # gamepad + keyboard + mouse) still names itself "GameSir-G7 Pro". Tried
        # as an untested edition it was claimed, stayed silent, was released
        # and retried every few seconds, which kept kicking the user out of the
        # editor. It has no settings channel, so leave it to games.
        state['config_claimed'] = False
        state['config_status'] = (f'This G7 Pro mode ({g7pro.VID:04x}:{ctrl["pid"]:04x}) '
                                  'has no settings channel, so Deadband leaves it to games.')
        state['config_phase'] = 'failed'
        state['mode_ok'] = False
        time.sleep(1.0)
        return
    try:
        handle = g7pro.open_device(usbmeta['bus'], usbmeta['address'],
                                   usbmeta['sysfs'], candidate=candidate)
    except Exception as exc:
        state['config_claimed'] = False
        state['config_status'] = str(exc)
        state['config_phase'] = 'failed'
        state['access'] = ('no-access' if getattr(exc, 'errno', None)
                           in (errno.EACCES, errno.EPERM) else None)
        state['mode_ok'] = False
        state['config_wanted'] = False
        return

    _active_usb_handle = handle
    control.set_device(handle)
    state.update(gyro=None, accel=None, imu_time=0.0)
    state['driving'] = ctrl['id']
    state['config_claimed'] = True
    state['config_status'] = ('Configuring an untested G7 Pro edition · controller '
                              'unavailable to games' if candidate is not None else
                              G7_STATUS_CLAIMED)
    state['config_phase'] = 'claimed'
    state['g7_pad_absent'] = False
    state['g7_rejecting'] = False
    on_dongle = g7pro.connection_kind(ctrl['pid']) is False
    handoff_on = getattr(handle, 'before_close', None) is not None
    state['access'] = 'ok'
    state['edit_profile'] = state.get('edit_profile') or state.get('profile') or 1
    gen = control.generation()
    last_heartbeat = last_info = last_scan = 0.0
    info_toggle = 0
    session_started = time.monotonic()
    saw_vendor = False
    standard_frames = 0
    telemetry_error = False
    session_error = False
    restart = False
    last_input = session_started
    try:
        for _ in range(3):
            control.g7_heartbeat(gen)
            time.sleep(0.05)
        while state.get('config_wanted', True):
            if state.get('demo'):
                break
            if state.pop('g7_restart', False):
                # Save asked for a new session: after a keyboard bind, firmware
                # 2.55 refuses everything until this one is closed and a new
                # one opened about 1.5 s later (#88).
                restart = True
                break
            now = time.time()
            control.pump_reads()
            if now - last_heartbeat >= 0.45:
                control.g7_heartbeat(gen)
                last_heartbeat = now
            if now - last_info >= 2.0:
                control.g7_query_info(0x0B if info_toggle == 0 else 0x09, gen)
                info_toggle ^= 1
                last_info = now
            if now - last_scan >= 1.0:
                last_scan = now
                g7handoff.sync_lock(bool(state.get('config_wanted', True)))
                ids = [c['id'] for c in _rescan()]
                if ctrl['id'] not in ids or state.get('selected') not in (None, ctrl['id']):
                    break
            if (candidate is not None and not saw_vendor
                    and time.monotonic() - session_started >= _G7_CANDIDATE_TIMEOUT):
                # an untested edition that never answers: hand it back to games
                telemetry_error = True
                state['config_wanted'] = False
                state['config_status'] = (f'G7 Pro {ctrl["pid"]:04x} isn\'t answering '
                                          'configuration; it may be in another mode')
                state['config_phase'] = 'failed'
                break
            if (on_dongle and not state.get('g7_pad_absent')
                    and time.monotonic() - last_input >= _G7_PAD_SILENCE):
                state['g7_pad_absent'] = True
                state['config_status'] = G7_STATUS_NO_PAD
                state['config_phase'] = 'claimed'    # still claimed: no overlay
            report = handle.read(64, timeout_ms=120)
            if not report:
                continue
            if g7pro.is_standard_input(report):
                standard_frames += 1
                if (not saw_vendor and standard_frames >= 3
                        and time.monotonic() - session_started >= 1.5):
                    telemetry_error = True
                    state['config_wanted'] = False
                    state['config_status'] = (
                        f'G7 Pro {ctrl["pid"]:04x} isn\'t answering configuration; it '
                        'may be in another mode' if candidate is not None else
                        f'USB identity {ctrl["pid"]:04x} returned standard XInput '
                        'reports instead of configuration telemetry')
                    state['config_phase'] = 'failed'
                    break
                continue
            if len(report) >= 5 and report[0] == 0x10 \
                    and report[3] == g7pro.RESPONSE_MARKER:
                saw_vendor = True
            if g7pro.parse_input(report, state):
                last_input = time.monotonic()
                if state.get('g7_pad_absent'):
                    state['g7_pad_absent'] = False
                    state['config_status'] = G7_STATUS_CLAIMED
                    state['config_phase'] = 'claimed'
                button_capture.record(ctrl['id'])
                continue
            if len(report) >= 9 and report[0] == 0x10 and report[3] == 0x3C:
                if report[4] == 0x05:
                    bank = report[5]
                    addr = (report[6] << 8) | report[7]
                    ln = report[8]
                    control.store_reg_result(bank, addr, list(report[9:9 + ln]))
                elif report[4] == 0x0C and len(report) > 5:
                    active = report[5]
                    if 1 <= active <= 4:
                        state['profile'] = active
                        state['profile_seq'] = state.get('profile_seq', 0) + 1
                        if state.get('edit_profile') is None:
                            state['edit_profile'] = active
                elif report[4] == 0x0A:
                    fw = g7pro.firmware_from_payload(report[5:])
                    if fw:
                        state['firmware'] = fw
                elif report[4] == 0x06 and report[5] != 0:
                    # `3c 06 <nonzero>` is the pad refusing a request (#88). On
                    # firmware 2.55, after one refused write it answers EVERY
                    # request this way until it is replugged, and the read pump
                    # used to resend the same reads forever (4/s). Drop the
                    # queue once and say how to recover.
                    # (expected right after a keyboard bind on firmware 2.55,
                    # while Save reopens the session: not an error then)
                    if not state.get('g7_rejecting') and not state.get('g7_kb_writing'):
                        state['g7_rejecting'] = True
                        control.drop_pending_reads()
                        state['config_status'] = G7_STATUS_REJECTING
                        state['config_phase'] = 'claimed'    # still claimed
                elif report[4] == 0x06 and state.get('g7_rejecting'):
                    # an accepted request (`3c 06 00`): it is answering again
                    state['g7_rejecting'] = False
                    state['config_status'] = G7_STATUS_CLAIMED
                    state['config_phase'] = 'claimed'
    except Exception as exc:
        session_error = True
        if not (handoff_on and getattr(exc, 'errno', None) == errno.ENODEV):
            state['config_wanted'] = False
        # With the xpad hand-off, ENODEV is the pad re-enumerating (turned off
        # and on, unplugged): keep wanting configuration so its next
        # configuration identity is claimed rather than sent to games by the
        # helper.
        state['config_status'] = 'USB session ended: ' + str(exc)
        state['config_phase'] = 'failed'
    finally:
        control.clear_device()
        if state.get('config_wanted', True):
            # not letting go (the unit vanished or another was picked, or it is
            # coming back): don't send it to games under ourselves
            handle.before_close = None
        try:
            handle.close()
        except Exception:
            pass
        if _active_usb_handle is handle:
            _active_usb_handle = None
        if not restart:              # the same unit reopening keeps the editor's caches
            state['driving'] = None
        state['config_claimed'] = False
        state['g7_pad_absent'] = False
        state['g7_rejecting'] = False
        state.update(gyro=None, accel=None, imu_time=0.0)
        if restart:
            state['config_status'] = 'Reopening the configuration session…'
            state['config_phase'] = 'claiming'
            time.sleep(1.6)
        elif not state.get('config_wanted') and not telemetry_error and not session_error:
            g7handoff.drop_lock()
            # through the dongle the start-up only takes as the pad connects
            state['config_status'] = ('Released to games. Turn the controller off and on '
                                      'to play with it.' if handoff_on and on_dongle
                                      else 'Released to games')
            state['config_phase'] = 'released'


def read_session_supernova(ctrl):
    """Open a Super Nova's config channel, publish it, and run the live view.

    The config channel is the hidraw node of the dongle's HID interface 1 (the
    one declaring vendor page 0xffa0). It is opened here, on the reader thread,
    checked to really be a Super Nova -- 3537:103e is shared with the T3 Pro --
    and published through control.set_supernova_link; bridge workers then send
    whole-block reads/writes through control.supernova_request. Input for the
    live view comes from evdev (xpad, interface 0) exactly as for any evdev pad,
    and reading it here is what keeps this session alive until the pad is
    unplugged or another one selected.

    Failure modes, each with its own message:
      * no 0xffa0 node: the dongle is not in PC mode (in its Switch/PS modes it
        is a different USB device altogether) -> input-only;
      * open refused: udev rule missing -> input-only, with the access banner;
      * no reply: the pad is off or asleep behind the dongle -> retry shortly;
      * the write fails (OSError): the dongle was unplugged or switched modes
        mid-check -> return, and read_controller finds it again;
      * another device type: a T3 Pro on the shared dongle -> input-only."""
    from vendors.gamesir.models.supernova import config as sn_config
    from vendors.gamesir.models.supernova import transport as sn_transport

    def input_only(status):
        state['config_status'] = status
        state['config_phase'] = ''           # no claim session on this pad
        state['driving'] = None
        read_session_evdev(ctrl['id'], force_wrong_mode=True)

    node = sn_transport.config_node(ctrl['nodes'])
    if node is None:
        input_only('Super Nova: no configuration channel found. Put the dongle '
                   'in PC mode; input works.')
        return
    try:
        link = sn_transport.SuperNovaLink(node)
    except OSError:
        try:
            from doctor import classify_open_failure
            state['access'] = classify_open_failure(node)
        except Exception:
            state['access'] = None
        input_only(f'Super Nova: cannot open {node}; input works.')
        return
    try:
        info = sn_config.check_is_super_nova(link)
    except TimeoutError:
        link.close()
        state['mode_ok'] = False
        state['config_status'] = 'Super Nova: the pad is not answering. Switch it on.'
        state['config_phase'] = ''           # no claim session on this pad
        time.sleep(2.0)
        return
    except OSError:
        # The dongle went away under the check (EPROTO/ENODEV on a replug or a
        # mode switch). Uncaught, this killed the reader thread and froze the
        # live view for good; returning lets read_controller find it again.
        link.close()
        state['mode_ok'] = False
        return
    except sn_config.PadError as e:
        link.close()
        input_only(f'{e}. Input works; configuration is for the Super Nova only.')
        return

    state['access'] = 'ok'
    pct, charging = supernova.battery_from_info(info)   # same reply, no extra read;
    state['battery'] = pct                  # None = no reading; the bridge refreshes it
    state['charging'] = charging
    state['config_status'] = ''
    state['config_phase'] = ''           # no claim session on this pad
    state['config_claimed'] = False      # nothing is claimed: games keep the pad
    state['profile'] = 1                 # its single configuration page
    state['edit_profile'] = 1
    state['driving'] = ctrl['id']
    control.set_supernova_link(link)
    try:
        read_session_evdev(ctrl['id'])
    finally:
        control.clear_supernova_link()
        link.close()
        state['driving'] = None


def read_session_kaleid(ctrl):
    """Own a Kaleid's GIP register interface so its lighting can be edited.

    Much simpler than the G7's session, and deliberately so:
      * NO heartbeat command. The pad answers register reads for as long as the
        claim is held, with no liveness command of its own to send.
      * It does still need TRAFFIC, though. The pad idles its lighting animation
        after ~15-30s of silence on the claimed interface (kaleid.ANIM_IDLE_TIMEOUT),
        so the slot poll below is load-bearing: it is what keeps the animation
        playing while the owner edits, not just how the editor follows the slot.
        Do not back it off or make it event-driven without replacing it with
        something else that talks to the pad at least that often.
      * NO identity transition. A Kaleid is only detected as KALEID when it is
        already in the GIP identity; the other two modes are KALEID_OTHER, which
        asks for the chord instead. Nothing in software moves the pad between
        them (`M + Xbox` is firmware).

    No input telemetry is decoded. The pad does stream it on this channel -- its
    sticks rest at 0x80, so 8-bit axes -- but the frame layout has not been
    mapped, so telemetry is dropped rather than guessed at. Claiming interface 0
    detaches xpad, which is why this is a visible claim with a Release button, as
    on the G7: while it is held the controller is unavailable to games.

    Releasing the claim does NOT change the pad's USB identity: it stays at 1012
    and `xpad` re-binds to it, so nothing is asked of the owner afterwards. (An
    earlier note here claimed a release re-enumerated it back to 1082 and the
    status line said to press `M + Xbox` again -- measured wrong: the identity was
    still 1012 90 seconds after a release, with the pad untouched. Only the chord
    moves it between identities.)
    """
    global _active_usb_handle
    usbmeta = ctrl.get('usb') or {}
    try:
        handle = kaleid.open_device(usbmeta['bus'], usbmeta['address'],
                                    usbmeta['sysfs'])
    except Exception as exc:
        state['config_claimed'] = False
        state['config_status'] = str(exc)
        state['config_phase'] = 'failed'
        state['access'] = ('no-access' if getattr(exc, 'errno', None)
                           in (errno.EACCES, errno.EPERM) else None)
        state['mode_ok'] = False
        state['config_wanted'] = False
        return

    _active_usb_handle = handle
    control.set_device(handle)
    state['driving'] = ctrl['id']
    state['config_claimed'] = True
    state['config_status'] = 'Configuring lighting · controller unavailable to games'
    state['config_phase'] = 'claimed'
    state['access'] = 'ok'
    state['mode_ok'] = True
    last_slot = last_scan = 0.0
    session_error = False
    try:
        while state.get('config_wanted', True):
            if state.get('demo'):
                break
            now = time.time()
            control.pump_reads()
            # Which lighting record the pad is showing, AND the keepalive that
            # stops it idling its animation (see the note above).
            if now - last_slot >= kaleid.KEEPALIVE_SECS:
                control.request_regs([(kaleid.LIGHT_BANK, 0x0000, 1)])
                last_slot = now
            if now - last_scan >= 1.0:
                last_scan = now
                ids = [c['id'] for c in _rescan()]
                if ctrl['id'] not in ids or state.get('selected') not in (None, ctrl['id']):
                    break
            report = handle.read(kaleid.REPORT_SIZE, timeout_ms=120)
            if not report:
                continue
            decoded = kaleid.register_reply(report)
            if decoded is None:
                continue                  # input telemetry, or not ours
            bank, addr, data = decoded
            control.store_reg_result(bank, addr, data)
            if bank == kaleid.LIGHT_BANK and addr == 0x0000 and data:
                state['led_slot'] = data[0]
    except Exception as exc:
        session_error = True
        state['config_wanted'] = False
        state['config_status'] = 'USB session ended: ' + str(exc)
        state['config_phase'] = 'failed'
    finally:
        control.clear_device()
        try:
            handle.close()
        except Exception:
            pass
        if _active_usb_handle is handle:
            _active_usb_handle = None
        state['driving'] = None
        state['config_claimed'] = False
        state['led_slot'] = None
        if not state.get('config_wanted') and not session_error:
            state['config_status'] = 'Released to games'
            state['config_phase'] = 'released'


# --- press-to-select --------------------------------------------------------
def _maybe_select(port):
    """Switch to `port` if it's a connected controller other than the current
    one. No-op with a single controller (nothing to switch between)."""
    if not port:
        return
    ids = [c['id'] for c in state['controllers']]
    if len(ids) >= 2 and port in ids and port != state.get('selected'):
        state['selected'] = port


def press_select_loop():
    """Watch every connected GameSir pad's evdev button events; a button press on
    a controller that ISN'T selected switches to it ('press to select').

    Uses evdev (the standard gamepad interface) rather than the vendor channel:
    the Cyclone's 0x12 report only streams while we heartbeat it, so a
    non-selected controller is silent there — but its buttons always reach evdev.
    Works uniformly for Cyclone and G7."""
    from gs_common import parse_devices, VENDOR_VID
    fds = {}                    # fd -> (path, port)
    open_paths = set()

    def sync():
        for d in parse_devices():
            if d['vendor'] != VENDOR_VID:
                continue
            for ev in d['events']:
                if ev in open_paths:
                    continue
                try:
                    fd = os.open(ev, os.O_RDONLY | os.O_NONBLOCK)
                except OSError:
                    continue
                open_paths.add(ev)
                fds[fd] = (ev, evdev_port(ev))

    def drop(fd):
        path, _ = fds.pop(fd, (None, None))
        open_paths.discard(path)
        try:
            os.close(fd)
        except OSError:
            pass

    last_scan = 0.0
    while True:
        if state.get('demo'):           # demo mode: no real pads to watch
            time.sleep(0.3)
            continue
        now = time.time()
        if now - last_scan > 1.5:       # pick up (re)enumerated pads
            last_scan = now
            sync()
        if not fds:
            time.sleep(0.5)
            continue
        try:
            r, _, _ = select.select(list(fds), [], [], 0.3)
        except OSError:
            for fd in list(fds):
                drop(fd)
            continue
        for fd in r:
            try:
                data = os.read(fd, _EV_SIZE * 32)
            except BlockingIOError:
                continue
            except OSError:
                drop(fd)
                continue
            port = fds.get(fd, (None, None))[1]
            for i in range(0, len(data) - _EV_SIZE + 1, _EV_SIZE):
                _, _, etype, code, value = struct.unpack(_EV_FMT, data[i:i + _EV_SIZE])
                if etype == _EV_KEY and value == 1:   # a button went down
                    _maybe_select(port)
                    break
