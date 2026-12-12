"""A G7 Pro in a plain-HID game mode is never claimed as an untested edition (#88).

Firmware 2.55's 6700/6701 name themselves "GameSir-G7 Pro" but have no vendor
interface; claiming them looped claim/silence/release every few seconds."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import reader
from gs_state import state
from vendors.gamesir.models.g7pro import protocol as g7


def fake_sysfs(root, iface_class):
    dev = os.path.join(root, '3-4')
    os.makedirs(os.path.join(dev, '3-4:1.0'))
    with open(os.path.join(dev, '3-4:1.0', 'bInterfaceClass'), 'w') as f:
        f.write(iface_class + '\n')
    return dev


class HidModeGuard(unittest.TestCase):
    def setUp(self):
        self.old_state = dict(state)
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()
        state.clear()
        state.update(self.old_state)

    def test_interface_class(self):
        self.assertFalse(reader._iface0_is_vendor(fake_sysfs(self.tmp.name, '03')))
        self.assertTrue(reader._iface0_is_vendor(None))           # unknown: unchanged
        self.assertTrue(reader._iface0_is_vendor('/nonexistent'))

    def run_session(self, iface_class, pid=0x6701):
        self.assertTrue(g7.is_candidate(pid, 'GameSir-G7 Pro'))
        ctrl = {'id': 'g7', 'pid': pid, 'product': 'GameSir-G7 Pro',
                'usb': {'bus': 3, 'address': 4,
                        'sysfs': fake_sysfs(self.tmp.name, iface_class)}}
        with patch.object(g7, 'open_device', side_effect=OSError('opened')) as opened, \
             patch.object(reader.time, 'sleep'):
            reader.read_session_g7usb(ctrl)
        return opened

    def test_hid_game_mode_is_left_alone(self):
        opened = self.run_session('03')
        opened.assert_not_called()
        self.assertFalse(state['config_claimed'])
        self.assertIn('no settings channel', state['config_status'])
        self.assertEqual(state['config_phase'], 'failed')

    def test_vendor_interface_is_still_tried(self):
        opened = self.run_session('ff')
        opened.assert_called_once()


if __name__ == '__main__':
    unittest.main()
