"""Whole-mouse backup and restore for the G502 X: one JSON file (#98).

A snapshot is every onboard sector as raw bytes (the profile list, the profiles
and all macro memory), the active profile, and the Toggle macros Deadband keeps
in its own settings, so it covers everything the app can set. It is checked
against the mouse's memory layout and its own checksum before anything is written.

Restore order: macros, then the profiles that point at them, then the profile
list, then erasing macro sectors the snapshot has empty. Every write is read back;
a failure puts every sector already written back as it was.
"""
import hashlib
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config       # noqa: E402
import hidpp        # noqa: E402
import onboard      # noqa: E402
import remap        # noqa: E402

FORMAT = 'deadband-g502x'
VERSION = 1
LAYOUT = ('sector_size', 'sector_count', 'profile_count')


class SnapshotError(Exception):
    """Nothing was changed; the message says why."""


def _crc_ok(raw):
    return onboard.crc16_ccitt(raw[:-2]) == int.from_bytes(raw[-2:], 'big')


def _same(current, wanted):
    # write_sector() skips a CRC-only difference, so it isn't one here either
    return current == wanted or (_crc_ok(wanted) and current[:-2] == wanted[:-2])


def _checksum(sectors, active, toggles):
    body = json.dumps([sectors, active, toggles], sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(body.encode()).hexdigest()


def _listed(directory):
    """The profile sectors a raw directory sector lists."""
    out = []
    for i in range(0, len(directory) - 5, 4):
        sector = (directory[i] << 8) | directory[i + 1]
        if sector == 0xFFFF:
            break
        out.append(sector)
    return out


def capture(dev, info, toggles):
    """The mouse's current state as a snapshot dict. Reads only."""
    size = info['sector_size']
    sectors = {}
    for s in range(info['sector_count']):
        raw = dev.read_sector(s, size)
        if len(raw) != size:
            raise SnapshotError(f'sector {s} could not be read whole')
        if raw != b'\xff' * size:            # erased sectors are simply left out
            sectors[f'{s:04x}'] = raw.hex()
    active = dev.current_profile()
    return {'format': FORMAT, 'version': VERSION, 'device': 'Logitech G502 X',
            'created': datetime.now().isoformat(timespec='seconds'),
            **{k: info[k] for k in LAYOUT},
            'active_profile': active, 'sectors': sectors, 'toggles': toggles,
            'sha256': _checksum(sectors, active, toggles)}


def save(data, path):
    tmp = f'{path}.part'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, indent=1)
    os.replace(tmp, path)


def export(dev, info, toggles, path):
    if config.factory_only(dev):
        raise SnapshotError('this mouse still runs its factory profiles, so there is '
                            'nothing of yours to back up yet')
    data = capture(dev, info, toggles)
    for s in _listed(bytes.fromhex(data['sectors']['0000'])):
        raw = bytes.fromhex(data['sectors'].get(f'{s:04x}', ''))
        if not raw or not _crc_ok(raw):
            raise SnapshotError(f'profile {s} did not read back cleanly; try again')
    save(data, path)
    return data


def load(path):
    """Parse a backup file; SnapshotError when it isn't a whole one of ours."""
    try:
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        raise SnapshotError(f'could not read that file ({e})') from e
    if not isinstance(data, dict) or data.get('format') != FORMAT:
        raise SnapshotError('that file is not a G502 X backup made by Deadband')
    if data.get('version') != VERSION:
        raise SnapshotError('that backup was made by a newer Deadband; update first')
    try:
        ok = data['sha256'] == _checksum(data['sectors'], data['active_profile'], data['toggles'])
    except (KeyError, TypeError, ValueError):
        ok = False
    if not ok:
        raise SnapshotError('that backup is damaged or was edited, so it was not used')
    return data


def image(data, info):
    """{sector: bytes} for every sector of the mouse, checked against its layout."""
    for key in LAYOUT:
        if data.get(key) != info[key]:
            raise SnapshotError("that backup's memory layout doesn't match this mouse")
    size, count = info['sector_size'], info['sector_count']
    img = {s: b'\xff' * size for s in range(count)}
    try:
        for name, text in data['sectors'].items():
            sector, raw = int(name, 16), bytes.fromhex(text)
            if sector not in img or len(raw) != size:
                raise ValueError(name)
            img[sector] = raw
    except (AttributeError, TypeError, ValueError) as e:
        raise SnapshotError(f'that backup has an unusable sector ({e})') from e
    listed = _listed(img[hidpp.RAM_DIRECTORY])
    if not listed or any(not 1 <= s <= info['profile_count'] for s in listed):
        raise SnapshotError('that backup has no usable profile list')
    for s in listed:
        if not _crc_ok(img[s]):
            raise SnapshotError(f'profile {s} in that backup is not valid')
        ok, why = config._plausible_profile(onboard.OnboardProfile.decode(img[s], sector=s))
        if not ok:
            raise SnapshotError(f'profile {s} in that backup is not valid ({why})')
    return img


def _write(dev, sector, raw, size):
    """Write one whole sector and read it back. True when it landed."""
    for attempt in (1, 2):
        if _crc_ok(raw):
            dev.write_sector(sector, raw)
        else:                                # macro memory carries no CRC
            dev.write_full_sector_no_crc(sector, raw)
        if _same(dev.read_sector(sector, size), raw):
            return True
        if attempt == 1 and not _crc_ok(raw):
            dev.write_full_sector_no_crc(sector, b'\xff' * size)     # erase, then once more
    return False


def restore(dev, info, data, toggles):
    """Make the mouse match snapshot `data`. `toggles` are the current Toggle
    macros, for the safety copy. Returns (ok, message)."""
    size = info['sector_size']
    img = image(data, info)
    before = {s: dev.read_sector(s, size) for s in img}
    first_macro = info['profile_count'] + 1
    blank = b'\xff' * size
    changed = [s for s in img if not _same(before[s], img[s])]
    macros = [s for s in changed if s >= first_macro and img[s] != blank]
    profiles = [s for s in changed if 1 <= s < first_macro]
    directory = [s for s in changed if s == hidpp.RAM_DIRECTORY]
    erase = [s for s in changed if s >= first_macro and img[s] == blank]
    note = ''
    if changed:
        try:
            os.makedirs(remap.BACKUP_DIR, exist_ok=True)
            path = os.path.join(remap.BACKUP_DIR,
                                f'g502x_full_{datetime.now():%Y%m%d-%H%M%S}.json')
            save(capture(dev, info, toggles), path)
        except (OSError, SnapshotError) as e:
            return False, f'could not save the safety backup ({e}); nothing was changed'
        note = f' (the previous setup is saved as {os.path.basename(path)})'
        done = []
        for s in macros + profiles + directory + erase:
            done.append(s)
            why = 'did not read back correctly'
            try:
                ok = _write(dev, s, img[s], size)
            except Exception as e:
                ok, why = False, f'could not be written ({e})'
            if not ok:
                return False, f'sector {s} {why}. ' + _put_back(dev, done, before, size, path)
    return True, 'mouse restored from the backup' + note + _activate(dev, data, img)


def _put_back(dev, done, before, size, path):
    failed = []
    for s in reversed(done):
        try:
            if not _same(dev.read_sector(s, size), before[s]) and not _write(dev, s, before[s], size):
                failed.append(s)
        except Exception:
            failed.append(s)
    if failed:
        return ("Putting the previous settings back couldn't be confirmed; restore "
                f'{os.path.basename(path)} from {os.path.dirname(path)}')
    return 'Your previous settings were put back'


def _activate(dev, data, img):
    """Select the snapshot's profile and make the mouse reload it: it only reads
    a profile from memory when that profile is selected."""
    want = data['active_profile']
    if want not in _listed(img[hidpp.RAM_DIRECTORY]):
        return ''
    try:
        if dev.current_profile() != want:
            ok = dev.set_current_profile(want) == want
        else:
            ok = dev.reload_profile(want)
    except Exception:
        ok = False
    return '' if ok else '. Switch profile once on the mouse to start using it'
