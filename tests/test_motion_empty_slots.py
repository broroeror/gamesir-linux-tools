"""Activation slots holding 0x00 read as empty (#78).

The 8K's activation buttons ignored every click when its three slots held
0x00 rather than 0xff: each slot looked taken, so there was "no room".
"""
import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtGui import QGuiApplication

import controller_profile as profiles
from bridge import GamesirBridge
from gs_state import state
from vendors.gamesir import motion


def section_vals(mp, slot_value):
    """Every read the section needs, with the activation slots set."""
    vals = {a: [0] * n for a, n in motion.read_addrs(mp)}
    for a in mp['act_buttons']:
        vals[a] = [slot_value]
    vals[mp['act_method']] = [0x01]          # Hold
    return vals


class EmptySlots(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.old_state = dict(state)
        profiles.set_active(profiles.G7_8K)
        state.update(profile=1, edit_profile=1, selected='t', driving='t')
        self.bridge = GamesirBridge()
        for timer in (self.bridge._input_timer, self.bridge._status_timer,
                      self.bridge._light_timer, self.bridge._sensor_timer):
            timer.stop()
        self.mp = self.bridge._mp()

    def tearDown(self):
        self.bridge.deleteLater()
        state.clear()
        state.update(self.old_state)
        profiles.set_active(None)

    def test_zero_slots_decode_as_empty(self):
        for raw in (0x00, 0xff):
            sec = motion.decode_section(self.mp, section_vals(self.mp, raw), 0)
            self.assertEqual(sec['act_slots'], [motion.ACT_BTN_EMPTY] * 3)

    def test_a_real_button_code_is_kept(self):
        sec = motion.decode_section(self.mp, section_vals(self.mp, 0x05), 0)
        self.assertEqual(sec['act_slots'], [0x05] * 3)

    def test_clicking_a_button_on_a_zero_slot_pad_stages_it(self):
        self.bridge._m = {n: motion.decode_section(self.mp, section_vals(self.mp, 0x00), 0)
                          for n, _off in motion.sections(self.mp)}
        self.bridge._m_profile = 1
        lb = dict(self.mp.get('buttons', motion.ACT_BUTTONS))['LB']
        self.bridge.setMotionButton('Aim', lb, True)
        self.assertEqual(self.bridge._m['Aim']['act_slots'][0], lb)
        staged = [r for r in self.bridge._pending.values()
                  if r['addr'] == self.mp['act_buttons'][0]]
        self.assertEqual([r['data'] for r in staged], [[lb]])


if __name__ == '__main__':
    unittest.main()
