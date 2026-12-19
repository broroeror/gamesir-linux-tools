"""Export walks the pad through its profiles while the app is running. The pollers
that load each page follow the active profile, so they used to queue reads of their
own during the walk: those wiped values the backup already had, and one left over
when the walk moved on was never answered and held up every read behind it (#99).

No hardware: a fake Cyclone 2 behind the real read queue, answering a profile bank
only while that profile is active, as the real one does."""
import json
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtGui import QGuiApplication

import backup
import controller_profile as profiles
from bridge import GamesirBridge
from gs_state import state
from vendors.gamesir import control


class QueuePad:
    """Answers queued reads one at a time; `dead` addresses never answer."""

    def __init__(self):
        self.profile, self.dead, self.alive = 2, set(), True
        self.thread = threading.Thread(target=self.run, daemon=True)

    def publish(self):
        state['profile'] = state['edit_profile'] = self.profile
        state['profile_seq'] = state.get('profile_seq', 0) + 1

    def send_cmd(self, *args, **_kw):
        if args[:2] == (0x0F, 0x04):
            bank, addr, length = args[2], (args[3] << 8) | args[4], args[5]
            if (bank == 0x20 or bank == self.profile) and (bank, addr) not in self.dead:
                control.store_reg_result(bank, addr, [bank] * length)
        return True

    def set_profile(self, n, gen=None):
        self.profile = n
        self.publish()
        return True

    def run(self):
        while self.alive:
            control.pump_reads()
            time.sleep(0.003)           # a real pad takes a few ms per reply


class BackupPollerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.old = profiles.active()
        profiles.set_active(profiles.CYCLONE)
        self.pad = QueuePad()
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, 'b.json')
        self.patches = [
            patch.dict(state, selected='c', driving='c', connected=True, mode_ok=True, demo=False,
                       controller=profiles.CYCLONE.short, led_slot=0, profile=2, edit_profile=2,
                       profile_seq=1),
            patch.object(control, 'send_cmd', self.pad.send_cmd),
            patch.object(control, 'set_profile', self.pad.set_profile),
            patch.object(backup, 'PROFILE_SETTLE', 0.0),
            patch.object(backup, 'READ_TIMEOUT', 6.0),
        ]
        for p in self.patches:
            p.start()
        control._reset_reads()
        self.bridge = GamesirBridge()
        self.results = []
        self.bridge.backupStatus.connect(lambda ok, msg: self.results.append((ok, msg)))
        self.pad.thread.start()

    def tearDown(self):
        self.pad.alive = False
        self.pad.thread.join()
        self.bridge._light_timer.stop()
        self.bridge._status_timer.stop()
        self.bridge.deleteLater()
        control._reset_reads()
        for p in self.patches:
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

    def export(self, secs=40):
        self.bridge.exportBackup('file://' + self.path)
        self.assertTrue(self.spin(lambda: self.results, secs), 'the export never finished')
        return self.results[0]

    def test_export_finishes_while_the_app_is_running(self):
        self.assertTrue(self.spin(lambda: self.bridge._loaded_profile == 2
                                  and self.bridge._config_loading is None, 5))
        ok, msg = self.export()
        self.assertTrue(ok, msg)
        self.assertEqual(self.pad.profile, 2)

    def test_export_started_before_the_page_finished_loading(self):
        self.spin(lambda: self.bridge._config_loading is not None, 5)
        ok, msg = self.export()
        self.assertTrue(ok, msg)
        # ...and the page's own load still completes afterwards
        self.assertTrue(self.spin(lambda: self.bridge._config and self.bridge._config_loading is None
                                  and self.bridge._macros and not self.bridge._m_loading, 5))

    def test_export_keeps_unsaved_edits(self):
        self.assertTrue(self.spin(lambda: self.bridge._loaded_profile == 2
                                  and self.bridge._config_loading is None, 5))
        self.bridge._pending = {'x': {'kind': 'reg', 'addr': 1, 'data': [1]}}
        ok, msg = self.export()
        self.assertTrue(ok, msg)
        self.spin(lambda: False, 0.4)
        self.assertIn('x', self.bridge._pending)
        self.bridge._pending = {}

    def test_restore_verifies_and_reloads_every_page(self):
        self.assertTrue(self.export()[0])
        self.results.clear()
        with patch.object(control, 'write_reg', lambda *a, **k: True):   # values already match
            self.bridge.importBackup('file://' + self.path)
            self.assertTrue(self.spin(lambda: self.results, 40))
        self.assertTrue(self.results[0][0], self.results[0][1])
        self.assertTrue(self.spin(lambda: self.bridge._loaded_profile == 2 and self.bridge._m_profile == 2
                                  and self.bridge._macro_profile == 2 and not self.bridge._m_loading
                                  and not self.bridge._macro_loading, 5))

    def test_a_silent_pad_fails_soon_and_unblocks_later_reads(self):
        self.pad.dead.add((3, profiles.CYCLONE.REMAP_SLOTS[0][1]))
        with patch.object(backup, 'READ_STALL', 0.5):
            ok, msg = self.export()
        self.assertFalse(ok)
        self.assertIn('stopped answering', msg)
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(self.pad.profile, 2)
        self.assertTrue(self.spin(control.reads_idle, 5), 'a dead read still blocks the queue')


    def test_pad_lost_as_the_export_ends_does_not_lock_the_app(self):
        # the last switch back waits for the pad; unplugged there, the reader
        # drops the active profile and the snapshot can no longer be built
        with open(self.path, 'w') as f:
            f.write('old backup')
        with patch.object(backup, "_build", side_effect=KeyError((1, 551))):
            ok, _msg = self.export()
        self.assertFalse(ok)
        self.assertFalse(self.bridge._walking)
        self.assertFalse(self.bridge._backup_busy)
        with open(self.path) as f:
            self.assertEqual(f.read(), 'old backup')    # not emptied by the failure

    def test_restore_stops_waiting_when_the_pad_reconnects(self):
        self.assertTrue(self.export()[0])
        self.results.clear()
        gen = [control.generation()]
        self.pad.dead.add((1, profiles.CYCLONE.REMAP_SLOTS[0][1]))   # bank 1 never completes
        with patch.object(control, 'write_reg', lambda *a, **k: True), \
                patch.object(control, 'generation', lambda: gen[0]), \
                patch.object(backup, 'READ_TIMEOUT', 60.0):
            self.bridge.importBackup('file://' + self.path)
            self.spin(lambda: False, 1)
            self.assertFalse(self.results)
            gen[0] += 1                                  # rebound: a new session
            self.assertTrue(self.spin(lambda: self.results, 10), 'still waiting on the old session')
        self.assertFalse(self.results[0][0])
        self.assertFalse(self.bridge._walking)


if __name__ == '__main__':
    unittest.main()
