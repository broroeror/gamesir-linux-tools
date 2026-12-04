"""The G502 X Toggle macro engine Deadband runs itself (vendors/logitech/hostmacro.py).
No real uinput device or mouse: a recording fake stands in for both."""
import os
import re
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vendors.logitech import hostmacro as hm

HEADER = '/usr/include/linux/input-event-codes.h'


def kernel_codes():
    codes = {}
    for line in open(HEADER):
        m = re.match(r'#define\s+(KEY_\w+|BTN_\w+)\s+(0x[0-9a-fA-F]+|\d+)', line)
        if m:
            codes[m.group(1)] = int(m.group(2), 0)
    return codes


class FakeDevice:
    def __init__(self):
        self.events, self.lock = [], threading.Lock()

    def emit(self, events):
        with self.lock:
            self.events.append(list(events))

    def close(self):
        pass

    def keys(self):
        with self.lock:
            return [(c, v) for batch in self.events for t, c, v in batch if t == hm.EV_KEY]


@unittest.skipUnless(os.path.exists(HEADER), 'kernel headers not installed')
class KeyTable(unittest.TestCase):
    def test_letters_digits_and_f_keys_match_the_kernel(self):
        k = kernel_codes()
        for i, ch in enumerate('ABCDEFGHIJKLMNOPQRSTUVWXYZ'):
            self.assertEqual(hm.hid_key(0x04 + i), k['KEY_' + ch], ch)
        for i, d in enumerate('1234567890'):
            self.assertEqual(hm.hid_key(0x1E + i), k['KEY_' + d], d)
        for n in range(1, 13):
            self.assertEqual(hm.hid_key(0x3A + n - 1), k[f'KEY_F{n}'], f'F{n}')
        for n in range(13, 25):
            self.assertEqual(hm.hid_key(0x68 + n - 13), k[f'KEY_F{n}'], f'F{n}')

    def test_navigation_and_modifiers_match_the_kernel(self):
        k = kernel_codes()
        for usage, name in ((0x28, 'ENTER'), (0x29, 'ESC'), (0x2A, 'BACKSPACE'), (0x2B, 'TAB'),
                            (0x2C, 'SPACE'), (0x46, 'SYSRQ'), (0x49, 'INSERT'), (0x4A, 'HOME'),
                            (0x4C, 'DELETE'), (0x4D, 'END'), (0x4F, 'RIGHT'), (0x50, 'LEFT'),
                            (0x51, 'DOWN'), (0x52, 'UP'), (0x53, 'NUMLOCK'), (0x58, 'KPENTER'),
                            (0x62, 'KP0'), (0x65, 'COMPOSE')):
            self.assertEqual(hm.hid_key(usage), k['KEY_' + name], name)
        names = ['LEFTCTRL', 'LEFTSHIFT', 'LEFTALT', 'LEFTMETA',
                 'RIGHTCTRL', 'RIGHTSHIFT', 'RIGHTALT', 'RIGHTMETA']
        self.assertEqual([code for _b, code in hm.MOD_KEYS], [k['KEY_' + n] for n in names])

    def test_triggers_are_f24_down_to_f13(self):
        k = kernel_codes()
        self.assertEqual(hm.TRIGGERS[0], (0x73, k['KEY_F24']))
        self.assertEqual(hm.TRIGGERS[-1], (0x68, k['KEY_F13']))
        self.assertEqual(hm.TRIGGER_NAMES[0x73], 'f24')

    def test_media_and_mouse_buttons_match_the_kernel(self):
        k = kernel_codes()
        self.assertEqual(hm.CONSUMER_TO_KEY[0xE9], k['KEY_VOLUMEUP'])
        self.assertEqual(hm.CONSUMER_TO_KEY[0xCD], k['KEY_PLAYPAUSE'])
        self.assertEqual([c for _b, c in hm.MOUSE_BITS],
                         [k['BTN_LEFT'], k['BTN_RIGHT'], k['BTN_MIDDLE'], k['BTN_SIDE'], k['BTN_EXTRA']])


class Player(unittest.TestCase):
    def play(self, macrodef, seconds=0.3):
        dev = FakeDevice()
        p = hm.Player(dev, hm.compile_steps(macrodef))
        p.start(); time.sleep(seconds); p.stop(); p.join(2)
        self.assertFalse(p.is_alive())
        return dev

    def test_a_key_repeats_until_stopped_and_ends_released(self):
        dev = self.play({'steps': [{'t': 'key', 'combo': 'a', 'hold': 0, 'delay': 40}]})
        keys = dev.keys()
        presses = [c for c, v in keys if v == 1]
        self.assertGreater(len(presses), 2)                  # it repeated
        self.assertEqual(set(presses), {30})                 # KEY_A only
        down = set()
        for c, v in keys:
            (down.add if v else down.discard)(c)
        self.assertFalse(down)                               # nothing left held

    def test_a_combo_presses_modifiers_first_and_releases_them_last(self):
        dev = self.play({'steps': [{'t': 'key', 'combo': 'ctrl+c', 'hold': 0, 'delay': 200}]}, 0.1)
        first = dev.keys()[:4]
        self.assertEqual(first, [(29, 1), (46, 1), (46, 0), (29, 0)])

    def test_clicks_and_scroll(self):
        dev = self.play({'steps': [{'t': 'click', 'button': 2, 'hold': 0, 'delay': 30},
                                   {'t': 'scroll', 'delta': -1, 'delay': 30}]}, 0.1)
        flat = [e for b in dev.events for e in b]
        self.assertIn((hm.EV_KEY, hm.BTN_RIGHT, 1), flat)
        self.assertIn((hm.EV_REL, hm.REL_WHEEL, -1), flat)

    def test_stopping_mid_hold_releases_the_key(self):
        dev = self.play({'steps': [{'t': 'key', 'combo': 'b', 'hold': 2000, 'delay': 0}]}, 0.1)
        self.assertEqual(dev.keys()[-1], (48, 0))           # KEY_B released on stop

    def test_a_macro_with_no_delay_does_not_flood(self):
        dev = self.play({'steps': [{'t': 'key', 'combo': 'a', 'hold': 0, 'delay': 0}]}, 0.3)
        self.assertLess(len([1 for c, v in dev.keys() if v == 1]), 40)


class Service(unittest.TestCase):
    def setUp(self):
        self.dev = FakeDevice()
        self.svc = hm.ToggleService(open_device=lambda: self.dev, nodes=lambda: [])
        self.addCleanup(self.svc.stop)

    def test_first_press_starts_and_second_stops(self):
        f24 = hm.TRIGGERS[0][1]
        self.svc.set_toggles({f24: {'steps': [{'t': 'key', 'combo': 'a', 'delay': 30}]}})
        self.assertTrue(self.svc.trigger(f24))
        time.sleep(0.15)
        self.assertEqual(self.svc.playing(), [f24])
        self.assertFalse(self.svc.trigger(f24))
        time.sleep(0.1)
        self.assertEqual(self.svc.playing(), [])

    def test_unknown_triggers_and_bad_macros_are_ignored(self):
        f23 = hm.TRIGGERS[1][1]
        self.svc.set_toggles({30: {'steps': [{'t': 'key', 'combo': 'a'}]},   # not a trigger key
                              f23: {'steps': []}})                            # empty -> rejected
        self.assertFalse(self.svc.trigger(30))
        self.assertFalse(self.svc.trigger(f23))

    def test_removing_a_toggle_stops_it(self):
        f24 = hm.TRIGGERS[0][1]
        self.svc.set_toggles({f24: {'steps': [{'t': 'key', 'combo': 'a', 'delay': 30}]}})
        self.svc.trigger(f24)
        self.svc.set_toggles({})
        time.sleep(0.1)
        self.assertEqual(self.svc.playing(), [])

    def test_no_virtual_device_is_a_reported_error_not_a_crash(self):
        def refuse():
            raise PermissionError(13, 'Permission denied')
        svc = hm.ToggleService(open_device=refuse, nodes=lambda: [])
        self.addCleanup(svc.stop)
        svc.set_toggles({hm.TRIGGERS[0][1]: {'steps': [{'t': 'key', 'combo': 'a'}]}})
        self.assertIn('virtual keyboard', svc.error)
        self.assertFalse(svc.trigger(hm.TRIGGERS[0][1]))


if __name__ == '__main__':
    unittest.main()
