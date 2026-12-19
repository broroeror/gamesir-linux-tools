"""On the 8K the pad leaves USB for about a second when its poll rate changes,
so also on a switch between profiles with different rates -- and it confirms the
switch BEFORE it goes (measured 2026-12-19: confirmed at 0.05-0.17 s, gone at
0.5 s, back at 1.8 s in a new session). Export, restore and reset all used to
stop there. They now wait for the same pad and go on (control.PadWalk).

No hardware: a fake 8K behind the real read queue, with the timings shortened."""
import gc
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import shiboken6
from PySide6.QtGui import QGuiApplication

import backup
import controller_profile as profiles
from bridge import GamesirBridge
from gs_state import state
from vendors.gamesir import control

P8K = profiles.G7_8K
RATE = P8K.POLL_RATE


class Fake8K:
    """Banks answer only while active. A new poll rate takes it off USB."""

    def __init__(self):
        self.profile, self.on, self.alive = 2, True, True
        self.returns = 'awake'              # or 'docked' (back, but silent), 'never'
        self.drop_at, self.drops = None, 0
        self.mem = {(b, RATE): 2 for b in (2, 3, 4)}
        self.mem[(1, RATE)] = 5
        self.rate = 2
        self.misplaced = []                 # writes to a bank that wasn't active
        self.thread = threading.Thread(target=self.run, daemon=True)

    def answer_profile(self):
        state['profile'] = state['edit_profile'] = self.profile
        state['profile_seq'] = state.get('profile_seq', 0) + 1

    def use_rate(self, rate):
        if rate != self.rate:
            self.rate, self.drop_at = rate, time.monotonic() + 0.1

    def send_cmd(self, *args, gen=None, **_kw):
        if not self.on or (gen is not None and gen != control.generation()):
            return False
        if args[:2] == (0x0F, 0x04):
            bank, addr, length = args[2], (args[3] << 8) | args[4], args[5]
            if self.returns != 'docked' or not self.drops:
                if bank == 0x20 or bank == self.profile:
                    control.store_reg_result(bank, addr, [self.mem.get((bank, addr + i), 1)
                                                          for i in range(length)])
        return True

    def set_profile(self, n, gen=None):
        if not self.send_cmd(gen=gen):
            return False
        control._switch_target, control._switch_sent_seq = n, state.get('profile_seq', 0)
        if not (self.returns == 'docked' and self.drops):
            self.profile = n
            self.answer_profile()
            self.use_rate(self.mem[(n, RATE)])
        return True

    def write_reg(self, bank, addr, data, write_style=None, gen=None):
        if not self.send_cmd(gen=gen):
            return False
        if bank != 0x20 and bank != self.profile:
            self.misplaced.append((bank, addr))
            return True
        self.mem.update({(bank, addr + i): v for i, v in enumerate(data)})
        if bank == self.profile and addr == RATE:
            self.use_rate(data[0])
        return True

    def run(self):
        while self.alive:
            if self.drop_at and time.monotonic() >= self.drop_at:
                self.drop_at, self.on = None, False
                self.drops += 1
                control.clear_device()
                state.update(driving=None, selected=None, connected=False, controller=None)
                profiles.set_active(None)
                time.sleep(0.2)
                if self.returns == 'never':
                    continue
                profiles.set_active(P8K)
                state.update(selected='c', connected=True, controller=P8K.short)
                self.on = True
                control.set_device(object())
                state['driving'] = 'c'
                time.sleep(0.05)
                if self.returns == 'awake':
                    self.answer_profile()
            if self.on:
                control.pump_reads()
            time.sleep(0.001)


class WalkReconnectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.old = profiles.active()
        profiles.set_active(P8K)
        self.pad = Fake8K()
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, 'b.json')
        self.patches = [
            patch.dict(state, selected='c', driving='c', connected=True, mode_ok=True, demo=False,
                       controller=P8K.short, profile=2, edit_profile=2, profile_seq=1,
                       controllers=[{'id': 'c', 'name': '8K', 'live': True, 'docked': False}]),
            patch.object(control, '_device', object()),
            patch.object(control, '_switch_sent_seq', None),
            patch.object(control, '_switch_target', None),
            patch.object(control, 'send_cmd', self.pad.send_cmd),
            patch.object(control, 'set_profile', self.pad.set_profile),
            patch.object(control, 'write_reg', self.pad.write_reg),
            patch.object(control.PadWalk, 'DROP_WINDOW', 0.2),
            patch.object(control.PadWalk, 'REJOIN_TIMEOUT', 1.5),
            patch.object(backup, 'PROFILE_SETTLE', 0.0),
            patch.object(backup, 'PROFILE_CONFIRM', 0.2),
            patch.object(backup, 'READ_STALL', 2.0),
        ]
        for p in self.patches:
            p.start()
        # bridges other test files left running would reload their pages on each
        # reconnect, through the same read queue (the app has only one)
        for old in gc.get_objects():
            if isinstance(old, GamesirBridge) and shiboken6.isValid(old):
                old._light_timer.stop()
                old._status_timer.stop()
        control._reset_reads()
        self.bridge = GamesirBridge()
        self.results = []
        self.bridge.backupStatus.connect(lambda ok, msg: self.results.append((ok, msg)))
        self.pad.thread.start()
        self.assertTrue(self.spin(self.loaded, 10))

    def tearDown(self):
        self.pad.alive = False
        self.pad.thread.join()
        self.bridge._light_timer.stop()
        self.bridge._status_timer.stop()
        self.bridge.deleteLater()
        control._reset_reads()
        for p in reversed(self.patches):
            p.stop()
        profiles.set_active(self.old)
        self.tmp.cleanup()

    def spin(self, cond, secs):
        end = time.monotonic() + secs
        while time.monotonic() < end:
            self.app.processEvents()
            if cond():
                return True
            time.sleep(0.002)
        return False

    def loaded(self):
        return (self.bridge._loaded_profile == state.get('profile') and self.bridge._config
                and self.bridge._config_loading is None and self.bridge._l8_loaded)

    def walk(self, start, secs=40):
        self.results.clear()
        start()
        self.assertTrue(self.spin(lambda: self.results, secs), 'the walk never finished')
        self.assertFalse(self.bridge._walking or self.bridge._backup_busy)
        return self.results[0]

    def export(self):
        return self.walk(lambda: self.bridge.exportBackup('file://' + self.path))

    def test_export_reads_every_profile_through_the_reconnects(self):
        marker = P8K.VIB_L
        for b in (1, 2, 3, 4):
            self.pad.mem[(b, marker)] = 10 + b
        ok, msg = self.export()
        self.assertTrue(ok, msg)
        self.assertEqual(self.pad.drops, 2)             # 2 -> 1 and 1 -> 2
        self.assertEqual(self.pad.profile, 2)
        with open(self.path) as f:
            got = {(b, int(e['addr'], 16)): e['bytes'][0]
                   for b, fields in json.load(f)['profiles'].items() for e in fields.values()}
        self.assertEqual([got[(str(b), marker)] for b in (1, 2, 3, 4)], [11, 12, 13, 14])
        self.assertEqual([got[(str(b), RATE)] for b in (1, 2, 3, 4)], [5, 2, 2, 2])

    def test_export_keeps_unsaved_edits_and_the_pages(self):
        self.bridge._pending = {'x': {'kind': 'reg', 'addr': 1, 'data': [1]}}
        config = dict(self.bridge._config)
        ok, msg = self.export()
        self.assertTrue(ok, msg)
        self.spin(lambda: False, 0.5)
        self.assertIn('x', self.bridge._pending)
        self.assertEqual(self.bridge._config, config)
        self.assertEqual(self.bridge._config_generation, control.generation())

    def test_restore_writes_every_profile_through_the_reconnects(self):
        marker = P8K.VIB_L
        for b in (1, 2, 3, 4):
            self.pad.mem[(b, marker)] = 10 + b
        self.assertTrue(self.export()[0])
        want = {k: self.pad.mem[k] for b in (1, 2, 3, 4) for k in ((b, marker), (b, RATE))}
        for b in (1, 2, 3, 4):
            self.pad.mem[(b, marker)] = 99
            self.pad.mem[(b, RATE)] = 2                 # so restoring bank 1 changes it
        ok, msg = self.walk(lambda: self.bridge.importBackup('file://' + self.path))
        self.assertTrue(ok, msg)
        self.assertEqual({k: self.pad.mem[k] for k in want}, want)
        self.assertEqual((self.pad.misplaced, self.pad.profile), ([], 2))
        self.assertTrue(self.spin(self.loaded, 10))

    def test_reset_all_goes_past_the_first_profile(self):
        for b in (1, 2, 3, 4):
            self.pad.mem[(b, P8K.VIB_L)] = 99
        ok, msg = self.walk(self.bridge.resetAllProfiles)
        self.assertTrue(ok, msg)
        self.assertNotIn(99, [self.pad.mem[(b, P8K.VIB_L)] for b in (1, 2, 3, 4)])
        self.assertEqual(len({self.pad.mem[(b, RATE)] for b in (1, 2, 3, 4)}), 1)
        self.assertEqual((self.pad.misplaced, self.pad.profile), ([], 2))

    def test_an_export_failing_after_a_reconnect_reloads_the_pages(self):
        # or they'd keep the old session's values and edits, for whatever pad is
        # on that port now
        self.bridge._pending = {'x': {'kind': 'reg', 'addr': 1, 'data': [1]}}
        ok, _msg = self.walk(lambda: self.bridge.exportBackup('file:///nonexistent/b.json'))
        self.assertFalse(ok)
        self.assertTrue(self.spin(lambda: not self.bridge._pending and self.loaded(), 10))
        self.assertEqual(self.bridge._config_generation, control.generation())

    def test_an_on_pad_switch_right_after_ours_is_noticed(self):
        walk = control.PadWalk()
        threading.Timer(0.05, lambda: (setattr(self.pad, 'profile', 4),
                                       self.pad.answer_profile())).start()
        self.assertFalse(walk.switch(3, confirm=0.2, settle=0))

    def test_a_pad_that_stays_away_or_comes_back_docked_ends_the_walk(self):
        self.assertTrue(self.export()[0])
        before = dict(self.pad.mem)
        for how in ('never', 'docked'):
            with self.subTest(how):
                if how == 'docked':             # put it back on the desk first
                    self.pad.returns = 'awake'
                    self.pad.profile = 2
                    self.pad.rate = 2
                    self.pad.drops = 0
                    self.pad.on = True
                    profiles.set_active(P8K)
                    control.set_device(object())
                    state.update(driving='c', selected='c', connected=True, controller=P8K.short)
                    self.pad.answer_profile()
                    self.assertTrue(self.spin(self.loaded, 10))
                self.pad.drops = 0
                self.pad.returns = how
                t = time.monotonic()
                ok, _msg = self.walk(lambda: self.bridge.importBackup('file://' + self.path))
                self.assertFalse(ok)
                self.assertLess(time.monotonic() - t, 8)
                self.assertEqual(self.pad.mem, before)
                self.assertFalse([r for r in control._read_q if r[0] == 0x20 and how == 'never'])


if __name__ == '__main__':
    unittest.main()
