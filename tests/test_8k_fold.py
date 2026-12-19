"""After a verified Save the written bytes are folded into the cached config.
On the 8K that cache must read like a fresh load: 16-bit ×10 deadzones and
5-point stick curves (the fold took byte 0 and decoded 3 padded points)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtGui import QGuiApplication
from bridge import GamesirBridge
import controller_profile as profiles


class Fold8kTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def bridge(self):
        p = profiles.G7_8K
        profiles.set_active(p)
        b = GamesirBridge()
        b._apply_profile(p)
        b._prof = p
        return b, p

    def test_a_wide_deadzone_folds_back_to_its_percent(self):
        b, p = self.bridge()
        data, _txt = b._scalar_bytes('lt_dz_max', 95.0)
        b._fold(p.LT_DZ_MAX, data)
        self.assertEqual(b._config['lt_dz_max'], 95.0)

    def test_a_five_point_stick_curve_folds_back_whole(self):
        b, p = self.bridge()
        pts = [(20, 10), (35, 30), (50, 50), (65, 70), (80, 90)]
        block = [3, 60] + [v for pt in pts for v in pt]
        b._fold(p.ST_CURVE, block)
        self.assertEqual(b._config['st_curve']['points'], [list(pt) for pt in pts])
        self.assertEqual(b._config['st_curve'], b._decode_curve('st', block))


if __name__ == '__main__':
    unittest.main()
