"""A button set to SHIFT in GameSir's app stores target 0xE7 (#87): shown by
name, but not offered as a target Deadband can set."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vendors.gamesir import config as cfg


class ShiftLabel(unittest.TestCase):
    def test_shift_is_named(self):
        self.assertEqual(cfg.target_label(cfg.SHIFT_CODE), 'Shift')

    def test_shift_is_not_an_offered_target(self):
        self.assertNotIn(cfg.SHIFT_CODE, [c for _n, c in cfg.REMAP_TARGETS])


if __name__ == '__main__':
    unittest.main()
