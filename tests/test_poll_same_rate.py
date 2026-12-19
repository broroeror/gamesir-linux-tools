"""Poll rate: picking the rate the pad already has stages nothing (on the 8K a
poll-rate write re-enumerates the pad for nothing), and a code the profile
doesn't know reads as unknown (-1), not as the fastest rate."""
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


class PollSameRateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def bridge(self):
        p = profiles.G7_8K
        profiles.set_active(p)
        state['profile'] = state['edit_profile'] = 1
        b = GamesirBridge()
        b._apply_profile(p)
        b._prof = p
        return b, p

    def test_the_rate_on_the_pad_stages_nothing(self):
        b, p = self.bridge()
        b._config['poll'] = 2
        with patch.object(profiles, 'is_recognized', lambda: True):
            b.setPoll(4)
            self.assertEqual(b.pollRateIndex, 4)
            b.setPoll(2)                    # back to the pad's rate
            self.assertEqual(b._pending, {})
            b.setPoll(2)
            self.assertEqual(b._pending, {})

    def test_an_unknown_code_reads_as_unknown(self):
        b, p = self.bridge()
        class Regs(dict):                   # every register reads as zeros
            def __missing__(self, _addr):
                return [0] * 16
        vals = Regs({p.POLL_RATE: [len(p.POLL_RATES) + 3]})
        self.assertEqual(b._build_config(vals)['poll'], -1)


if __name__ == '__main__':
    unittest.main()
