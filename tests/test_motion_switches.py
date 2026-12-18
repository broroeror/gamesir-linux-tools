"""The 8K's motion on/off switches (#78).

Each group of motion settings (deadzone, response curve, output) has a switch
byte in front of it, and the pad ignores the group while it is 0. A G7 Pro 8K
PC with the output switch off drove the left stick whatever Output said, so a
saved change to a group also turns its switch on, as GameSir's own app does.
"""
import copy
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

# Aim blocks (41 bytes from act_method), read with `deadband --doctor --probe`.
# #78's unit: output set to Right Stick (byte 33) but both curve and output
# switches (bytes 14 and 27) off.
SWITCHES_OFF = bytes.fromhex(
    '03 13 ff 00 01 01 00 00 03 e8 00 00 03 e8 00 00 64 12 13 41 43 80 80 be bc ed '
    'ec 00 00 00 00 32 32 02 00 00 00 00 00 00 00')
# A working Nioh edition (10c7), profile 1.
SWITCHES_ON = bytes.fromhex(
    '00 ff ff ff 02 01 00 00 03 e8 00 00 03 e8 01 00 64 00 00 40 40 80 80 bf bf ff '
    'ff 01 00 00 00 48 32 01 00 00 00 00 00 00 42')


def decoded(mp, aim, tilt=SWITCHES_ON):
    blob = {}
    base = mp['act_method']
    for name, off in motion.sections(mp):
        for i, b in enumerate(aim if name == 'Aim' else tilt):
            blob[base + off + i] = b
    vals = {a: [blob.get(a + i, 0) for i in range(n)] for a, n in motion.read_addrs(mp)}
    return {n: motion.decode_section(mp, vals, off) for n, off in motion.sections(mp)}


class SwitchLayout(unittest.TestCase):
    def test_switches_bound_their_groups(self):
        mp = profiles.G7_8K.motion
        self.assertEqual(motion.switch_for(mp, mp['output']), ('map_en', 0x03f7))
        self.assertEqual(motion.switch_for(mp, mp['sens']), ('map_en', 0x03f7))
        self.assertEqual(motion.switch_for(mp, mp['curve']), ('curve_en', 0x03ea))
        self.assertEqual(motion.switch_for(mp, mp['dz_max']), ('dz_en', 0x03e1))
        self.assertIsNone(motion.switch_for(mp, mp['act_method']))
        self.assertIsNone(motion.switch_for(mp, 0x03f7))         # a switch itself
        self.assertIsNone(motion.switch_for(mp, mp['block_end']))
        for _label, a in mp['inverts']:
            self.assertEqual(motion.switch_for(mp, a)[0], 'map_en')

    def test_tarantula_switches_move_with_its_block(self):
        tar, k8 = profiles.TARANTULA_PRO_8K.motion, profiles.G7_8K.motion
        shift = tar['act_method'] - k8['act_method']
        self.assertEqual(tar['switches'],
                         tuple((n, a + shift) for n, a in k8['switches']))
        self.assertEqual(tar['block_end'], k8['block_end'] + shift)

    def test_decode_reads_the_switches(self):
        mp = profiles.G7_8K.motion
        off = decoded(mp, SWITCHES_OFF)['Aim']
        on = decoded(mp, SWITCHES_ON)['Aim']
        self.assertEqual(off['switches'], {'dz_en': 1, 'curve_en': 0, 'map_en': 0})
        self.assertEqual(on['switches'], {'dz_en': 1, 'curve_en': 1, 'map_en': 1})
        # Right Stick (code 2), ignored while map_en = 0
        self.assertEqual(motion.OUTPUTS[off['output']][1], 0x02)

    def test_models_without_switches_are_unchanged(self):
        self.assertNotIn('switches', profiles.CYCLONE.motion)
        self.assertIsNone(motion.switch_for(profiles.CYCLONE.motion, 0x0280))


class SwitchStaging(unittest.TestCase):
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

    def load(self, aim):
        self.bridge._m = decoded(self.mp, aim)
        self.bridge._m_loaded = copy.deepcopy(self.bridge._m)
        self.bridge._m_profile = 1

    def staged(self):
        return {r['addr']: r['data'] for r in self.bridge._pending.values()}

    def test_output_change_turns_output_switch_on(self):
        self.load(SWITCHES_OFF)
        self.bridge.setMotionEnum('Aim', 'output', 1)
        self.assertEqual(self.staged(), {self.mp['output']: [motion.OUTPUTS[1][1]],
                                         0x03f7: [1]})

    def test_curve_change_turns_curve_switch_on(self):
        self.load(SWITCHES_OFF)
        self.bridge.setMotionCurveType('Aim', 0)
        self.assertEqual(self.staged().get(0x03ea), [1])
        self.assertNotIn(0x03f7, self.staged())

    def test_switch_already_on_is_not_written(self):
        self.load(SWITCHES_ON)
        self.bridge.setMotionEnum('Aim', 'output', 1)
        self.assertEqual(set(self.staged()), {self.mp['output']})

    def test_activation_change_touches_no_switch(self):
        self.load(SWITCHES_OFF)
        self.bridge.setMotionEnum('Aim', 'act_method', 1)
        self.assertEqual(set(self.staged()), {self.mp['act_method']})

    def test_tilt_edit_turns_on_tilts_own_switch(self):
        self.bridge._m = decoded(self.mp, SWITCHES_ON, tilt=SWITCHES_OFF)
        self.bridge._m_loaded = copy.deepcopy(self.bridge._m)
        self.bridge._m_profile = 1
        self.bridge.setMotionEnum('Tilt', 'output', 1)
        self.assertEqual(self.staged().get(0x03f7 + self.mp['tilt_offset']), [1])
        self.assertNotIn(0x03f7, self.staged())


if __name__ == '__main__':
    unittest.main()
