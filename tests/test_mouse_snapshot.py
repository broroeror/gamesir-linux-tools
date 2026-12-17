"""Whole-mouse backup/restore (#98) against a fake G502 X with a profile list
sector: a restore must be byte-exact, and a failed or refused one must leave the
mouse as it was."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QSettings, QUrl
from PySide6.QtGui import QGuiApplication

import mouse_bridge
from vendors.logitech import offline_checks as oc, pctoggles

snapshot = mouse_bridge.snapshot
config = snapshot.config
BLANK = b'\xff' * oc.SIZE
TOGGLES = {'0x73': {'profile': 1, 'button': 5, 'steps': [{'t': 'text', 'text': 'hi'}], 'speed': 1.0}}
_SETTINGS_DIR = tempfile.TemporaryDirectory()


class FakeMouse(oc.FakeMouse):
    """oc.FakeMouse plus the profile list, the active profile and a write log."""

    def __init__(self):
        super().__init__()
        self.s[0] = bytearray(config._directory_bytes(oc.HEADERS, oc.SIZE))
        self.active, self.writes, self.reloads = 1, [], 0
        self.refuse = {}                       # sector: how many writes to drop

    def __enter__(self): return self
    def __exit__(self, *exc): return False
    def get_feature_index(self, feature): return 1
    def _mem_read16(self, idx, sector, offset): return bytes(self.s[sector][offset:offset + 16])
    def onboard_info(self): return dict(oc.INFO, macro_format=1, profile_format=10,
                                        memory_model_id=1, has_gshift=True)
    def battery(self): return None
    def dpi_range(self, sensor=0): return None
    def current_profile(self): return self.active

    def profile_headers(self):
        return [(s, self.s[0][i * 4 + 2]) for i, s in enumerate(snapshot._listed(self.s[0]))]

    def set_current_profile(self, sector):
        self.active = sector
        return sector

    def reload_profile(self, sector):
        self.reloads += 1
        return True

    def _put(self, sector, data):
        self.writes.append(sector)
        if self.refuse.get(sector, 0):
            self.refuse[sector] -= 1
        else:
            self.s[sector] = bytearray(data)

    write_sector = _put
    write_full_sector_no_crc = _put

    def memory(self):
        return {s: bytes(self.s[s]) for s in range(oc.NSEC)}


def set_up_mouse():
    """A mouse with a name, a macro on profile 2 and profile 4 switched off."""
    dev = FakeMouse()
    ok, msg = config.apply_edits(dev, oc.INFO, oc.HEADERS, 2, macro_changes={3: oc.macro('alpha')})
    assert ok, msg
    assert config.rename_profile(dev, oc.INFO, oc.HEADERS, 3, 'Work')[0]
    dev.s[0] = bytearray(config._directory_bytes([(s, s != 4) for s in range(1, 6)], oc.SIZE))
    dev.active, dev.writes = 2, []
    return dev


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.file = self.dir / 'mine.json'
        self.safety = self.dir / 'mouse-backups'
        for remap in {snapshot.remap, config.remap}:
            for name, value in (('BACKUP_DIR', str(self.safety)),
                                ('backup_all', lambda *a, **k: str(self.dir / 'b.txt'))):
                p = patch.object(remap, name, value); p.start(); self.addCleanup(p.stop)


class Snapshot(Base):
    def setUp(self):
        super().setUp()
        self.src = set_up_mouse()
        snapshot.export(self.src, oc.INFO, TOGGLES, str(self.file))
        self.want = self.src.memory()

    def restore(self, dev):
        return snapshot.restore(dev, oc.INFO, snapshot.load(str(self.file)), {})

    def test_export_only_reads(self):
        self.assertEqual(self.src.writes, [])

    def test_restore_is_byte_exact_onto_a_different_mouse(self):
        dev = FakeMouse()
        for i in range(9):                     # its own macros must not survive
            config.apply_edits(dev, oc.INFO, oc.HEADERS, 1, macro_changes={i: oc.macro(f'other {i}')})
        before = dev.memory()
        dev.writes = []
        ok, msg = self.restore(dev)
        self.assertTrue(ok, msg)
        self.assertEqual(dev.memory(), self.want)
        self.assertEqual(dev.active, 2)
        # macros first, then the profiles pointing at them, then the list, then erasing
        kinds = [2 if s == 0 else 1 if s <= oc.NPROF else 3 if self.want[s] == BLANK else 0
                 for s in dev.writes]
        self.assertEqual(kinds, sorted(kinds))
        self.assertEqual(set(kinds), {0, 1, 2, 3})
        # the safety copy holds the mouse as it was
        saved, = self.safety.iterdir()
        self.assertEqual(snapshot.image(snapshot.load(str(saved)), oc.INFO), before)

    def test_restoring_the_same_setup_writes_nothing(self):
        ok, msg = self.restore(self.src)
        self.assertTrue(ok, msg)
        self.assertEqual(self.src.writes, [])
        self.assertFalse(self.safety.exists())

    def test_restore_onto_a_mouse_with_factory_profiles(self):
        dev = FakeMouse()
        for s in range(oc.NSEC):
            dev.s[s] = bytearray(BLANK)
        ok, msg = self.restore(dev)
        self.assertTrue(ok, msg)
        self.assertEqual(dev.memory(), self.want)

    def test_a_macro_sector_that_misses_once_is_erased_and_retried(self):
        dev = FakeMouse()
        macro = next(s for s in range(oc.NPROF + 1, oc.NSEC) if self.want[s] != BLANK)
        dev.refuse = {macro: 1}
        ok, msg = self.restore(dev)
        self.assertTrue(ok, msg)
        self.assertEqual(dev.memory(), self.want)

    def test_a_failed_write_puts_everything_back(self):
        dev = FakeMouse()
        before = dev.memory()
        dev.refuse = {0: 2}                    # the profile list won't take
        ok, msg = self.restore(dev)
        self.assertFalse(ok)
        self.assertIn('previous settings were put back', msg)
        self.assertEqual(dev.memory(), before)

    def test_it_only_claims_a_rollback_it_confirmed(self):
        dev = FakeMouse()
        real = dev.read_sector
        dev.refuse = {0: 2}
        # once the list write fails, profile 3 can't be read any more
        def read(sector, size):
            if sector == 3 and dev.writes.count(0) >= 2:
                raise OSError('gone')
            return real(sector, size)
        dev.read_sector = read
        ok, msg = self.restore(dev)
        self.assertFalse(ok)
        self.assertIn("couldn't be confirmed", msg)
        self.assertIn('g502x_full_', msg)

    def test_refused_files_never_touch_the_mouse(self):
        good = json.loads(self.file.read_text())
        def resign(d):
            d['sha256'] = snapshot._checksum(d['sectors'], d['active_profile'], d['toggles'])
        def edited(d): d['sectors']['0001'] = d['sectors']['0002']
        def newer(d): d['version'] = 99
        def other(d): d['format'] = 'something'
        def layout(d): d['sector_count'] = 32
        def short(d): d['sectors']['0001'] = 'ff00'; resign(d)
        def bad_crc(d): d['sectors']['0001'] = '00' * 253 + '1234'; resign(d)
        def no_list(d): del d['sectors']['0000']; resign(d)
        def outside(d): d['sectors']['0100'] = d['sectors']['0001']; resign(d)
        for damage in (edited, newer, other, layout, short, bad_crc, no_list, outside):
            with self.subTest(damage.__name__):
                d = json.loads(json.dumps(good)); damage(d)
                self.file.write_text(json.dumps(d))
                dev = FakeMouse()
                with self.assertRaises(snapshot.SnapshotError):
                    self.restore(dev)
                self.assertEqual(dev.writes, [])
        for text in ('', '[]', '{"format": "deadband-g502x", "version": 1}'):
            self.file.write_text(text)
            with self.assertRaises(snapshot.SnapshotError):
                snapshot.load(str(self.file))

    def test_factory_mouse_has_nothing_to_export(self):
        dev = FakeMouse(); dev.s[0] = bytearray(BLANK)
        out = self.dir / 'none.json'
        with self.assertRaises(snapshot.SnapshotError):
            snapshot.export(dev, oc.INFO, {}, str(out))
        self.assertFalse(out.exists())


class Bridge(Base):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        super().setUp()
        old = (QCoreApplication.organizationName(), QCoreApplication.applicationName())
        self.addCleanup(lambda: (QCoreApplication.setOrganizationName(old[0]),
                                 QCoreApplication.setApplicationName(old[1])))
        QCoreApplication.setOrganizationName('deadband-test')
        QCoreApplication.setApplicationName('mouse-snapshot-test')
        QSettings.setPath(QSettings.Format.NativeFormat, QSettings.Scope.UserScope, _SETTINGS_DIR.name)
        QSettings().clear()
        self.dev = set_up_mouse()
        p = patch.object(mouse_bridge.hidpp, 'find_device', side_effect=lambda *a, **k: self.dev)
        p.start(); self.addCleanup(p.stop)
        self.m = mouse_bridge.MouseBridge()
        for t in self.m.findChildren(mouse_bridge.QTimer):
            t.stop()
        self.results = []
        self.m.backupStatus.connect(lambda ok, msg: self.results.append((ok, msg)))

    def run_to_end(self, slot):
        # a read started at construction may still hold _busy
        self.wait(lambda: not self.m._busy)
        n = len(self.results)
        slot(QUrl.fromLocalFile(str(self.file)).toString())
        self.wait(lambda: len(self.results) > n)
        self.wait(lambda: not self.m._busy)
        return self.results[-1]

    def wait(self, cond):
        end = time.monotonic() + 5
        while not cond() and time.monotonic() < end:
            self.app.processEvents(); time.sleep(0.01)
        self.assertTrue(cond(), 'timed out')

    def test_round_trip_brings_toggles_back_and_drops_staged_edits(self):
        pctoggles.save(pctoggles.parse(TOGGLES))
        ok, msg = self.run_to_end(self.m.exportBackup)
        self.assertTrue(ok, msg)
        want = self.dev.memory()
        self.dev = FakeMouse()
        pctoggles.save({})
        self.m._pending = {2: 'staged'}
        ok, msg = self.run_to_end(self.m.importBackup)
        self.assertTrue(ok, msg)
        self.assertEqual(self.dev.memory(), want)
        self.assertEqual(pctoggles.dump(pctoggles.load()), TOGGLES)
        self.assertEqual(self.m._pending, {})

    def test_a_refused_restore_keeps_toggles_and_staged_edits(self):
        pctoggles.save(pctoggles.parse(TOGGLES))
        self.file.write_text('{}')
        self.wait(lambda: not self.m._busy)
        self.m._pending = {2: 'staged'}
        ok, _msg = self.run_to_end(self.m.importBackup)
        self.assertFalse(ok)
        self.assertEqual(pctoggles.dump(pctoggles.load()), TOGGLES)
        self.assertEqual(self.m._pending, {2: 'staged'})


if __name__ == '__main__':
    unittest.main()
