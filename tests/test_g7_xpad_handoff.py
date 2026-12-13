"""The opt-in xpad hand-off for G7 Pro firmware 2.55 (#88).

xpad's GIP start-up takes a firmware-2.55 G7 Pro out of its configuration
identity as it connects. The hand-off keeps xpad off 3537:109b/109c only and
sends the pad to its game mode itself, unless Deadband wants to configure it.
"""
import errno
import importlib.util
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import controller_profile as profiles
import reader
from gs_state import state
from vendors.gamesir import usb_transport
from vendors.gamesir.models.g7pro import handoff
from vendors.gamesir.models.g7pro import protocol as g7


class Rules(unittest.TestCase):
    def test_only_the_shadow_ember_ids(self):
        for text in (handoff.NO_XPAD_RULES, handoff.GAME_MODE_RULES):
            rules = [line for line in text.splitlines() if line and not line.startswith('#')]
            self.assertEqual(len(rules), 1)
            if 'usb_device' in rules[0]:
                self.assertIn('ATTR{idVendor}=="3537"', rules[0])
                self.assertIn('ATTR{idProduct}=="109b|109c"', rules[0])
            else:
                # the event's own keys: sysfs may be gone by then
                self.assertIn('ENV{PRODUCT}=="3537/109b/*|3537/109c/*"', rules[0])
                self.assertNotIn('ATTRS{', rules[0])

    def test_no_xpad_replaces_the_module_load(self):
        rule = handoff.NO_XPAD_RULES.splitlines()[-1]
        self.assertIn('ENV{INTERFACE}=="255/*"', rule)
        self.assertIn('RUN="/bin/true"', rule)        # =, not +=

    def test_game_mode_runs_the_installed_helper(self):
        self.assertIn(f'RUN+="{handoff.HELPER_PATH} $sys$devpath"', handoff.GAME_MODE_RULES)

    def test_applies(self):
        self.assertTrue(handoff.applies(0x109B))
        self.assertTrue(handoff.applies(0x109C))
        for pid in (None, 0x10BA, 0x1022, 0x6701):
            self.assertFalse(handoff.applies(pid))


class Files(unittest.TestCase):
    def test_written_files_and_commands(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(handoff.write_files(folder), folder)
            names = sorted(os.listdir(folder))
            self.assertEqual(names, sorted([handoff.NO_XPAD_RULE, handoff.GAME_MODE_RULE,
                                            'deadband-g7-game-mode']))
            helper = Path(folder, 'deadband-g7-game-mode').read_text(encoding='utf-8')
            self.assertEqual(helper, Path(handoff.HELPER_SOURCE).read_text(encoding='utf-8'))
            commands = handoff.install_commands(folder)
            for name in names:
                self.assertIn(f'{folder}/{name}', commands)
            self.assertIn(handoff.HELPER_PATH, commands)
        removal = handoff.remove_commands()
        for path in (handoff.NO_XPAD_RULE, handoff.GAME_MODE_RULE, handoff.HELPER_PATH):
            self.assertIn(path, removal)

    def test_the_helper_needs_only_the_standard_library(self):
        spec = importlib.util.spec_from_file_location('helper', handoff.HELPER_SOURCE)
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)                 # imports nothing else
        self.assertEqual(tuple(bytes.fromhex(p) for p in helper.INIT), handoff.GAME_MODE_INIT)
        self.assertTrue(Path(handoff.HELPER_SOURCE).read_text().startswith('#!/usr/bin/env python3'))


class Lock(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        env = patch.dict(os.environ, {'XDG_RUNTIME_DIR': self.dir.name})
        env.start()
        self.addCleanup(env.stop)
        self.path = Path(self.dir.name, handoff.LOCK_NAME)

    def test_held_while_wanted_when_installed(self):
        with patch.object(handoff, 'installed', return_value=True):
            handoff.sync_lock(True)
            self.assertEqual(self.path.read_text(), str(os.getpid()))
            handoff.sync_lock(False)
            self.assertFalse(self.path.exists())

    def test_a_dead_deadbands_lock_is_taken_over(self):
        self.path.write_text('999999999')
        with patch.object(handoff, 'installed', return_value=True):
            handoff.sync_lock(True)
        self.assertEqual(self.path.read_text(), str(os.getpid()))

    def test_another_live_owner_is_left_alone_on_release(self):
        self.path.write_text('1')
        handoff.drop_lock()
        self.assertTrue(self.path.exists())

    def test_nothing_when_not_installed(self):
        with patch.object(handoff, 'installed', return_value=False):
            handoff.sync_lock(True)
        self.assertFalse(self.path.exists())


class HandToGames(unittest.TestCase):
    def test_sends_the_start_up_then_set_interface(self):
        handle = MagicMock()
        handoff.hand_to_games(handle, sleep=lambda _s: None)
        self.assertEqual([c.args[0] for c in handle.write.call_args_list],
                         list(handoff.GAME_MODE_INIT))
        handle.set_interface_alt.assert_called_once_with(1, 0)

    def test_never_raises(self):
        handle = MagicMock()
        handle.write.side_effect = OSError('gone')
        handoff.hand_to_games(handle, sleep=lambda _s: None)
        handle.set_interface_alt.assert_not_called()

    def _open(self, installed, pid):
        handle = MagicMock(before_close=None)
        with patch.object(g7.InterruptHandle, 'open', return_value=handle), \
             patch.object(handoff, 'installed', return_value=installed), \
             patch.object(g7, '_sysfs_product', return_value=pid):
            return g7.open_device(1, 2, '/fake')

    def test_open_device_arms_it_only_when_installed_for_those_ids(self):
        self.assertIsNotNone(self._open(True, 0x109B).before_close)
        self.assertIsNotNone(self._open(True, 0x109C).before_close)
        self.assertIsNone(self._open(False, 0x109C).before_close)
        self.assertIsNone(self._open(True, 0x10BA).before_close)

    def _handle(self):
        handle = usb_transport.InterruptHandle(MagicMock(), None, None, 0, 0x02, 0x82)
        return handle

    def test_close_runs_the_hook_once_before_letting_go(self):
        handle = self._handle()
        handle._claimed = True
        order = []
        handle._lib.libusb_release_interface.side_effect = lambda *a: order.append('release')
        handle.before_close = lambda: order.append('hook')
        handle.close()
        handle.close()
        self.assertEqual(order, ['hook', 'release'])
        self.assertIsNone(handle.before_close)

    def test_a_cleared_hook_does_not_run(self):
        handle = self._handle()
        hook = MagicMock()
        handle.before_close = hook
        handle.before_close = None
        handle.close()
        hook.assert_not_called()


class Pad:
    def __init__(self):
        self.hook = MagicMock()
        self.before_close = self.hook
        self.closed = False
        self.fail = None

    def write(self, data):
        return len(data)

    def read(self, length=64, timeout_ms=120):
        time.sleep(0.01)
        if self.fail:
            raise self.fail
        return bytes([0x10, 0x00, 0x01, g7.RESPONSE_MARKER, g7.INPUT_MARKER] + [0] * 59)

    def close(self):
        if self.before_close:
            self.before_close()
        self.closed = True


class ReaderSession(unittest.TestCase):
    def setUp(self):
        self.old_state = dict(state)
        profiles.set_active(profiles.G7_PRO)

    def tearDown(self):
        state['config_wanted'] = False
        self.thread.join(3)
        state.clear()
        state.update(self.old_state)
        profiles.set_active(None)

    def _run(self, ids=('g7',)):
        pad = Pad()
        ctrl = {'id': 'g7', 'pid': g7.PID_DONGLE, 'product': 'GameSir-G7 Pro',
                'usb': {'bus': 1, 'address': 2, 'sysfs': '/fake'}}
        state.update(selected='g7', config_wanted=True, edit_profile=1, profile=1)
        self.ids = list(ids)
        for p in (patch.object(g7, 'open_device', return_value=pad),
                  patch.object(reader, '_rescan',
                               side_effect=lambda: [{'id': i} for i in self.ids])):
            p.start()
            self.addCleanup(p.stop)
        self.thread = threading.Thread(target=reader.read_session_g7usb, args=(ctrl,),
                                       daemon=True)
        self.thread.start()
        end = time.monotonic() + 3
        while not state.get('config_claimed') and time.monotonic() < end:
            time.sleep(0.02)
        self.assertTrue(state.get('config_claimed'))
        return pad

    def test_letting_go_hands_it_to_games(self):
        pad = self._run()
        state['config_wanted'] = False
        self.thread.join(3)
        pad.hook.assert_called_once_with()
        self.assertIn('Turn the controller off and on', state['config_status'])

    def test_a_vanished_unit_is_not_sent_to_games(self):
        pad = self._run()
        self.ids = []
        self.thread.join(3)
        self.assertTrue(pad.closed)
        pad.hook.assert_not_called()

    def test_re_enumerating_keeps_wanting_configuration(self):
        pad = self._run()
        pad.fail = OSError(errno.ENODEV, 'No such device')
        self.thread.join(3)
        self.assertTrue(state['config_wanted'])
        pad.hook.assert_not_called()


if __name__ == '__main__':
    unittest.main()
