"""G7 Pro Save keeps every edit that didn't reach the pad (#88).

The G7 Pro saves through applyConfig's own path. It used to clear the staged
edits before writing, so a refused write lost them silently, and a write that
failed midway was reported as a full success of the writes before it."""
import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtGui import QGuiApplication

import controller_profile as profiles
from bridge import GamesirBridge
from gs_state import state
from vendors.gamesir import control


class G7SaveFailure(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.old_state = dict(state)
        profiles.set_active(profiles.G7_PRO)
        state.update(profile=1, edit_profile=1, selected='test', driving='test',
                     config_claimed=True)
        self.bridge = GamesirBridge()
        for timer in (self.bridge._input_timer, self.bridge._status_timer,
                      self.bridge._light_timer, self.bridge._sensor_timer):
            timer.stop()
        self.bridge.setG7Extra('st_sensitivity', 40)
        self.bridge.setG7Extra('rs_sensitivity', 60)
        self.keys = list(self.bridge._pending)
        self.assertEqual(len(self.keys), 2)
        self.writes = []

    def tearDown(self):
        self.bridge.deleteLater()
        state.clear()
        state.update(self.old_state)
        profiles.set_active(None)

    def apply(self, accept):
        """Save with write_reg answering accept(n) for the n-th write; wait for
        the worker (its signals are queued, so keep processing events)."""
        def write_reg(bank, addr, data, write_style=None, gen=None):
            self.writes.append(addr)
            return accept(len(self.writes))
        with patch.object(control, 'write_reg', side_effect=write_reg), \
             patch.object(self.bridge, '_verify_applied'):
            self.bridge.applyConfig()
            end = time.monotonic() + 3
            while self.bridge._backup_busy and time.monotonic() < end:
                self.app.processEvents()
                time.sleep(0.01)
        self.assertFalse(self.bridge._backup_busy)
        return self.bridge._apply_status

    def test_no_session_refuses_and_keeps_the_edits(self):
        state['config_claimed'] = False
        status = self.apply(lambda n: True)
        self.assertEqual(self.writes, [])
        self.assertIn('Apply refused', status)
        self.assertIn('edits are kept', status)
        self.assertEqual(list(self.bridge._pending), self.keys)

    def test_a_refused_first_write_keeps_everything(self):
        status = self.apply(lambda n: False)
        self.assertEqual(len(self.writes), 1)
        self.assertIn('0 of 2 written', status)
        self.assertEqual(list(self.bridge._pending), self.keys)

    def test_a_failure_midway_keeps_the_rest_and_says_so(self):
        status = self.apply(lambda n: n == 1)
        self.assertIn('1 of 2 written', status)
        self.assertEqual(list(self.bridge._pending), self.keys[1:])

    def test_a_full_save_unstages_everything(self):
        self.apply(lambda n: True)
        self.assertEqual(len(self.writes), 2)
        self.assertEqual(self.bridge._pending, {})

    def test_an_edit_restaged_during_save_stays_staged(self):
        def accept(n):
            if n == 1:      # the user moves the same slider again mid-Save
                self.bridge._pending[self.keys[0]] = dict(
                    self.bridge._pending[self.keys[0]], data=[45])
            return True
        self.apply(accept)
        self.assertEqual(list(self.bridge._pending), self.keys[:1])
        self.assertEqual(self.bridge._pending[self.keys[0]]['data'], [45])


if __name__ == '__main__':
    unittest.main()
