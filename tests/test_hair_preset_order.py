"""Picking a hair-trigger mode writes its preset block [mode, min, max]. Threshold
edits staged before it must not be written after the block (the dict kept their
older slot) and leave the pad on thresholds the page no longer shows."""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtGui import QGuiApplication
from bridge import GamesirBridge
import controller_profile as profiles
from gs_state import state


class HairPresetOrderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def test_a_mode_preset_replaces_thresholds_staged_before_it(self):
        p = profiles.G7_8K
        profiles.set_active(p)
        state['profile'] = state['edit_profile'] = 1
        b = GamesirBridge()
        b._apply_profile(p)
        b._prof = p
        with patch.object(profiles, 'is_recognized', lambda: True):
            b.setHair('lt', 0)              # Off
            b.setHairMin('lt', 30)
            b.setHairMax('lt', 70)
            b.setHair('lt', 1)              # Adaptive: preset [0x81, 1, 100]
            writes = [(r['addr'], r['data']) for r in b._pending.values()]
            a = b._hair_addr['lt']
            self.assertEqual(writes, [(a, [0x81, 0x01, 0x64])])
            b.setHairMin('lt', 40)          # an edit after the preset still lands after it
            writes = [(r['addr'], r['data']) for r in b._pending.values()]
            self.assertEqual(writes, [(a, [0x81, 0x01, 0x64]), (a + 1, [40])])


if __name__ == '__main__':
    unittest.main()
