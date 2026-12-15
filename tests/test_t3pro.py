"""Original Tarantula Pro: the dongle id is the Super Nova's too, so nothing but
device_info may reach a pad that has not reported the right device type."""
import unittest
from unittest import mock

from vendors.gamesir.models.supernova import protocol as supernova
from vendors.gamesir.models.t3pro import protocol as p

T3_TYPE = p.DEVICE_TYPE_ID
T3_INFO = bytes([T3_TYPE, 2, 6, 1, 2, 3, 4, 5, 6, 80, 0])


class FakePad:
    """os-level hidraw stand-in: answers like a pad and records what it was sent."""

    def __init__(self, device_type, silent=False, info=None):
        self.silent = silent
        self.info = bytes([device_type]) + T3_INFO[1:] if info is None else info
        self.sent, self.queue, self.open = [], [], True

    def write(self, pkt):
        self.sent.append((pkt[2], pkt[3]))
        if self.silent:
            return
        body = self.info if pkt[2:4] == b'\x0a\x01' \
            else bytes(pkt[4:pkt[1] + 1]) + bytes(20)
        self.queue.append((bytes([6, 3 + len(body), pkt[2], pkt[3]]) + body).ljust(64, b'\0'))

    def read(self):
        if not self.queue:
            raise BlockingIOError
        return self.queue.pop(0)


class Tarantulas(unittest.TestCase):
    def setUp(self):
        self.pads = {}
        for target, new in {
                'os.open': lambda path, flags: path,
                'os.write': lambda fd, pkt: self.pads[fd].write(pkt),
                'os.read': lambda fd, n: self.pads[fd].read(),
                'os.close': lambda fd: setattr(self.pads[fd], 'open', False)}.items():
            patcher = mock.patch.object(p.os, target.split('.')[1], new)
            patcher.start()
            self.addCleanup(patcher.stop)
        if not hasattr(p.os, 'O_NONBLOCK'):
            patcher = mock.patch.object(p.os, 'O_NONBLOCK', 0, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(p, 'find_nodes', lambda: list(self.pads))
        patcher.start()
        self.addCleanup(patcher.stop)

    def pad(self, device_type=T3_TYPE, node='/dev/hidraw0', **kw):
        self.pads[node] = FakePad(device_type, **kw)
        return self.pads[node]

    def test_a_super_nova_is_only_ever_asked_who_it_is(self):
        nova = self.pad(supernova.DEVICE_TYPE_ID)
        calls = (lambda t: t.save(), lambda t: t.set_light_param(50, 50, 1),
                 lambda t: t.set_key_mapping('A', ['B']), lambda t: t.set_vibrate_level(50, 50),
                 lambda t: t.clear_macro('L4'), lambda t: t.set_gamepad_state_report(1),
                 lambda t: t.vibrate_test(200, 200), lambda t: t.set_layout(2),
                 lambda t: t.get_light_param(), lambda t: t.dump())
        for call in calls:
            with p.Tarantula('/dev/hidraw0', timeout=0.01) as t:
                with self.assertRaises(p.NotATarantulaPro):
                    call(t)
        with self.assertRaises(p.NotATarantulaPro):
            p.open_pad(timeout=0.01)
        self.assertEqual(set(nova.sent), {p.DEVICE_INFO})
        self.assertFalse(nova.open)

    def test_an_empty_reply_is_not_taken_for_type_zero(self):
        for info in (bytes(11), b'', T3_INFO[:5], bytes([0, 2, 6]) + bytes(8),
                     bytes(3) + T3_INFO[3:]):
            pad = self.pad(info=info)
            with self.subTest(info=info.hex()), self.assertRaises(p.NoReply):
                p.open_pad(timeout=0.01)
            self.assertEqual(set(pad.sent), {p.DEVICE_INFO})

    def test_battery_is_a_percentage_or_unknown(self):
        for raw, want in ((0, 0), (80, 80), (100, 100), (0xFF, None)):
            self.pad(info=T3_INFO[:9] + bytes([raw, 0]))
            with p.open_pad(timeout=0.01) as t:
                self.assertEqual(t.device_info()['battery'], want)

    def test_a_silent_pad_gets_nothing_but_the_question(self):
        pad = self.pad(silent=True)
        with self.assertRaises(p.NoReply):
            p.open_pad(timeout=0.01)
        self.assertEqual(set(pad.sent), {p.DEVICE_INFO})

    def test_a_confirmed_pad_is_written_and_asked_once_per_connection(self):
        pad = self.pad()
        with p.open_pad(timeout=0.01) as t:
            t.set_light_param(50, 50, 1)
            t.save()
        self.assertEqual(pad.sent, [p.DEVICE_INFO, (0x07, 0x01), (0x08, 0x03)])

    def test_the_right_dongle_is_picked_next_to_a_super_nova(self):
        nova = self.pad(supernova.DEVICE_TYPE_ID, '/dev/hidraw0')
        self.pad(node='/dev/hidraw1')
        with p.open_pad(timeout=0.01) as t:
            self.assertEqual(t.path, '/dev/hidraw1')
        self.assertEqual(nova.sent, [p.DEVICE_INFO])

    def test_commands_off_the_allowlist_are_refused(self):
        with self.assertRaises(p.ProtocolError):
            p.frame(0x0B, 0x01)

    def test_the_recorded_type_is_not_the_super_novas(self):
        self.assertNotEqual(p.DEVICE_TYPE_ID, supernova.DEVICE_TYPE_ID)

    def test_outputs_round_trip(self):
        for kind, names in (('pad', ['A', 'LB']), ('kb', ['LCTRL', 'A', 'F5']),
                            ('mouse', ['LEFT', 'WHEEL_UP']), ('media', ['VOLUP'])):
            self.assertEqual(p.decode_output(*p.encode_output(kind, names)), (kind, names))


if __name__ == '__main__':
    unittest.main()
