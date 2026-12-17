"""G7 Pro firmware 2.55 saves keyboard/mouse binds the only way it takes them (#88).

Measured on a Shadow Ember (pad 2.55, dongle 1.57): wired, a keyboard bind is
refused and the pad then refuses everything until replugged; through the
dongle it takes one per session; on the running profile it switches the pad
to its HID game mode. Other firmware saves exactly as before.
"""
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtGui import QGuiApplication

import controller_profile as profiles
import reader
from bridge import GamesirBridge
from gs_state import state
from vendors.gamesir import control
from vendors.gamesir.models.g7pro import protocol as g7

KEY_R = 0x51          # keyboard R
GAMEPAD_A = dict(g7.GAMEPAD_TARGETS)['A']
SLOT = dict(g7.REMAP_SLOTS)


class Detection(unittest.TestCase):
    def test_keyboard_and_mouse_binds_are_named(self):
        self.assertEqual(g7.keyboard_bind_name(SLOT['L4'], [0x01, KEY_R]), 'L4')
        self.assertEqual(g7.keyboard_bind_name(SLOT['RB'], [0x01, 0xC8]), 'RB')

    def test_everything_else_is_not(self):
        self.assertIsNone(g7.keyboard_bind_name(SLOT['L4'], [0x01, GAMEPAD_A]))
        self.assertIsNone(g7.keyboard_bind_name(SLOT['L4'], [0x00, 0x00]))
        self.assertIsNone(g7.keyboard_bind_name(SLOT['LT'], [0x01, KEY_R]))
        self.assertIsNone(g7.keyboard_bind_name(0x0020, [0x01, KEY_R]))

    def test_only_2_55_is_limited(self):
        self.assertTrue(g7.keyboard_binds_limited('2.5.5'))
        for fw in (None, '', '2.3.6', '2.5.6', 'demo'):
            self.assertFalse(g7.keyboard_binds_limited(fw))


class Save(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.old_state = dict(state)
        profiles.set_active(profiles.G7_PRO)
        state.update(profile=1, edit_profile=2, selected='t', driving='t',
                     config_claimed=True, wired=False, firmware='2.5.5')
        self.bridge = GamesirBridge()
        for timer in (self.bridge._input_timer, self.bridge._status_timer,
                      self.bridge._light_timer, self.bridge._sensor_timer):
            timer.stop()
        self.writes = []
        self.sessions = []

    def tearDown(self):
        self.bridge.deleteLater()
        state.clear()
        state.update(self.old_state)
        profiles.set_active(None)

    def stage(self):
        self.bridge.setRemapCode('L4', KEY_R)
        self.bridge.setRemapCode('R5', 0x52)
        self.bridge.setRemapCode('RB', GAMEPAD_A)
        self.assertEqual(len(self.bridge._pending), 3)

    def apply(self, new_session=True):
        gens = iter(range(100, 200))

        def write_reg(bank, addr, data, write_style=None, gen=None):
            self.writes.append((addr, gen))
            return True

        def g7_new_session(gen, timeout=10.0):
            self.sessions.append(gen)
            return next(gens) if new_session else None

        with patch.object(control, 'write_reg', side_effect=write_reg), \
             patch.object(control, 'generation', return_value=7), \
             patch.object(self.bridge, '_g7_new_session', side_effect=g7_new_session), \
             patch.object(self.bridge, '_verify_applied') as verify:
            self.bridge.applyConfig()
            end = time.monotonic() + 3
            while self.bridge._backup_busy and time.monotonic() < end:
                self.app.processEvents()
                time.sleep(0.01)
        self.assertFalse(self.bridge._backup_busy)
        self.assertFalse(state.get('g7_kb_writing'))
        return verify

    def test_wired_refuses_and_keeps_the_edits(self):
        state['wired'] = True
        self.stage()
        self.apply()
        self.assertEqual(self.writes, [])
        self.assertIn('dongle', self.bridge._apply_status)
        self.assertIn('L4', self.bridge._apply_status)
        self.assertEqual(len(self.bridge._pending), 3)

    def test_the_running_profile_refuses(self):
        state['edit_profile'] = 1
        self.stage()
        self.apply()
        self.assertEqual(self.writes, [])
        self.assertIn('profile the controller is using', self.bridge._apply_status)
        self.assertEqual(len(self.bridge._pending), 3)

    def test_dongle_writes_gamepad_first_then_one_key_per_session(self):
        self.stage()
        verify = self.apply()
        self.assertEqual([addr for addr, _gen in self.writes],
                         [SLOT['RB'], SLOT['L4'], SLOT['R5']])
        # RB and the first key in the open session, the second key in a new one
        self.assertEqual([gen for _addr, gen in self.writes], [7, 7, 100])
        # one reopen between the keys, one more to read them back
        self.assertEqual(self.sessions, [7, 100])
        self.assertEqual(verify.call_args_list[0].args[1], 7)       # RB, before the keys
        self.assertEqual(verify.call_args_list[-1].args[1], 101)    # all, fresh session
        self.assertEqual(len(verify.call_args_list[-1].args[0]), 3)
        self.assertEqual(self.bridge._pending, {})

    def test_no_new_session_keeps_the_rest(self):
        self.stage()
        self.apply(new_session=False)
        self.assertEqual([addr for addr, _gen in self.writes], [SLOT['RB'], SLOT['L4']])
        self.assertIn('2 of 3 written', self.bridge._apply_status)
        self.assertEqual(len(self.bridge._pending), 1)

    def test_other_firmware_saves_as_before(self):
        state.update(firmware='2.3.6', wired=True, edit_profile=1)
        self.stage()
        self.apply()
        self.assertEqual(len(self.writes), 3)
        self.assertEqual({gen for _addr, gen in self.writes}, {7})
        self.assertEqual(self.sessions, [])



class Pad:
    def write(self, data):
        return len(data)

    def read(self, length=64, timeout_ms=120):
        time.sleep(0.01)
        return bytes([0x10, 0x00, 0x01, g7.RESPONSE_MARKER, g7.INPUT_MARKER] + [0] * 59)

    def close(self):
        pass


class ReaderRestart(unittest.TestCase):
    def setUp(self):
        self.old_state = dict(state)
        profiles.set_active(profiles.G7_PRO)

    def tearDown(self):
        state.clear()
        state.update(self.old_state)
        profiles.set_active(None)

    def test_a_restart_closes_the_session_and_keeps_the_unit(self):
        ctrl = {'id': 'g7', 'pid': g7.PID_DONGLE, 'product': 'GameSir-G7 Pro',
                'usb': {'bus': 1, 'address': 2, 'sysfs': '/fake'}}
        state.update(selected='g7', config_wanted=True, edit_profile=2, profile=1)
        with patch.object(g7, 'open_device', return_value=Pad()), \
             patch.object(reader, '_rescan', return_value=[{'id': 'g7'}]), \
             patch.object(reader.time, 'sleep', wraps=time.sleep) as sleep:
            thread = threading.Thread(target=reader.read_session_g7usb, args=(ctrl,),
                                      daemon=True)
            thread.start()
            end = time.monotonic() + 3
            while not state.get('config_claimed') and time.monotonic() < end:
                time.sleep(0.02)
            self.assertTrue(state.get('config_claimed'))
            state['g7_restart'] = True
            thread.join(4)
            self.assertFalse(thread.is_alive())
        self.assertNotIn('g7_restart', state)
        self.assertFalse(state['config_claimed'])
        self.assertEqual(state['driving'], 'g7')          # the editor keeps its caches
        self.assertEqual(state['config_phase'], 'claiming')
        self.assertTrue(state['config_wanted'])           # the next pass reopens it
        self.assertIn(1.6, [c.args[0] for c in sleep.call_args_list if c.args])


if __name__ == '__main__':
    unittest.main()
