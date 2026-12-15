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


def steps(*events):
    return [('+'.join(s['names']), s['hold'], s['delay'])
            for s in t3pro_gui.steps_from_events([(ms, frozenset(b.split())) for ms, b in events])]


class RecordedStepsTests(unittest.TestCase):
    def test_presses_keep_their_order_and_timing(self):
        self.assertEqual(steps((0, 'LEFT'), (129, ''), (289, 'DOWN'), (410, ''), (937, 'A'), (1104, '')),
                         [('LEFT', 129, 160), ('DOWN', 121, 527), ('A', 167, 0)])

    def test_two_buttons_pressed_together_are_one_step(self):
        # as recorded on a real pad: X 12 ms before Y, LT 59 ms before A
        self.assertEqual(steps((0, 'X'), (12, 'X Y'), (570, ''), (5707, 'LT'), (5766, 'A LT'), (6103, '')),
                         [('X+Y', 570, 5137), ('A+LT', 396, 0)])
        self.assertEqual(steps((0, 'X'), (10, 'X Y'), (200, 'Y'), (215, '')), [('X+Y', 215, 0)])
        self.assertEqual(steps((0, 'X'), (10, 'X Y'), (18, 'A X Y'), (200, 'A'), (210, '')), [('A+X+Y', 210, 0)])

    def test_a_roll_and_a_held_button_keep_their_steps(self):
        self.assertEqual([s[0] for s in steps((0, 'DOWN'), (50, 'DOWN RIGHT'), (90, 'RIGHT'), (140, 'X'), (200, ''))],
                         ['DOWN', 'DOWN+RIGHT', 'RIGHT', 'X'])
        self.assertEqual([s[0] for s in steps((0, 'LB'), (500, 'A LB'), (600, 'LB'), (1000, ''))],
                         ['LB', 'A+LB', 'LB'])

    def test_nothing_pressed_and_too_many_presses(self):
        self.assertEqual(steps(), [])
        many = [e for i in range(20) for e in ((i * 100, 'A'), (i * 100 + 50, ''))]
        self.assertEqual(len(steps(*many)), p.MACRO_MAX_STEPS)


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
