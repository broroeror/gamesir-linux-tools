"""Doctor's Logitech verdict: only the G502 X gets "install its udev rule" (#86)."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import doctor


def node(pid, product, n=2):
    return {'node': f'/dev/hidraw{n}', 'vid': 0x046D, 'pid': pid, 'product': product,
            'usb_path': '5-2', 'vendor_channel': ''}


NO_ACCESS = {'perms': 'crw------- root:root', 'os_open': 'EACCES', 'hid_open': None,
             'verdict': 'no-access'}


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux report path')
class DoctorLogitechTests(unittest.TestCase):
    def verdicts(self, *nodes):
        with patch('doctor._sysfs_nodes', return_value=list(nodes)), \
             patch('doctor.open_ladder', return_value=dict(NO_ACCESS)), \
             patch('doctor._usb_links', return_value=[]), \
             patch('doctor._platform_mode_devices', return_value=[]), \
             patch('gs_common.find_controllers', return_value=[]), \
             patch('gs_common.parse_devices', return_value=[]):
            return doctor.collect()['verdict']

    def test_unsupported_mouse_is_not_told_to_install_the_rule(self):
        v = ' '.join(self.verdicts(node(0xC092, 'Logitech G203 LIGHTSYNC Gaming Mouse')))
        self.assertNotIn('install its udev rule', v)
        self.assertIn('G203 LIGHTSYNC', v)
        self.assertIn('only configures the Logitech G502 X', v)

    def test_g502x_without_access_still_gets_the_rule_advice(self):
        v = ' '.join(self.verdicts(node(0xC547, 'USB Receiver')))
        self.assertIn('install its udev rule', v)

    def test_other_mouse_next_to_a_g502x_is_ignored(self):
        v = ' '.join(self.verdicts(node(0xC547, 'USB Receiver'),
                                   node(0xC092, 'Logitech G203 LIGHTSYNC Gaming Mouse', 3)))
        self.assertIn('install its udev rule', v)
        self.assertNotIn('G203', v)


if __name__ == '__main__':
    unittest.main()
