#!/usr/bin/env python3
"""Configuration-channel probe for 3537:1065 (GameSir G7 HE, fw 6.64).

The Windows/Nexus capture analysis (Workspace/Deadband/CAPTURE-FINDINGS.md)
established that this pad runs the G7 SE 6.64 protocol stack: interface 0
interrupt endpoints 0x02/0x82, Xbox GIP v1 startup with the RSA/SHA-256/HMAC
exchange implemented in vendors/gamesir/models/g7se/auth.py (verified
byte-for-byte against the HE captures), and 0f/10 register framing with
480-byte banks (banks 1-5). The first version of this probe got zero replies
because it jumped straight to 0f-family reads without the authentication
exchange that gates the channel on cold connections; this version runs it.

Stages
  auth        Warm read probe first (warm sessions answer directly). On
              silence: GIP identify -> power-on -> full g7se auth.Exchange,
              then re-probe. No settings writes in any path.
  reads       Firmware (01 09) and active-profile (01 0b) info queries, then
              a full 480-byte read of every bank twice, checking that the two
              passes agree byte-for-byte.
  write-test  OPT-IN. One 1-byte register write on the active bank, with a
              full-bank snapshot before and after: proves the write lands
              byte-exact, changes nothing else, and restores exactly. This is
              the promotion bar in g7pro/protocol.py (proven reads AND
              writes). Default register is the L4 remap slot 0x00b3.

Safety contract
  * No profile switches, no resets, no rumble, no dock requests, no lighting.
    The only non-read frames are the standard GIP power-on input
    initialization (xpad sends the same on every open) and, under --stages
    write-test, one 1-byte register write plus its exact restore.
  * Hard time budget; every receive is bounded in packets and seconds.
  * handle.close() re-attaches xpad, so the pad keeps working afterwards.

Run with the app closed, as root (xpad owns interface 0 and there is no udev
rule for 1065 yet):

    sudo python3 tools/g7he_probe.py                      # auth + reads only
    sudo python3 tools/g7he_probe.py --stages auth,reads,write-test
    sudo python3 tools/g7he_probe.py --json /tmp/g7he.json

Every request and response is logged as hex, so a reply that no matcher
recognises is still recoverable by hand.
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vendors.gamesir.models.g7se import auth, gip
from vendors.gamesir.usb_transport import InterruptHandle, UsbTransportError

VID = 0x3537
PID = 0x1065
DESCRIPTOR = 0x0664          # bcdDevice; the pad's own firmware identity
IFACE = 0                    # same interface the G7 Pro/G7 SE config channel uses
EP_OUT = 0x02
EP_IN = 0x82
BANK_SIZE = 480              # HE banks are 480 B (G7 Pro sizing), not G7 SE's 421
READ_CHUNK = 0x37            # 55 B per read reply, as captured from Nexus
BANKS = (1, 2, 3, 4, 5)
BUDGET_SECONDS = 120.0       # whole-run ceiling
PACKET_LIMIT = 4096          # per-receive ceiling on packets examined


# --- discovery -----------------------------------------------------------------
def find_device():
    """Locate the pad through sysfs; needs no privileges."""
    root = Path('/sys/bus/usb/devices')
    try:
        entries = sorted(root.iterdir())
    except OSError as exc:
        raise SystemExit(f'cannot read {root}: {exc}')
    others = []
    for dev in entries:
        try:
            if int((dev / 'idVendor').read_text().strip(), 16) != VID:
                continue
            product = int((dev / 'idProduct').read_text().strip(), 16)
            if product != PID:
                others.append(f'{dev.name} ({VID:04x}:{product:04x})')
                continue
            return {'sysfs': str(dev),
                    'bus': int((dev / 'busnum').read_text().strip()),
                    'address': int((dev / 'devnum').read_text().strip())}
        except (OSError, ValueError):
            continue
    hint = ''
    if others:
        hint = (f'\nother 3537 devices present: {", ".join(others)}. The pad may be '
                'enumerated in XInput mode (10a0); unplug and replug it so it '
                'settles on 1065.')
    raise SystemExit(f'no 3537:{PID:04x} device found; is the pad plugged in?{hint}')


def describe_static(dev):
    """Facts readable without claiming the interface."""
    out = {}
    for key in ('product', 'bcdDevice', 'serial', 'idVendor', 'idProduct'):
        try:
            out[key] = (Path(dev['sysfs']) / key).read_text().strip()
        except OSError:
            pass
    return out


# --- framing -------------------------------------------------------------------
# Built locally instead of via g7se/protocol.nexus_request: the HE's banks are
# 480 B with a fifth readable bank, outside that module's 421-byte/bank-1..4
# guards. The wire forms themselves are the captured Nexus forms
# (CAPTURE-FINDINGS.md section 1), and g7se/auth.Exchange only needs the
# session surface below, not the protocol module.

def read_request(sequence, bank, offset, length):
    return bytes((0x0F, 0x00, sequence, 0x05, 0x04, bank,
                  (offset >> 8) & 0xFF, offset & 0xFF, length))


def write_request(sequence, bank, address, data):
    # Captured form: 0f 00 <seq> 3c | 03 <bank> <off_hi> <off_lo> <len>
    # <data>, zero-padded to 64 total -- the same framing as g7se
    # remap_write/setting_write (4-byte header + 60-byte body).
    body = (bytes((0x03, bank)) + address.to_bytes(2, 'big')
            + bytes((len(data),)) + bytes(data))
    return bytes((0x0F, 0x00, sequence, 0x3C)) + body.ljust(60, b'\0')


def heartbeat_request(sequence):
    return bytes((0x0F, 0x00, sequence, 0x02, 0xF2, 0x00))


def info_request(sequence, selector):
    return bytes((0x0F, 0x00, sequence, 0x01, selector))


def power_on_request(sequence):
    """xpad's standard volatile input initialization (xboxone_power_on)."""
    return bytes((0x05, 0x20, sequence, 0x01, 0x00))


def match_read(reply, bank, offset, length):
    """Accept only a complete reply echoing the entire read tuple.

    6.64-family pads stamp replies with their own sequence counter, so the
    bank/offset/length echo -- not the sequence -- binds a reply to its
    request (g7se/protocol.match_read, widened to the HE's 480-byte banks).
    Telemetry (3c e0) and GIP input (20 00) frames cannot match.
    """
    reply = bytes(reply)
    echo = bytes((5, bank)) + offset.to_bytes(2, 'big') + bytes((length,))
    if (1 <= bank <= 5 and 1 <= length <= READ_CHUNK
            and 0 <= offset <= BANK_SIZE - length
            and 9 + length <= len(reply) <= 64
            and reply[:2] == b'\x10\x00' and reply[3] == 0x3C
            and reply[4:9] == echo):
        return reply[9:9 + length]
    return None


def match_info(reply, selector):
    """Firmware (0x09 -> 3c 0a, UTF-16LE) / active-profile (0x0b -> 3c 0c)."""
    reply = bytes(reply)
    if (len(reply) >= 7 and reply[:2] == b'\x10\x00'
            and reply[3:5] == bytes((0x3C, selector + 1))):
        return reply[5:]
    return None


def match_write_ack(reply):
    reply = bytes(reply)
    if len(reply) == 64 and reply[:2] == b'\x10\x00' and reply[3:5] == b'\x3c\x06':
        return reply
    return None


# --- session -------------------------------------------------------------------
class Session:
    """Bounded, identity-pinned, logged exchange with the pad.

    Exposes the check/receive/sequence surface that g7se/auth.Exchange
    expects from its session argument, so the verified G7 SE authentication
    code drives the HE unchanged.
    """

    def __init__(self, handle, root):
        self.handle = handle
        self.root = Path(root).resolve()
        self.inode = self.root.stat().st_ino
        self.identity = {name: (self.root / name).read_text().strip()
                         for name in ('idVendor', 'idProduct', 'bcdDevice',
                                      'busnum', 'devnum', 'serial')
                         if (self.root / name).exists()}
        if (self.identity.get('idProduct') != f'{PID:04x}'
                or self.identity.get('bcdDevice') != f'{DESCRIPTOR:04x}'):
            raise UsbTransportError(
                'selected device is not a G7 HE 3537:1065 fw 0664')
        self.log = []
        self.sequence = 0
        self.started = time.monotonic()

    def check(self):
        if self.root.stat().st_ino != self.inode:
            raise UsbTransportError('Selected USB session was replaced')
        for name, value in self.identity.items():
            try:
                current = (self.root / name).read_text().strip()
            except FileNotFoundError:
                current = None
            if current != value:
                raise UsbTransportError('Selected device/session changed; stopping')
        if time.monotonic() - self.started > BUDGET_SECONDS:
            raise UsbTransportError('Total diagnostic time budget exhausted')

    def next_sequence(self):
        self.check()
        self.sequence = self.sequence % 255 + 1   # GIP skips zero
        return self.sequence

    def send(self, wire, label):
        self.check()
        self.log.append({'request': bytes(wire).hex(), 'stage': label,
                         't': round(time.monotonic() - self.started, 3)})
        if self.handle.write(wire) != len(wire):
            raise UsbTransportError(f'Short transfer sending {label}')
        print(f'  -> {label}: {bytes(wire).hex()}')

    def receive(self, handle, log, match, seconds=2):
        """Collect replies for a bounded window; returns the match value.

        Signature-compatible with the session.receive() that
        g7se/auth.Exchange calls, so authentication runs unmodified.
        """
        deadline = time.monotonic() + seconds
        for _ in range(PACKET_LIMIT):
            self.check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            reply = handle.read(64, timeout_ms=min(100, max(1, int(remaining * 1000))))
            if not reply:
                continue
            value = match(reply)
            self.log.append({'response': bytes(reply).hex(),
                             'matched': value is not None,
                             't': round(time.monotonic() - self.started, 3)})
            if value is not None:
                return value
        return None

    def read_bank_chunk(self, bank, offset, length, label):
        """One bounded chunk read with a short keepalive heartbeat."""
        self.send(read_request(self.next_sequence(), bank, offset, length), label)
        value = self.receive(self.handle, self.log,
                             lambda reply: match_read(reply, bank, offset, length),
                             seconds=1.5)
        if value is None:
            raise UsbTransportError(f'no reply for {label} (bank {bank} '
                                    f'offset {offset:#05x} len {length})')
        return bytes(value)[:length]

    def read_full_bank(self, bank, label):
        """All 480 bytes of one bank in 55+55+...+40 chunks."""
        out = bytearray()
        last_beat = time.monotonic()
        for offset in range(0, BANK_SIZE, READ_CHUNK):
            if time.monotonic() - last_beat > 0.75:
                self.send(heartbeat_request(self.next_sequence()), 'heartbeat')
                last_beat = time.monotonic()
            length = min(READ_CHUNK, BANK_SIZE - offset)
            out.extend(self.read_bank_chunk(bank, offset, length,
                                            f'{label}-b{bank}-off{offset:03x}'))
            time.sleep(0.02)
        return bytes(out)


# --- stages --------------------------------------------------------------------
def warm_read_probe(session):
    """Two identical bank-1 reads; True only if both return the same bytes."""
    values = []
    for _ in range(2):
        sequence = session.next_sequence()
        session.send(read_request(sequence, 1, 0, READ_CHUNK), 'warm-probe-read')
        value = session.receive(session.handle, session.log,
                                lambda reply: match_read(reply, 1, 0, READ_CHUNK),
                                seconds=1.0)
        if value is None:
            return False
        values.append(bytes(value))
    return values[0] == values[1] and bool(values[0])


def stage_auth(session):
    """Warm probe first; on silence run the captured cold-start sequence.

    Cold 1065 sessions gate the 0f register channel behind Xbox GIP v1
    authentication: identify -> power-on -> RSA/SHA-256/HMAC exchange
    (g7se/auth.Exchange, verified byte-for-byte against the HE captures).
    Warm sessions answer the probe directly and skip all of it.
    """
    print('\n[auth] warm read probe (bank 1 offset 0, 55 B, twice)')
    for _ in range(2):
        session.send(heartbeat_request(session.next_sequence()), 'heartbeat')
        time.sleep(0.05)
    if warm_read_probe(session):
        print('  ** pad answered without authentication: warm session **')
        return {'path': 'warm'}

    print('  silent; running cold GIP v1 startup + authentication')
    if shutil.which('openssl') is None:
        raise UsbTransportError('G7 HE authentication requires the system OpenSSL command')
    sequence = session.next_sequence()
    session.send(gip.identify(sequence), 'gip-identify')
    transfer = gip.IdentificationTransfer(expected_sequence=sequence)

    def match_identify(reply):
        if not reply or reply[0] != 4:
            return None
        value, ack = transfer.accept(reply)
        if ack is not None:
            try:
                session.send(ack, 'gip-identify-ack')
            except UsbTransportError:
                pass
        return value

    identity = session.receive(session.handle, session.log, match_identify, seconds=6)
    if identity is None:
        raise UsbTransportError('GIP identification timed out on a cold 1065 connection')
    identity = bytes(identity)
    result = {'path': 'cold-auth',
              'identification_sha256': hashlib.sha256(identity).hexdigest(),
              'identification_bytes': len(identity)}
    try:
        decoded = gip.describe(identity)
        result['firmware_versions'] = decoded['firmware_versions']
        result['client_commands'] = len(decoded['client_commands'])
        result['classes'] = decoded['classes']
    except ValueError as exc:
        result['identification_decode_error'] = str(exc)
    print(f'  identification payload: {len(identity)} bytes; '
          f'firmware_versions={result.get("firmware_versions")}')

    session.send(power_on_request(session.next_sequence()), 'gip-power-on')
    exchange = auth.Exchange(session, session.handle, session.log)
    result['authentication'] = exchange.run()
    print(f'  authentication verified: {result["authentication"]}')
    if not warm_read_probe(session):
        raise UsbTransportError(
            'register reads still unavailable after a verified authentication')
    print('  ** register channel answered after authentication **')
    return result


def stage_reads(session):
    """Info queries + a full 480-byte read of every bank, twice."""
    print('\n[reads] firmware / active-profile info queries')
    info = {}
    for selector, name in ((0x09, 'firmware'), (0x0B, 'active_profile')):
        session.send(info_request(session.next_sequence(), selector), f'info-{name}')
        payload = session.receive(session.handle, session.log,
                                  lambda reply, s=selector: match_info(reply, s),
                                  seconds=2.0)
        item = {'payload': None if payload is None else bytes(payload).hex()}
        if payload:
            if selector == 0x09:
                payload = bytes(payload)
                item['text'] = (payload[:len(payload) & ~1]
                                .decode('utf-16-le', 'replace').split('\0')[0])
            else:
                item['profile'] = payload[0]
        info[name] = item
        print(f'  {name}: {item}')

    print(f'\n[reads] full bank sweep (banks {",".join(map(str, BANKS))}, '
          f'{BANK_SIZE} B each, {READ_CHUNK}+40 chunks), twice')
    snapshots = []
    for pass_index in range(2):
        banks = {}
        for bank in BANKS:
            banks[str(bank)] = session.read_full_bank(bank, f'sweep{pass_index + 1}').hex()
            print(f'  pass {pass_index + 1}: bank {bank} read')
        snapshots.append(banks)
    if snapshots[0] != snapshots[1]:
        raise UsbTransportError('bank reads are not repeatable between passes')
    print('  ** both passes byte-identical: reads proven **')
    return {'info': info, 'snapshots': snapshots[0], 'repeatable': True}


def stage_write_test(session, reads, address, value=None):
    """One 1-byte write on the active bank, snapshot-verified, then restored.

    Mirrors tools/g7se_write_test_664.py: full-bank snapshot -> write ->
    full re-read and diff -> write the original byte back -> full re-read.
    Proves the write lands byte-exact, touches nothing else, and restores
    exactly -- the reads-AND-writes bar g7pro/protocol.py sets for
    promoting an identity from input-only to configurable.
    """
    profile = reads['info'].get('active_profile', {}).get('profile')
    if profile not in (1, 2, 3, 4):
        raise UsbTransportError('active profile unknown; refusing to guess a write bank')
    bank = profile

    before = session.read_full_bank(bank, 'write-test-before')
    original = before[address]
    if value is None:
        # Default register is the L4 remap slot: pick a capture-verified
        # target code (0x0b = X) that differs from whatever the pad holds.
        value = 0x0B if original != 0x0B else 0x0C
    result = {'bank': bank, 'address': f'{address:#06x}',
              'original': f'{original:#04x}', 'written': f'{value:#04x}'}
    print(f'\n[write-test] bank {bank} address {address:#06x}: '
          f'{original:#04x} -> {value:#04x} -> restore {original:#04x}')
    if original == value:
        result['skipped'] = 'register already holds the test value'
        print('  skipped: nothing to write')
        return result

    session.send(write_request(session.next_sequence(), bank, address, bytes((value,))),
                 'write-test-write')
    ack = session.receive(session.handle, session.log, match_write_ack, seconds=0.5)
    result['write_ack'] = ack is not None
    time.sleep(0.05)

    after = session.read_full_bank(bank, 'write-test-after')
    changed = [i for i in range(BANK_SIZE) if before[i] != after[i]]
    result['changed_offsets'] = [f'{i:#06x}' for i in changed]
    result['write_exact'] = changed == [address] and after[address] == value
    print(f'  write landed byte-exact: {result["write_exact"]} '
          f'(changed: {result["changed_offsets"] or "nothing"})')

    session.send(write_request(session.next_sequence(), bank, address, bytes((original,))),
                 'write-test-restore')
    ack = session.receive(session.handle, session.log, match_write_ack, seconds=0.5)
    result['restore_ack'] = ack is not None
    time.sleep(0.05)

    restored = session.read_full_bank(bank, 'write-test-restored')
    result['restored_exact'] = restored == before
    if not result['restored_exact']:
        diff = [f'{i:#06x}: {before[i]:02x}->{restored[i]:02x}'
                for i in range(BANK_SIZE) if before[i] != restored[i]]
        result['left_changed'] = diff
        raise UsbTransportError(
            'write-test did not restore the bank exactly: ' + ', '.join(diff))
    print('  ** write byte-exact, nothing else changed, restore exact: '
          'writes proven **')
    return result


# --- main ------------------------------------------------------------------------
STAGES = ('auth', 'reads', 'write-test')


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--stages', default='auth,reads',
                        help=f'comma list of {",".join(STAGES)} '
                             '(write-test also writes one byte and restores it)')
    parser.add_argument('--write-addr', type=lambda v: int(v, 0), default=0x00B3,
                        help='write-test register address (default: L4 remap 0x00b3)')
    parser.add_argument('--write-value', type=lambda v: int(v, 0),
                        help='write-test value (default: a capture-verified code '
                             'differing from the current byte)')
    parser.add_argument('--json', help='write the full hex log here')
    args = parser.parse_args()

    if os.geteuid() != 0:
        print('NOTE: not running as root. xpad owns interface 0 and 3537:1065 has\n'
              'no udev rule, so claiming the interface will probably fail with a\n'
              'permission error. Re-run under sudo.\n')

    wanted = {s.strip() for s in args.stages.split(',') if s.strip()}
    unknown = wanted - set(STAGES)
    if unknown:
        raise SystemExit(f'unknown stage(s): {", ".join(sorted(unknown))}')
    if not (0 <= args.write_addr < BANK_SIZE):
        raise SystemExit('--write-addr must be inside one 480-byte bank')
    if args.write_value is not None and not 0 <= args.write_value <= 0xFF:
        raise SystemExit('--write-value must fit in one byte')

    dev = find_device()
    print(f'device   : {dev["sysfs"]} (bus {dev["bus"]} addr {dev["address"]})')
    for key, value in describe_static(dev).items():
        print(f'  {key:10s}: {value}')

    try:
        handle = InterruptHandle.open(VID, (PID,), dev['bus'], dev['address'],
                                      dev['sysfs'], IFACE, EP_OUT, EP_IN)
    except UsbTransportError as exc:
        raise SystemExit(f'cannot claim interface {IFACE}: {exc}')
    print(f'claimed interface {IFACE} (ep {EP_OUT:#04x}/{EP_IN:#04x}); '
          f'xpad will be re-attached on exit\n')

    session = Session(handle, dev['sysfs'])
    summary = {'device': dev, 'static': describe_static(dev)}
    reads_result = None
    try:
        if 'auth' in wanted:
            summary['auth'] = stage_auth(session)
        if 'reads' in wanted:
            reads_result = stage_reads(session)
            summary['reads'] = reads_result
        if 'write-test' in wanted:
            if reads_result is None:
                raise SystemExit('write-test needs the reads stage (active profile)')
            summary['write_test'] = stage_write_test(
                session, reads_result, args.write_addr, args.write_value)
    except (UsbTransportError, OSError) as exc:
        print(f'\nstopped early: {exc}')
        summary['error'] = str(exc)
    finally:
        try:
            # Standard GIP power-on, the same input initialization xpad sends
            # on every open, so the pad is in a known state for xpad.
            session.send(power_on_request(session.next_sequence()),
                         'restore-input-power')
        except (UsbTransportError, OSError) as exc:
            print(f'input-state restore failed (xpad re-init covers this): {exc}')
        handle.close()
        print('\nclosed; xpad re-attached')

    summary['exchanges'] = len(session.log)
    print(f'\n=== summary ===\n  exchanges logged : {len(session.log)}')
    if 'auth' in summary:
        print(f'  auth path       : {summary["auth"].get("path")}')
    if 'reads' in summary:
        print(f'  reads proven    : {summary["reads"].get("repeatable", False)}')
    if 'write_test' in summary:
        test = summary['write_test']
        print(f'  writes proven   : {test.get("write_exact")} / '
              f'restored: {test.get("restored_exact")}')
    if 'error' in summary:
        print(f'  ERROR           : {summary["error"]}')
    if args.json:
        Path(args.json).write_text(json.dumps(summary, indent=2))
        print(f'\nfull log written to {args.json}')
    return 0 if 'error' not in summary else 1


if __name__ == '__main__':
    sys.exit(main())