"""GameSir models Deadband can name but not configure; no USB access required."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import controller_profile as profiles
import doctor
import reader
from vendors.gamesir import known_ids


class KnownIdsTests(unittest.TestCase):
    def test_no_id_is_both_named_and_supported(self):
        # A model that gains support must leave the table, or the picker would
        # still call it unsupported.
        supported = set()
        for prof in profiles.ALL:
            supported |= set(prof.usb_products)
        supported |= set(doctor.USB_IDENTITIES)
        self.assertEqual(sorted(hex(p) for p in set(known_ids.KNOWN) & supported), [])

    def test_known_ids_are_never_given_a_profile(self):
        # Even a product string that sounds like a G7 Pro must not make an 8K
        # edition an untested G7 Pro.
        for pid in known_ids.KNOWN:
            for product in ('', 'Gamepad', 'GameSir-G7 Pro', 'GameSir-G7 Pro 8K'):
                self.assertIsNone(profiles.detect_one(pid, product), hex(pid))

    def test_names(self):
        self.assertEqual(known_ids.model(0x108e), 'Cyclone 3')
        self.assertEqual(known_ids.describe(0x109f), 'Cyclone 3 receiver (not supported yet)')
        self.assertIsNone(known_ids.model(0x10c7))     # supported: not in the table
        self.assertIsNone(known_ids.describe(0xffff))

    def test_picker_label_names_the_model_without_probing(self):
        ctrl = {'id': '1-2', 'port': '1-2', 'pid': 0x108e, 'product': 'x',
                'nodes': ['/dev/hidraw99'], 'bcd': 0x0100}
        with patch.object(reader, '_probe_live', side_effect=AssertionError('probed')):
            entry = reader._label(ctrl)
        self.assertEqual(entry['name'], 'Cyclone 3')
        self.assertFalse(entry['supported'])
        self.assertTrue(entry['live'])

    def test_unknown_id_is_still_unknown(self):
        ctrl = {'id': '1-3', 'port': '1-3', 'pid': 0xfffe, 'product': '',
                'nodes': [], 'bcd': None}
        with patch.object(reader, '_probe_live', return_value=False):
            entry = reader._label(ctrl)
        self.assertEqual(entry['name'], 'Unknown')
        self.assertTrue(entry['supported'])


if __name__ == '__main__':
    unittest.main()
