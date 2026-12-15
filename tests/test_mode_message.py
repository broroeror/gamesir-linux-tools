"""The header's "wrong mode" hint names the right fix for each identity."""
import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtGui import QGuiApplication

import controller_profile as profiles
from bridge import GamesirBridge


class ModeMessageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.old = profiles.active()
        self.addCleanup(profiles.set_active, self.old)

    def test_g7_8k_plain_hid_points_at_the_quirk_not_start_pause(self):
        profiles.set_active(profiles.G7_8K_HID)
        msg = GamesirBridge().modeMessage
        self.assertIn('View + Menu', msg)
        self.assertIn('3537:1034:r', msg)   # cable
        self.assertIn('3537:1035:r', msg)   # receiver
        self.assertNotIn('Start / pause', msg)


if __name__ == '__main__':
    unittest.main()
