"""
GameSir Cyclone 2 - command / write layer
=========================================
Everything the host SENDS to the controller over the vendor command channel
(report 0x0F): the shared device handle, the thread-safe writer, and the
high-level commands (profile, rumble, register write).

Commands and the read loop share ONE hid handle across threads, so every write
goes through a single lock. The handle is REBOUND on each reconnect, so callers
must never cache it: `send_cmd` reads the current handle live, and the reader
publishes the handle via `set_device` / `clear_device`.
"""

import collections
import threading
import time

from gs_common import pad
import controller_profile as profiles
from vendors.gamesir.models.g7pro import protocol as g7pro
from vendors.gamesir.models.kaleid import protocol as kaleid
from vendors.gamesir.models.g7se import protocol as g7se
from vendors.gamesir.models.nova2lite import protocol as nova2lite

_write_lock = threading.Lock()   # one COMMAND at a time (send_cmd)
_wseq_lock = threading.Lock()    # one write SEQUENCE at a time (write_reg) — the
                                 # controller drops back-to-back commands, so two
                                 # threads' chunk streams must never interleave
_device = None
_generation = 0        # bumped on each (re)bind so a multi-step operation can
                       # tell the device handle was swapped under it


def set_device(dev):
    """Publish the freshly-opened handle so commands target it. Advances the
    session generation so an in-flight multi-write (config Apply, backup restore,
    loader entry) can tell the controller was switched/reconnected under it, and
    drops any reads queued for the OLD handle so the new session starts clean."""
    global _device, _generation
    with _write_lock:
        _device = dev
        _generation += 1
    _reset_reads()


def clear_device():
    """Drop the handle (on disconnect); commands become no-ops until reopened.
    Also drops pending reads so none are attributed to a later session."""
    global _device
    with _write_lock:
        _device = None
    _reset_reads()


def generation():
    """Current device-session generation. Capture it when a multi-step operation
    begins and pass it back via `gen=` to send_cmd/write_reg; those calls then
    refuse once the handle is rebound, so a controller switch mid-operation can't
    deliver the remaining writes to a different unit."""
    return _generation


# --- Super Nova: command/reply protocol over its own hidraw link ------------
# Not the register channel above: the pad answers request/reply commands on
# the hidraw node of its HID interface 1 (vendors/gamesir/models/supernova).
# The reader thread opens the link and publishes it here; bridge worker
# threads send through supernova_request(), one request at a time, refused
# after a rebind exactly like send_cmd's `gen` rule. Nothing else reads the fd.
_sn_link = None
_sn_lock = threading.Lock()


def set_supernova_link(link):
    """Publish an opened SuperNovaLink (reader thread). Advances the session
    generation like set_device, so staged work for another unit refuses."""
    global _sn_link, _generation
    with _sn_lock:
        with _write_lock:
            _sn_link = link
            _generation += 1
    _reset_reads()


def clear_supernova_link():
    global _sn_link
    with _sn_lock:
        _sn_link = None
    _reset_reads()


def supernova_request(name, payload=b'', gen=None):
    """Send one Super Nova command and return its reply body.

    Raises RuntimeError when there is no link, the session was rebound under
    the caller (`gen`), or the active profile is not a recognized controller --
    raising rather than returning False because the callers are multi-step
    (editor.apply_edits) and must stop, not carry on with a missing reply.
    TimeoutError and protocol refusals propagate from the link."""
    with _sn_lock:
        if _sn_link is None:
            raise RuntimeError('Super Nova is not connected')
        if gen is not None and gen != _generation:
            raise RuntimeError('controller changed during the operation')
        if not profiles.is_recognized():
            raise RuntimeError('controller not recognized')
        return _sn_link.request(name, payload)


class SuperNovaSession:
    """`link` for editor/config (request(name, payload) -> body), pinned to the
    session generation captured at construction."""

    def __init__(self, gen=None):
        self.gen = generation() if gen is None else gen

    def request(self, name, payload=b''):
        return supernova_request(name, payload, gen=self.gen)


def send_cmd(*payload, gen=None, probe=False, padded=True):
    """Thread-safe padded command write to the current device.

    Refuses (returns False) when the connected controller is NOT a recognized
    model: the active register/command map falls back to the Cyclone's, so firing
    Cyclone-framed commands at an unknown device could corrupt it. This is the
    single choke point behind every write path (register writes via write_reg,
    profile/rumble/playback, loader entry), so a new write path can't silently
    bypass the guard — the reason to guard here instead of at each call site.

    `probe=True` exempts the reader's own session-maintenance traffic — the
    heartbeat, the profile/lighting queries, and queued register READS — which
    must keep flowing to sustain and read a session and never change device state.

    If `gen` is given and no longer matches the live session generation, the write
    is refused (the device was rebound under the caller — e.g. a controller
    switch). All checks and the write are atomic under the lock, so no write can
    straddle a rebind. ``padded=False`` keeps GIP motor commands at their exact
    packet length while retaining the same device and session guards."""
    with _write_lock:
        if _device is None:
            return False
        if not probe and not profiles.is_recognized():
            return False
        if gen is not None and gen != _generation:
            return False
        if profiles.active() is profiles.G7_SE:
            from gs_state import state
            if (not g7se.CONFIGURATION_VERIFIED or gen is None or state.get('selected') != state.get('driving')
                    or not g7se.allowed_app_request(payload) or padded):
                return False
        try:
            written = _device.write(pad(*payload) if padded else bytes(payload))
            return written == len(payload) if profiles.active() is profiles.G7_SE else True
        except Exception:
            return False


def set_profile(n, gen=None):
    """Make profile `n` active; the device answers the periodic get-profile query.

    ⚠ REFUSED on a controller whose profile declares no software profile switch.
    Command 0x07 is harmless on the Cyclone family but does not select anything on
    the Kaleid: it writes offset 0x3f of the PROFILE banks -- the profile ->
    lighting-record link -- and collapses several of the on-pad chords onto one
    record. Measured on real hardware, and repaired by writing 0x3f back.

    Guarded here rather than at each call site because this is the only place the
    app sends 0x07, so the damage cannot be reintroduced by a new caller. Both
    whole-pad walks (backup export, backup restore, reset-all-profiles) switch
    profiles through here, and each has an unguarded trailing
    `set_profile(original)` that would otherwise fire even for a model with no
    editable banks."""
    global _switch_target, _switch_sent_seq
    if not profiles.active().software_profile_switch:
        return False
    from gs_state import state
    seq = state.get('profile_seq', 0)
    if not send_cmd(0x0F, 0x07, n, gen=gen):
        return False
    _switch_target, _switch_sent_seq = n, seq
    return True


# The profile the reader last heard is only trustworthy if it heard it AFTER the
# most recent switch command: until then state['profile'] is the old answer (the
# G7 Pro is only asked every ~4 s). Every reply bumps state['profile_seq'].
_switch_target = None       # profile the latest 0x07 asked for
_switch_sent_seq = None     # state['profile_seq'] when it was sent


def _answered_since_switch():
    from gs_state import state
    return _switch_sent_seq is None or state.get('profile_seq', 0) > _switch_sent_seq


def profile_confirmed(n):
    """The pad has REPORTED profile `n` since the last switch command."""
    from gs_state import state
    return state.get('profile') == n and _answered_since_switch()


def expected_profile():
    """The profile the pad is on, or is being switched to: a just-requested
    switch counts before the pad has answered it."""
    from gs_state import state
    return state.get('profile') if _answered_since_switch() else _switch_target


def _query_profile(gen):
    """Ask the pad which profile is active now, instead of waiting for the
    session's own poll (every ~1 s on the Cyclone family, ~4 s on the G7 Pro)."""
    if profiles.active().write_style == 'g7':
        g7_query_info(0x0B, gen)
    else:
        send_cmd(0x0F, 0x0B, probe=True)





def switch_profile(n, gen=None, check=None, tries=3, confirm=2.5, settle=0.2):
    """Switch the pad to profile `n` and CONFIRM it from a reply that arrived
    AFTER the switch command (see profile_confirmed).

    The ONE place a whole-pad walk or a Save switches profile. A profile bank
    only takes reads/writes while that profile is active, so acting on an
    unconfirmed switch reads or writes the wrong state. A dropped switch is
    re-sent (`tries` in all); a refused one (no device, a model with no
    software switch, a stale `gen`) fails at once rather than waiting. `check`
    is the caller's session check, run on every poll -- it raises to abort.
    The pad is asked for its profile straight after each switch, and every
    second while waiting. After a switch, wait `settle` so the first bank
    command isn't sent back-to-back with it (the controller drops those)."""
    sent = False
    for _ in range(tries):
        if check:
            check()
        if gen is not None and gen != _generation:
            return False
        if profile_confirmed(n):
            if sent:
                time.sleep(settle)
            return True
        if not set_profile(n, gen=gen):
            return False
        sent = True
        start = time.monotonic()
        asked = 0.0
        while time.monotonic() - start < confirm:
            if check:
                check()
            if gen is not None and gen != _generation:
                return False
            if profile_confirmed(n):
                time.sleep(settle)
                return True
            waited = time.monotonic() - start
            if waited >= 0.15 and (asked == 0.0 or waited - asked >= 1.0):
                _query_profile(gen)
                asked = waited
            time.sleep(0.04)
    return False


class PadWalk:
    """A whole-pad walk's (export, restore, reset all) hold on the pad it began on.

    The 8K and Tarantula leave USB and come back when their poll rate changes,
    and so on every switch between profiles with different rates. Measured on an
    8K behind its dongle: the switch is confirmed after 0.05-0.17 s, the pad is
    gone at 0.5 s and back at 1.8 s in a new session, where everything pinned to
    the old generation is refused. The walk waits for it and goes on.

    Only for models known to do this, only on the port it began on, with the same
    model there (two units of one model can't be told apart), and only once the
    pad has reported its profile in the new session: a docked 8K doesn't, so
    nothing is written to it. With a second GameSir device plugged in the reader
    moves on to that one meanwhile, and the walk stops."""

    DROP_WINDOW = 1.0        # s after a switch in which the pad may still leave
    REJOIN_TIMEOUT = 10.0    # s to wait for it to come back
    REJOINS = 3              # times one step may lose the pad before giving up

    def __init__(self):
        from gs_state import state
        self.state = state
        self.gen, self.unit, self.prof = generation(), state.get('driving'), profiles.active()
        self.gone = False

    def lost(self):
        """The session this walk is pinned to has ended."""
        return self.gen != generation() or self.state.get('driving') != self.unit

    def _drops(self):
        """Whether the pad leaves within DROP_WINDOW (a model that never does
        isn't waited for)."""
        end = time.monotonic() + (self.DROP_WINDOW if self.prof.leaves_usb_on_rate_change else 0)
        while not self.lost():
            if time.monotonic() >= end:
                return False
            time.sleep(0.02)
        return True

    def rejoin(self):
        """Wait for the pad to come back and pin the walk to its new session."""
        if not self.prof.leaves_usb_on_rate_change:
            return False
        end, seen = time.monotonic() + self.REJOIN_TIMEOUT, None
        while not self.gone and time.monotonic() < end:
            if self.state.get('selected') not in (None, self.unit):
                break                           # another controller was picked
            gen, seq = generation(), self.state.get('profile_seq', 0)
            if (gen != self.gen and self.state.get('driving') == self.unit
                    and profiles.active() is self.prof):
                if seen is None or seen[0] != gen:
                    seen = (gen, seq)
                elif seq > seen[1]:
                    self.gen = gen
                    return True
            time.sleep(0.02)
        self.gone = True
        return False

    def switch(self, n, **timing):
        """switch_profile(n), through the pad leaving and coming back."""
        for _ in range(self.REJOINS):
            if not self.lost():
                already = profile_confirmed(n)
                done = switch_profile(n, gen=self.gen, **timing)
                if done and already:
                    return True
                if not self._drops():           # still on n? (an on-pad chord)
                    return done and profile_confirmed(n)
            if not self.rejoin():
                return False
        return False


_gip_seq = 0
_gip_seq_lock = threading.Lock()


def rumble(left, right, gen=None, write_style=None, trigger_left=0, trigger_right=0):
    style = write_style or profiles.active().write_style
    if style not in ('g7', 'g7se', 'cyclone', 't4n2'):
        return False
    if style in ('g7', 'g7se'):
        global _gip_seq
        with _gip_seq_lock:
            _gip_seq = (_gip_seq % 255) + 1  # GIP reserves sequence zero
            make = g7se.rumble_packet if style == 'g7se' else g7pro.rumble_packet
            packet = make(_gip_seq, left, right, trigger_left, trigger_right)
            return send_cmd(*packet, gen=gen, padded=False)
    if trigger_left or trigger_right:
        return False
    if style == 't4n2':
        return send_cmd(*nova2lite.rumble_packet(left, right), gen=gen, padded=False)
    return send_cmd(0x0F, 0x20, 0x66, 0x55, left, right, gen=gen)


def rumble_test(on_done=None, motor='grips', strength=0xC0):
    gen = generation()
    style = profiles.active().write_style

    def run():
        strength_value = max(0, min(255, int(strength)))
        motors = {
            'grips': (strength_value, strength_value, 0, 0),
            'left': (strength_value, 0, 0, 0),
            'right': (0, strength_value, 0, 0),
            'left_trigger': (0, 0, strength_value, 0),
            'right_trigger': (0, 0, 0, strength_value),
        }
        if motor not in motors or (motor.endswith('_trigger') and style not in ('g7', 'g7se')):
            if on_done:
                on_done(False, 'This motor test is not supported for the selected controller.')
            return
        left, right, trigger_left, trigger_right = motors[motor]
        if not rumble(left, right, gen=gen, write_style=style,
                      trigger_left=trigger_left, trigger_right=trigger_right):
            if on_done:
                on_done(False, 'Could not send rumble. Connect the controller and choose Configure controller.')
            return
        try:
            time.sleep(0.4)
        finally:
            stopped = rumble(0x00, 0x00, gen=gen, write_style=style)
        if on_done:
            on_done(stopped, '' if stopped else 'Controller disconnected or changed during the test.')

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


SUPERNOVA_TEST_PULSE = 0.4     # s the test button stays busy (the pulse is shorter)


def supernova_vibrate_test(side, percent, on_done=None):
    """Play the Super Nova's own vibration test pulse at `percent` (0..100).

    `set_vibrate_test` (0a 04) as GameSir's app frames it, <left> <right> 0 0,
    with the slider's value in its own side's byte. Tried on a real pad from
    Linux (2026-10-10): one short pulse that stops by itself, its strength
    following the value (0a weak, 64 strong); either byte drives BOTH motors,
    so it previews a strength, not a single motor; all zeros does nothing.
    Nothing is stored (a backup diffed identical afterwards) and nothing is
    saved. Runs on a worker thread: the request blocks on the pad's reply."""
    gen = generation()
    percent = max(0, min(100, int(percent)))
    payload = bytes((percent, 0, 0, 0) if side == 'left' else (0, percent, 0, 0))

    def run():
        try:
            body = supernova_request('set_vibrate_test', payload, gen=gen)
        except Exception as e:
            ok, msg = False, f'Could not send the test: {e}'
        else:
            ok = len(body) == 1 and body[0] == 0
            msg = '' if ok else f'The pad refused the test (status {body.hex()}).'
        if ok:
            time.sleep(SUPERNOVA_TEST_PULSE)   # one pulse at a time
        if on_done:
            on_done(ok, msg)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


_g7_seq = 0            # rolling sequence for the G7's enveloped writes
_g7_seq_lock = threading.Lock()


def _send_g7(command, *payload, gen=None, probe=False):
    """Send one sequenced command through the current claimed USB handle.

    Also the Kaleid's sequencer: `0f 00 <seq> <command>` IS a GIP header, so the
    same envelope serves both. Sequence runs 1..255 on the same grounds `rumble`
    gives for skipping zero -- one convention per file, and every Kaleid transfer
    verified on hardware used this range.
    """
    global _g7_seq
    with _g7_seq_lock:
        _g7_seq = (_g7_seq % 255) + 1
        seq = _g7_seq
    return send_cmd(0x0F, 0x00, seq, command, *payload, gen=gen, probe=probe)


def g7_heartbeat(gen=None):
    return _send_g7(0x02, 0xF2, 0x00, gen=gen, probe=True)


def g7_query_info(selector, gen=None):
    return _send_g7(0x01, selector, gen=gen, probe=True)


def write_reg(bank, addr, data, write_style=None, gen=None):
    """Thread-safe register write, chunked to fit the 64-byte report. Frames the
    command for whichever controller is active: the Cyclone sends the bare
    `0f 03 …` register write; the G7 wraps the SAME inner command in its
    sequenced envelope `0f 00 <seq> 3c | 03 …` (write_style on the profile).

    The Kaleid's 'gip' style frames writes EXACTLY as the G7 does -- the G7's
    `0f 00 <seq>` prefix is itself a GIP header, so that envelope transfers
    unchanged -- but skips `_write_g7_safe`: the long-suffix, dpad-swap and
    custom-curve quirks in there are G7 firmware behaviour, and the Kaleid's
    writes landed byte-exact without them (full-bank diff: zero bytes changed).

    A multi-register operation (config Apply / backup restore) captures the
    profile's `write_style` ONCE and passes it here, so a controller switch
    partway through can't reframe the remaining chunks for the wrong device.
    Omitted, it resolves the live active profile (fine for a one-off write).

    `gen` pins the write to a device session (see generation()): a multi-register
    operation captures it once and passes it here, so a controller switch mid-way
    makes each remaining chunk refuse (return False) instead of landing on the
    newly-bound unit. Returns False on the first refused/failed chunk.

    The WHOLE chunk sequence runs under _wseq_lock: send_cmd's lock only makes
    individual commands atomic, so two concurrent write_reg calls (every bridge
    write spawns its own thread — e.g. editing L4's and R4's macros in quick
    succession) interleaved their chunks with no spacing, and the controller
    SILENTLY DROPS commands that arrive back-to-back. Measured on-device
    (l4r4_concurrent probe): concurrent unserialized writes corrupted both
    macro blocks in 3/3 rounds — stale bytes where dropped chunks never landed —
    while serialized writes were clean in 3/3. The trailing 20ms sleep inside
    the loop also spaces the LAST chunk from the next caller's first."""
    style = write_style or profiles.active().write_style
    if style == 'g7se':
        if profiles.active() is not profiles.G7_SE or gen is None:
            return False
        with _wseq_lock, _se_seq_lock:
            sequence = _next_se_sequence()
            try:
                request = g7se.settings_write(sequence, bank, addr, data)
            except ValueError:
                return False
            return send_cmd(*request, gen=gen, padded=False)
    if style == 't4n2':
        if profiles.active() is not profiles.NOVA_2_LITE or not nova2lite.device_info_verified():
            return False
        with _wseq_lock:
            pkts = nova2lite.write_packets(bank, addr, data)
            if not pkts:
                return False
            for pkt in pkts:
                if not send_cmd(*pkt, gen=gen, padded=False):
                    return False
                time.sleep(0.02)
            return True
    if style not in ('cyclone', 'g7', 'gip'):
        # 'supernova' writes whole blocks through supernova_request (its editor),
        # 'none' writes nothing; neither may fall through to Cyclone framing.
        return False
    enveloped = style in ('g7', 'gip')
    # inner block caps at 60B (5B header + 55 data); a bare Cyclone frame spends
    # 4 more bytes on the report header, leaving 48
    chunk_len = 55 if enveloped else 48
    with _wseq_lock:
        if style == 'g7':
            return _write_g7_safe(bank, addr, list(data), gen)
        return _write_reg_chunks(bank, addr, data, enveloped, gen, chunk_len)


def _g7_addressed(bank, addr, data, gen=None, declared_len=None):
    """Write addressed bytes, splitting at both packet and register-page edges.

    The receiver drops the continuation of a page-crossing write unless a
    heartbeat separates the two packets, so each continuation gets the same
    heartbeat pacing as the hardware-tested protocol client.
    """
    data = list(data)
    pos = 0
    first = True
    while pos < len(data) or (first and not data):
        a = addr + pos
        room = min(55, 0x100 - (a & 0xff))
        chunk = data[pos:pos + room]
        ln = declared_len if first and declared_len is not None else len(chunk)
        if not _send_g7(0x3C, 0x03, bank, (a >> 8) & 0xff, a & 0xff,
                        ln, *chunk, gen=gen):
            return False
        first = False
        if not chunk:
            break
        pos += len(chunk)
        time.sleep(0.03)
        if pos < len(data):
            if not g7_heartbeat(gen):
                return False
            time.sleep(0.03)
    return True


def read_reg_sync(bank, addr, length, gen=None, timeout=2.5):
    """Queue one read for the reader-owned session and wait for its fresh reply."""
    request_regs([(bank, addr, length)])
    deadline = time.time() + timeout
    while time.time() < deadline:
        if gen is not None and gen != generation():
            return None
        got = reg_result(bank, addr)
        if got is not None:
            return list(got[:length])
        time.sleep(0.025)
    return None


def _write_g7_safe(bank, addr, data, gen):
    """Apply G7 firmware quirks while keeping ``write_reg``'s public contract."""
    from vendors.gamesir.models.g7pro import protocol as g7
    if gen is not None and gen != generation():
        return False
    if not g7_heartbeat(gen):
        return False
    time.sleep(0.03)

    # Deadzone writes span neighbouring storage.  Preserve a fresh suffix rather
    # than replaying capture-time constants and silently reverting another edit.
    if addr in g7.LONG_SUFFIX and len(data) == 1:
        suffix = read_reg_sync(bank, addr + 1, g7.LONG_SUFFIX[addr], gen=gen)
        if suffix is None:
            return False
        ok = _g7_addressed(bank, addr, data + suffix, gen)
    # Swap left-stick/D-pad is the same long-form family and fills one packet.
    elif addr == 0x002B and data:
        # Bytes 0x2b and 0x2c are both owned by this toggle; preserve the
        # collateral range beginning at 0x2d, not a shifted copy beginning at
        # 0x2c (which would move every neighbouring setting by one byte).
        suffix = read_reg_sync(bank, addr + 2, 53, gen=gen)
        if suffix is None:
            return False
        val = 1 if data[0] else 0
        ok = _g7_addressed(bank, addr, [val, val] + suffix, gen)
    # Unbind uses the allocation length 2 but only one trailing zero byte.
    elif addr in {a for _n, a in g7.REMAP_SLOTS} and data[:2] == [0, 0]:
        ok = _g7_addressed(bank, addr, [0], gen, declared_len=2)
    # Custom mode is selected separately, then initialise its documented
    # scale/origin bytes and write the three interior points at +4/+6/+8. The
    # scale write matters on an untouched profile, whose entire curve block can
    # still be zero; point-only writes would leave the curve marked unconfigured.
    elif addr in (0x0144, 0x0164, 0x00DC, 0x00F8) and data and data[0] == 3:
        ok = _g7_addressed(bank, addr, [3, 0], gen, declared_len=1)
        if ok:
            if not g7_heartbeat(gen):
                ok = False
            else:
                time.sleep(0.03)
                ok = _g7_addressed(bank, addr + 1, data[1:4], gen)
        for off in (4, 6, 8):
            if ok:
                if not g7_heartbeat(gen):
                    ok = False
                    break
                time.sleep(0.03)
                ok = _g7_addressed(bank, addr + off, data[off:off + 2], gen)
    else:
        ok = _g7_addressed(bank, addr, data, gen)
    time.sleep(0.03)
    return bool(ok and g7_heartbeat(gen))


def _write_reg_chunks(bank, addr, data, enveloped, gen, chunk_len):
    global _g7_seq
    i = 0
    while i < len(data):
        chunk = data[i:i + chunk_len]
        a = addr + i
        inner = (0x03, bank, (a >> 8) & 0xFF, a & 0xFF, len(chunk), *chunk)
        if enveloped:
            ok = _send_g7(0x3C, *inner, gen=gen)
        else:
            ok = send_cmd(0x0F, *inner, gen=gen)
        if not ok:
            return False
        time.sleep(0.02)
        i += chunk_len
    return True


# --- register READ request/response ----------------------------------------
# The reader thread owns the hid handle, so register reads can't be done
# synchronously from another thread. Instead callers QUEUE reads here; the
# reader thread pumps them (one in flight at a time, resending on timeout) and
# stores replies, which callers poll via reg_result().
_read_lock = threading.Lock()
_read_q = collections.deque()      # pending (bank, addr, length)
_read_results = {}                 # (bank, addr) -> list[int]
_inflight = None                   # {'key', 'cmd', 't'} or None
_se_sequence = 0
_se_seq_lock = threading.RLock()


def _next_se_sequence():
    global _se_sequence
    _se_sequence = _se_sequence % 255 + 1
    return _se_sequence


def se_send(command, payload, gen=None):
    if profiles.active() is not profiles.G7_SE:
        return None
    with _se_seq_lock:
        sequence = _next_se_sequence()
        request = g7se.nexus_request(sequence, command, payload)
        if send_cmd(*request, gen=generation() if gen is None else gen, padded=False):
            return sequence
    return None


def store_se_reply(report):
    """Route only a complete reply to the exact in-flight SE read request."""
    global _inflight
    if len(report) < 9:
        return False
    with _read_lock:
        if _inflight is None or not g7se.reply_sequence_ok(report, _inflight.get('sequence')):
            return False
        bank, addr, length = _inflight['cmd']
        data = g7se.match_read(report, bank, addr, length)
        if data is None:
            return False
        _read_results[(bank, addr)] = list(data)
        _inflight = None
        return True


def store_t4n2_reply(report):
    """Route a Nova 2 Lite T4N2 read reply to the in-flight read request."""
    global _inflight
    with _read_lock:
        if _inflight is None:
            return False
        bank, addr, length = _inflight['cmd']
        data = nova2lite.match_read_reply(report, bank, addr, length)
        if data is None:
            return False
        _read_results[(bank, addr)] = list(data)
        _inflight = None
        return True


def _reset_reads():
    """Drop all queued/in-flight reads and their results. Called on every (re)bind
    and disconnect so a new session never inherits the previous device's pending
    reads -- results are keyed only by (bank, addr), so a stale reply would
    otherwise be attributed to (or stitched into) the wrong unit."""
    global _inflight
    with _read_lock:
        _read_q.clear()
        _read_results.clear()
        _inflight = None
        nova2lite.reset_session_state()


def drop_pending_reads():
    """Forget queued and in-flight reads but keep the results already in, e.g.
    when the device has stopped answering, so the pump doesn't resend them
    forever."""
    global _inflight
    with _read_lock:
        _read_q.clear()
        _inflight = None


def request_regs(reqs):
    """Queue a batch of (bank, addr, length) reads, clearing their old results
    so a caller can tell fresh values from stale ones."""
    with _read_lock:
        for bank, addr, length in reqs:
            if profiles.active() is profiles.G7_SE and not g7se.allowed_setting_read(bank, addr, length):
                continue
            _read_results.pop((bank, addr), None)
            _read_q.append((bank, addr, length))


def cancel_se_rate_reads():
    """Retire optional rate discovery before Save or after its bounded timeout.

    A missing rate response must not starve remap reads in the shared queue.
    An abandoned reply cannot match a subsequent request's sequence.
    """
    global _inflight
    if profiles.active() is not profiles.G7_SE:
        return
    with _read_lock:
        def rate(cmd):
            return cmd[0] in g7se.RATE_BANKS and cmd[1:] == (g7se.POLL_RATE, 1)
        keep = [cmd for cmd in _read_q if not rate(cmd)]
        _read_q.clear()
        _read_q.extend(keep)
        if _inflight is not None and rate(_inflight['cmd']):
            _inflight = None


def reg_result(bank, addr):
    """Latest bytes read at (bank, addr), or None if not yet available."""
    with _read_lock:
        return _read_results.get((bank, addr))


def store_reg_result(bank, addr, data):
    """Called by the reader thread when a 0x10 0x05 reply arrives."""
    global _inflight
    with _read_lock:
        _read_results[(bank, addr)] = data
        if _inflight is not None and _inflight['key'] == (bank, addr):
            _inflight = None


def reads_idle():
    """True when no register read is queued or in flight."""
    with _read_lock:
        return _inflight is None and not _read_q


def settle_reads(timeout=3.0):
    """Wait for the queued reads to finish, then drop any that didn't. A profile
    bank only answers while its profile is active, so a read left over from before
    a switch is never answered and holds up every read queued after it. Values
    already read are kept. Returns whether the queue emptied by itself."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if reads_idle():
            return True
        time.sleep(0.02)
    drop_pending_reads()
    return False


def pump_reads():
    """Run from the reader thread between device reads: keep exactly one
    register read in flight, resending if a reply is dropped (the controller
    drops back-to-back commands)."""
    global _inflight
    if profiles.active().write_style == 'supernova':
        return          # no register reads exist on this pad; nothing to frame
    now = time.time()
    cmd = None
    with _read_lock:
        if _inflight is not None:
            if now - _inflight['t'] > 0.25:      # timed out -> resend
                _inflight['t'] = now
                cmd = _inflight['cmd']
        elif _read_q:
            bank, addr, length = _read_q.popleft()
            cmd = (bank, addr, length)
            _inflight = {'key': (bank, addr), 'cmd': cmd, 't': now}
    if cmd:
        bank, addr, length = cmd
        style = profiles.active().write_style
        if profiles.active() is profiles.G7_SE:
            sequence = se_send(5, bytes((4, bank)) + addr.to_bytes(2, 'big') + bytes((length,)))
            with _read_lock:
                if _inflight is not None and _inflight['cmd'] == cmd:
                    _inflight['sequence'] = sequence
        elif style == 't4n2':
            pkt = nova2lite.read_request_packet(bank, addr, length)
            if pkt is not None:
                send_cmd(*pkt, probe=True, padded=False)
            else:
                with _read_lock:
                    if _inflight is not None and _inflight['cmd'] == cmd:
                        _inflight = None
        elif style == 'gip':
            # Same envelope as the G7, but on the 0x3c vendor channel: that is the
            # one verified to answer reads on the Kaleid, where the G7's 0x05 was
            # never tried. GIP supplies the sequence in its own header.
            _send_g7(kaleid.VENDOR_CHANNEL, 0x04, bank, (addr >> 8) & 0xff,
                     addr & 0xff, length, probe=True)
        elif style == 'g7':
            _send_g7(0x05, 0x04, bank, (addr >> 8) & 0xff, addr & 0xff,
                     length, probe=True)
        else:
            send_cmd(0x0F, 0x04, bank, (addr >> 8) & 0xFF, addr & 0xFF,
                     length, probe=True)


# --- demo mode: answer register reads with defaults (no hardware) -------------
_demo_regs = {}                    # (bank, addr) -> list[int] overrides


def set_demo_regs(regs):
    """Install the per-controller default register map the demo pump answers from
    (keyed by (bank, addr)). Anything not in the map gets a generic default."""
    global _demo_regs
    _demo_regs = dict(regs or {})


def _demo_bytes(bank, addr, length):
    """Default bytes for a demo read. Curve blocks (10 bytes) get a linear diagonal
    so the response-curve editor draws sensibly; everything else defaults to zero
    (neutral: no deadzone, effects off, remaps unmapped, macros empty)."""
    v = _demo_regs.get((bank, addr))
    if v is not None:
        return list(v)[:length] + [0] * max(0, length - len(v))
    if length == 10:               # [type, intensity, 0, 0, (x,y)*3] linear preset
        return [0x00, 0x64, 0x00, 0x00, 0x27, 0x27, 0x80, 0x80, 0xD8, 0xD8]
    return [0] * length


def pump_demo_reads():
    """Demo stand-in for pump_reads: immediately answer every queued register read
    with a default, so the bridge's pollers populate exactly as they would from a
    real device. Runs from the (idled) reader loop while demo mode is on."""
    with _read_lock:
        q = list(_read_q)
        _read_q.clear()
    for bank, addr, length in q:
        store_reg_result(bank, addr, _demo_bytes(bank, addr, length))
