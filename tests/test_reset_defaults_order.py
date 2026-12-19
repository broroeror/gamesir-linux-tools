"""Reset profile on the 8K: the poll rate goes last. The pad re-enumerates when its
poll rate changes (see test_recovery_prune), and every write after that is
refused, so the deadzones and curves must land before it."""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtGui import QGuiApplication
from bridge import GamesirBridge
import controller_profile as profiles
from vendors.gamesir import control


class ResetDefaultsOrderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def test_poll_rate_is_written_after_every_other_default(self):
        p = profiles.G7_8K
        b = GamesirBridge()
        b._prof = p
        landed, gone = [], [False]

        def write_reg(bank, addr, data, write_style=None, gen=None):
            if gone[0]:
                return False                    # the session changed: refused
            landed.append(addr)
            if addr == p.POLL_RATE:
                gone[0] = True                  # re-enumerates now
            return True
        with patch.object(control, 'write_reg', write_reg), \
             patch('time.sleep', lambda _s: None):
            ok = b._write_generic_defaults(1, p.write_style, control.generation())
        self.assertTrue(ok)
        self.assertEqual(landed[-1], p.POLL_RATE, 'poll rate must be written last')
        for attr in ('ST_DZ_MIN', 'LT_DZ_MAX', 'RT_HAIR', 'ST_CURVE', 'RT_CURVE'):
            addr = getattr(p, attr, None)
            if addr is not None:
                self.assertIn(addr, landed, attr)


if __name__ == '__main__':
    unittest.main()
