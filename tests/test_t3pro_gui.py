"""T3ProBridge: the device tab appears only for a pad that said what it is."""
import os
import time
import unittest
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtGui import QGuiApplication

import t3pro_gui
from vendors.gamesir.models.t3pro import protocol as p


class FakeTarantula(p.Tarantula):
    """A confirmed pad with factory-like answers, below the request() framing."""

    def __init__(self):
        self.sent, self._confirmed = [], True

    def close(self):
        pass

    def request(self, grp, op, payload=b'', match=b'', retries=2):
        name = p.COMMANDS[(grp, op)]
        self.sent.append(name)
        if (grp, op) in p.WRITES:
            return None
        if name == 'get_device_info':
            return bytes([0x7E, 2, 6, 1, 2, 3, 4, 5, 6, 80, 0])
        if name == 'get_key_mapping':
            return p.Tarantula.mapping_body(payload[1], p.MAP_JOYSTICK, (payload[1],))
        if name == 'get_light_color':
            return bytes(payload) + bytes([85, 100, 50] * 4)
        return bytes(payload) + bytes(24)


class T3ProBridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.nodes, self.answer, self.pad = [], None, FakeTarantula()
        for target, attr, new in (
                (t3pro_gui.T3ProBridge, '_current_nodes', lambda _s: tuple(self.nodes)),
                (p, 'open_pad', self.open_pad)):
            patcher = mock.patch.object(target, attr, new)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.opened = 0
        self.bridge = t3pro_gui.T3ProBridge()
        self.bridge._timer.stop()
        self.messages = []
        self.bridge.message.connect(lambda text, err: self.messages.append((text, err)))

    def open_pad(self, **_kw):
        self.opened += 1
        if self.answer is not None:
            raise self.answer
        return self.pad

    def poll(self):
        self.bridge._poll()
        end = time.time() + 5
        while self.bridge.busy and time.time() < end:
            self.app.processEvents()
        self.assertFalse(self.bridge.busy)

    def test_a_confirmed_pad_appears_and_leaves_with_its_dongle(self):
        self.poll()
        self.assertFalse(self.bridge.present)
        self.nodes = [('/dev/hidraw0', 1)]
        self.poll()
        self.assertTrue(self.bridge.present)
        self.assertEqual(self.bridge.battery, 80)
        self.nodes = []
        self.poll()
        self.assertFalse(self.bridge.present)

    def test_a_super_nova_is_asked_once_and_never_shown(self):
        self.nodes, self.answer = [('/dev/hidraw0', 1)], p.NotATarantulaPro('type 3')
        for _ in range(3):
            self.poll()
        self.assertFalse(self.bridge.present)
        self.assertEqual(self.opened, 1)
        self.nodes, self.answer = [('/dev/hidraw0', 2)], None       # replugged with ours
        self.poll()
        self.assertTrue(self.bridge.present)

    def test_a_late_answer_does_not_count_against_a_new_dongle(self):
        self.nodes = [('/dev/hidraw0', 1)]
        self.answer = p.NotATarantulaPro('type 3')
        self.bridge._poll()
        self.bridge._nodes = (('/dev/hidraw0', 2),)         # swapped before the answer came
        self.nodes = [('/dev/hidraw0', 2)]
        end = time.time() + 5
        while self.bridge.busy and time.time() < end:
            self.app.processEvents()
        self.answer = None
        self.poll()
        self.assertTrue(self.bridge.present)

    def test_a_sleeping_pad_is_asked_again_without_error_messages(self):
        self.nodes, self.answer = [('/dev/hidraw0', 1)], p.NoReply('asleep')
        self.poll()
        self.poll()
        self.assertEqual((self.opened, self.bridge.present, self.messages), (2, False, []))
        self.answer = None
        self.poll()
        self.assertTrue(self.bridge.present)

    def test_a_pad_swapped_behind_the_dongle_hides_the_tab(self):
        self.nodes = [('/dev/hidraw0', 1)]
        self.poll()
        self.answer = p.NotATarantulaPro('type 3')
        self.bridge.setLayout(2)
        self.poll()
        self.assertFalse(self.bridge.present)
        self.assertEqual(self.pad.sent.count('set_dpad_param'), 0)
        self.assertTrue(self.messages[0][1])

    def test_removing_a_remap_maps_the_button_to_itself(self):
        self.nodes = [('/dev/hidraw0', 1)]
        self.poll()
        with mock.patch.object(self.pad, 'set_key_mapping') as write:
            self.bridge.resetRemap('C1')
            self.poll()
        self.assertEqual(write.call_args.args, ('C1', ['C1']))


if __name__ == '__main__':
    unittest.main()
