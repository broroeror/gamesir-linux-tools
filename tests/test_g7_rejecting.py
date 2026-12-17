"""A G7 Pro that refuses a request stops getting the same reads resent (#88).

Firmware 2.55 answers `3c 06 01` to a request it refuses and, after a refused
write, to every request until it is replugged. The read pump used to resend
its queued reads forever. The real session loop runs here against a fake pad
that refuses everything until told to accept again.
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

import controller_profile as profiles
import reader
from gs_state import state
from vendors.gamesir import control
from vendors.gamesir.models.g7pro import protocol as g7

TELEMETRY = bytes([0x10, 0x00, 0x01, g7.RESPONSE_MARKER, g7.INPUT_MARKER] + [0] * 59)


def reply(status):
    return bytes([0x10, 0x00, 0x01, 0x3C, 0x06, status] + [0] * 58)


class RefusingPad:
    """Answers each register read with `3c 06 <status>`; streams telemetry."""

    def __init__(self):
        self.status = 0x01
        self.reads_sent = 0
        self._replies = []
        self._lock = threading.Lock()

    def write(self, data):
        data = bytes(data)
        if len(data) > 4 and data[3] == 0x05:      # a register read request
            with self._lock:
                self.reads_sent += 1
                self._replies.append(reply(self.status))
        return len(data)

    def read(self, length=64, timeout_ms=120):
        time.sleep(0.01)
        with self._lock:
            if self._replies:
                return self._replies.pop(0)
        return TELEMETRY

    def close(self):
        pass


def wait_for(cond, secs=3.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


class Rejecting(unittest.TestCase):
    def setUp(self):
        self.old_state = dict(state)
        profiles.set_active(profiles.G7_PRO)

    def tearDown(self):
        state['config_wanted'] = False
        if getattr(self, 'thread', None):
            self.thread.join(3)
        state.clear()
        state.update(self.old_state)
        profiles.set_active(None)

    def _run(self):
        pad = RefusingPad()
        ctrl = {'id': 'g7', 'pid': g7.PID_AMZ_WIRED, 'product': 'GameSir-G7 Pro',
                'usb': {'bus': 1, 'address': 2, 'sysfs': '/fake'}}
        state.update(selected='g7', config_wanted=True, edit_profile=1, profile=1)
        patches = [patch.object(g7, 'open_device', return_value=pad),
                   patch.object(reader, '_rescan', return_value=[{'id': 'g7'}])]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.thread = threading.Thread(target=reader.read_session_g7usb, args=(ctrl,),
                                       daemon=True)
        self.thread.start()
        self.assertTrue(wait_for(lambda: state.get('config_claimed')))
        return pad

    def test_a_refusal_drops_the_queue_and_says_so(self):
        pad = self._run()
        control.request_regs([(0x01, 0x00, 0x20), (0x01, 0x20, 0x20)])
        self.assertTrue(wait_for(lambda: state.get('g7_rejecting')))
        self.assertEqual(state['config_status'], reader.G7_STATUS_REJECTING)
        self.assertEqual(state['config_phase'], 'claimed')
        self.assertTrue(state['config_claimed'])
        sent = pad.reads_sent
        time.sleep(0.8)                  # the pump used to resend 4 times a second
        self.assertEqual(pad.reads_sent, sent)

    def test_an_accepted_request_clears_it(self):
        pad = self._run()
        control.request_regs([(0x01, 0x00, 0x20)])
        self.assertTrue(wait_for(lambda: state.get('g7_rejecting')))
        pad.status = 0x00                # replugged / answering again
        control.request_regs([(0x01, 0x00, 0x20)])
        self.assertTrue(wait_for(lambda: not state.get('g7_rejecting')))
        self.assertEqual(state['config_status'], reader.G7_STATUS_CLAIMED)

    def test_release_clears_the_flag(self):
        self._run()
        control.request_regs([(0x01, 0x00, 0x20)])
        self.assertTrue(wait_for(lambda: state.get('g7_rejecting')))
        state['config_wanted'] = False
        self.thread.join(3)
        self.assertFalse(state.get('g7_rejecting'))


if __name__ == '__main__':
    unittest.main()
