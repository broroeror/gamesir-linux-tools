"""G7 SE firmware 6.64 reply framing; no USB access required."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vendors.gamesir.models.g7se import protocol as se

# Read reply captured on 3537:1069 descriptor 6.64 for request 0f 00 0b 05 04 01 00 00 37.
REPLY_664 = bytes.fromhex('10000a3c0501000037' + '00' * 31 + '4b4b4b4b00000132320002' + '00' * 13)


class SequenceEchoTests(unittest.TestCase):
    def test_630_requires_the_echoed_sequence(self):
        with patch.object(se, 'TESTED_DESCRIPTOR', 0x0630):
            self.assertFalse(se.reply_sequence_ok(REPLY_664, 0x0b))
            self.assertTrue(se.reply_sequence_ok(REPLY_664, 0x0a))

    def test_664_replies_carry_their_own_counter(self):
        with patch.object(se, 'TESTED_DESCRIPTOR', 0x0664):
            self.assertTrue(se.reply_sequence_ok(REPLY_664, 0x0b))
            self.assertIsNotNone(se.match_read(REPLY_664, 1, 0, 55))
            self.assertIsNone(se.match_read(REPLY_664, 2, 0, 55))

    def test_unknown_firmware_keeps_the_strict_check(self):
        with patch.object(se, 'TESTED_DESCRIPTOR', 0x0700):
            self.assertFalse(se.reply_sequence_ok(REPLY_664, 0x0b))


class Layout664Tests(unittest.TestCase):
    """Packets compared byte for byte with Nexus 2.5.8 captures on 1069/6.64."""

    def setUp(self):
        se.select(0x0664)

    def tearDown(self):
        se.select(0x0630)

    def write(self, captured_seq_free):
        return bytes.fromhex(captured_seq_free).ljust(64, b'\0')

    def test_rear_remaps_match_nexus(self):
        self.assertEqual(se.remap_write(0x76, 1, 0x00b3, se.remap_record(9, 0x00b3)),
                         self.write('0f00763c030100b30109'))          # L4 -> A
        self.assertEqual(se.remap_write(0x76, 1, 0x00c1, se.remap_record(10, 0x00c1)),
                         self.write('0f00763c030100c1010a'))          # R4 -> B
        self.assertEqual(se.remap_record(-1, 0x00b3), b'\x11')       # L4 default
        self.assertEqual(se.remap_record(-1, 0x00c1), b'\x12')       # R4 default

    def test_decode_treats_own_code_as_default(self):
        self.assertEqual(se.decode_remap(b'\x11', 0x00b3), -1)
        self.assertEqual(se.decode_remap(b'\x0b', 0x00b3), 11)       # X
        with self.assertRaises(ValueError):
            se.decode_remap(b'\x12', 0x00b3)                         # R4's code on L4
        with self.assertRaises(ValueError):
            se.decode_remap(b'\x04\x00\x00\x00\x00\x00\x01\x0f', 0x00b3)

    def test_rate_is_per_profile_and_matches_nexus(self):
        self.assertEqual(se.rate_write(0x0e, 1, b'\x02'), self.write('0f000e3c03010030010' + '2'))
        self.assertEqual(se.rate_banks(2), (2,))
        self.assertTrue(se.allowed_setting_read(1, 0x0030, 1))
        self.assertFalse(se.allowed_setting_read(1, 0x0036, 1))
        self.assertTrue(se.allowed_setting_read(1, 0x00b3, 1))
        self.assertFalse(se.allowed_setting_read(1, 0x00b3, 8))

    def test_only_the_captured_rates_are_offered(self):
        self.assertEqual(se.POLL_RATES, ('500 Hz', '1000 Hz'))
        self.assertEqual([se.decode_rate(bytes((c,))) for c in (1, 2)], [0, 1])
        with self.assertRaises(ValueError):
            se.decode_rate(b'\x00')                 # 250 Hz was never captured on 6.64
        with self.assertRaises(ValueError):
            se.rate_write(1, 1, b'\x00')

    def test_app_guard_accepts_only_these_writes(self):
        ok = se.remap_write(5, 2, 0x00c1, b'\x05')
        self.assertTrue(se.allowed_app_request(ok))
        bad = bytearray(ok); bad[9] = 0x20                           # unknown target
        self.assertFalse(se.allowed_app_request(bytes(bad)))
        self.assertFalse(se.allowed_app_request(self.write('0f00053c030100ba0101')))

    def test_front_button_slots_match_the_bank3_test(self):
        # tools/g7se_write_test_664.py: A->B, Dpad Up->Y and Menu->A each changed
        # exactly their two bytes and restored byte-exact.
        self.assertEqual(se.remap_len(0x007a), 2)
        self.assertEqual(se.remap_len(0x00b3), 1)
        self.assertEqual(se.remap_write(9, 3, 0x007a, se.remap_record(0x0a, 0x007a)),
                         self.write('0f00093c0303007a02010a'))
        self.assertEqual(se.remap_record(-1, 0x0042), b'\0\0')
        self.assertEqual(se.decode_remap(b'\0\0', 0x0042), -1)
        self.assertEqual(se.decode_remap(b'\x01\x0c', 0x0042), 0x0c)
        for bad in (b'\x02\x0c', b'\x01\x7f', b'\x0c'):
            with self.assertRaises(ValueError):
                se.decode_remap(bad, 0x0042)
        self.assertTrue(se.allowed_setting_read(1, 0x00a4, 2))
        self.assertFalse(se.allowed_setting_read(1, 0x00a4, 1))
        self.assertTrue(se.allowed_app_request(self.write('0f00093c030100a4020109')))
        self.assertFalse(se.allowed_app_request(self.write('0f00093c030100a5020109')))  # off-slot

    def test_gip_rumble_is_allowed_only_in_its_exact_form(self):
        # Same 13-byte GIP rumble xpad sends; grips and both trigger motors were
        # felt on the pad (trigger_rumble_test.py, 2026-10-17).
        self.assertTrue(se.allowed_app_request(se.rumble_packet(5, 192, 0)))
        self.assertTrue(se.allowed_app_request(se.rumble_packet(5, 0, 0, 192, 0)))  # LT
        self.assertTrue(se.allowed_app_request(se.rumble_packet(5, 0, 0)))       # stop
        bad = bytearray(se.rumble_packet(5, 192, 0)); bad[6] = 101
        self.assertFalse(se.allowed_app_request(bytes(bad)))                    # > 100 %
        bad = bytearray(se.rumble_packet(5, 192, 0)); bad[10] = 0xff
        self.assertFalse(se.allowed_app_request(bytes(bad)))                    # duration
        self.assertTrue(se.allowed_setting_read(1, 0x0022, 1))
        self.assertFalse(se.allowed_app_request(se.rumble_packet(0, 192, 0)))    # seq 0
        se.select(0x0630)
        self.assertFalse(se.allowed_app_request(se.rumble_packet(5, 192, 0)))

    def test_trigger_remaps_trajectory_and_hair(self):
        # tools/g7se_write_test_664.py on bank 3: each changed only its own bytes.
        self.assertEqual(dict(se.REMAP_SLOTS)['LT'], 0x00d3)
        self.assertEqual(se.remap_record(0x09, 0x00d3), b'\x01\x09')        # LT -> A
        self.assertEqual(se.remap_record(0x13, 0x007a), b'\x01\x13')        # A -> LT
        self.assertTrue(se.allowed_app_request(self.write('0f00053c0301013d0101')))
        self.assertTrue(se.allowed_app_request(self.write('0f00053c030100d80181')))
        self.assertTrue(se.allowed_app_request(self.write('0f00053c030100f40182')))
        self.assertTrue(se.allowed_app_request(self.write('0f00053c030100d80101')))  # factory
        self.assertFalse(se.allowed_app_request(self.write('0f00053c030100d80183')))

    def test_backup_restore_plan(self):
        import backup, controller_profile as ctrl
        from gs_state import state
        ctrl.apply_g7se_layout()
        image = FullView664Tests.BANK1.hex()
        data = {'schema': 3, 'format': backup.SE_FORMAT, 'device': ctrl.G7_SE.name,
                'descriptor': '6.64', 'profiles': {'1': {'image': image}}, 'lighting': {}}
        with patch.object(ctrl, 'active', return_value=ctrl.G7_SE):
            plan = backup._se_restore_plan(data)
            fields = dict(plan[1])
            self.assertEqual(fields[0x013f], b'\x0a')                       # LS dz min
            self.assertEqual(fields[0x00b3], b'\x11')                       # L4 default
            self.assertEqual(len(fields[0x0144]), 10)
            self.assertNotIn(0x0032, fields)                                # unverified
            bad = dict(data, descriptor='6.30')
            with self.assertRaises(ValueError):
                backup._se_restore_plan(bad)
            broken = bytearray(FullView664Tests.BANK1); broken[0x013f] = 200
            with self.assertRaises(ValueError):
                backup._se_restore_plan(dict(data, profiles={'1': {'image': broken.hex()}}))
        se.select(0x0630)
        ctrl.apply_g7se_layout()
        se.select(0x0664)

    def test_630_layout_is_unchanged(self):
        se.select(0x0630)
        self.assertEqual((se.PID, se.POLL_RATE, se.REMAP_LEN), (0x1010, 0x0036, 8))
        self.assertEqual(se.rate_banks(2), (1, 2, 3, 4))
        self.assertEqual(se.remap_record(-1), bytes(8))
        self.assertFalse(se.select(0x0700))
        self.assertEqual(se.TESTED_DESCRIPTOR, 0x0630)


class FullView664Tests(unittest.TestCase):
    """Read-only whole-bank view: 6.64 banks decode with the G7 Pro map."""

    BANK1 = bytes.fromhex((Path(__file__).parent / 'fixtures' / 'g7se_664_bank1.hex')
                          .read_text().replace('\n', ''))

    def setUp(self):
        se.select(0x0664)

    def tearDown(self):
        se.select(0x0630)

    def test_view_reads_cover_the_bank_and_pass_the_guard(self):
        reqs = se.view_requests(1)
        self.assertEqual(sum(ln for _b, _a, ln in reqs), se.PROFILE_SIZE)
        self.assertTrue(all(ln <= se.READ_CHUNK for _b, _a, ln in reqs))
        for bank, addr, ln in reqs:
            self.assertTrue(se.allowed_setting_read(bank, addr, ln))
            self.assertTrue(se.allowed_app_request(
                se.nexus_request(1, 0x05, bytes((0x04, bank, addr >> 8, addr & 0xff, ln)))))
        self.assertFalse(se.allowed_setting_read(4, 0, se.READ_CHUNK))      # not a profile
        self.assertFalse(se.allowed_setting_read(1, 1, se.READ_CHUNK))      # off-grid

    def test_only_verified_settings_are_writable(self):
        w = lambda hexstr: bytes.fromhex(hexstr).ljust(64, b'\0')
        self.assertTrue(se.allowed_app_request(w('0f00053c0303013f0114')))      # LS dz min 20
        self.assertTrue(se.allowed_app_request(w('0f00053c0301015f0105')))      # RS dz min 5
        self.assertTrue(se.allowed_app_request(w('0f00053c030200eb010f')))      # RT dz min 15
        self.assertTrue(se.allowed_app_request(w('0f00053c03010152 0101'.replace(' ', ''))))
        self.assertFalse(se.allowed_app_request(w('0f00053c0301013f0165')))     # 101 %
        self.assertFalse(se.allowed_app_request(w('0f00053c03010152 0102'.replace(' ', ''))))
        self.assertFalse(se.allowed_app_request(w('0f00053c030100320101')))     # resolution
        self.assertFalse(se.allowed_app_request(w('0f00053c030100240101')))     # Force/Sync
        self.assertFalse(se.allowed_app_request(w('0f00053c0304013f0114')))     # bank 4
        self.assertFalse(se.allowed_app_request(w('0f00053c0301013f021414')))   # wrong length
        self.assertTrue(se.allowed_app_request(w('0f00053c030101440a' + '00640000394080' + '80c6bf')))
        self.assertFalse(se.allowed_app_request(w('0f00053c030101440a' + '04640000394080' + '80c6bf')))

    def test_settings_write_matches_the_tested_packets(self):
        # write_test_664.py sent exactly these and read each one back byte-exact.
        self.assertEqual(se.settings_write(7, 3, 0x013f, b'\x14'),
                         bytes.fromhex('0f00073c0303013f0114').ljust(64, b'\0'))
        self.assertEqual(se.settings_write(7, 3, 0x0020, b'\x32'),
                         bytes.fromhex('0f00073c030300200132').ljust(64, b'\0'))
        for bank, address, length in [(1, 0x0144, 10), (2, 0x0153, 1), (3, 0x00dc, 10)]:
            self.assertTrue(se.allowed_setting_read(bank, address, length))
        self.assertFalse(se.allowed_setting_read(1, 0x0144, 4))

    def test_bank_values_pass_their_own_validators(self):
        # Reading back a factory or Nexus-written bank must never be refused.
        for address, (length, valid) in se.SETTINGS.items():
            self.assertTrue(valid(self.BANK1[address:address + length]), hex(address))

    def test_630_has_no_full_view(self):
        se.select(0x0630)
        self.assertFalse(se.FULL_VIEW)
        self.assertEqual(se.SETTINGS, {})
        self.assertFalse(se.allowed_setting_read(1, 0, se.READ_CHUNK))

    def test_stitch_and_decode_with_the_g7_pro_map(self):
        from vendors.gamesir.models.g7pro import protocol as g7
        parts = {off: self.BANK1[off:off + ln] for _b, off, ln in se.view_requests(1)}
        blob = se.stitch_view(1, lambda bank, off: parts.get(off))
        self.assertEqual(blob, self.BANK1)
        self.assertIsNone(se.stitch_view(1, lambda bank, off: None))
        p = g7.decode_profile(blob.ljust(g7.PROFILE_BLOB_SIZE, b'\0'))
        self.assertEqual((p['vib_l'], p['vib_r'], p['vib_trigger_l'], p['vib_trigger_r']),
                         (75, 75, 75, 75))
        self.assertEqual((p['st_dz_min'], p['st_dz_max'], p['rs_dz_min'], p['rs_dz_max']),
                         (10, 100, 10, 100))
        self.assertEqual((p['lt_dz_min'], p['lt_dz_max'], p['rt_dz_min'], p['rt_dz_max']),
                         (5, 95, 5, 95))
        self.assertEqual(p['st_curve']['points'], [[42, 64], [113, 128], [184, 191]])
        self.assertEqual(p['st_sensitivity'], 50)


class HeLayoutTests(unittest.TestCase):
    """G7 HE 6.64 rates and 2-byte rear remap slots verified against Nexus pcaps."""

    def setUp(self):
        self.assertTrue(se.select_he(0x0664))

    def tearDown(self):
        se.select(0x0630)

    def test_250hz_rate_and_2byte_rear_remaps_match_captures(self):
        self.assertEqual(se.POLL_RATES, ('250 Hz', '500 Hz', '1000 Hz'))
        self.assertEqual([se.decode_rate(bytes((c,))) for c in (0, 1, 2)], [0, 1, 2])
        self.assertEqual(se.rate_write(0x10, 4, b'\x00'),
                         bytes.fromhex('0f00103c030400300100').ljust(64, b'\0'))
        self.assertEqual(se.REMAP_SLOTS, (('L4', 0x00b2), ('R4', 0x00c0)))
        self.assertEqual((se.remap_len(0x00b2), se.remap_len(0x00c0)), (2, 2))
        self.assertEqual(se.decode_remap(b'\x00\x00', 0x00c0), -1)   # Bank 2 unbound R4
        self.assertEqual(se.decode_remap(b'\x01\x11', 0x00b2), -1)   # L4 factory self-code
        self.assertEqual(se.decode_remap(b'\x01\x12', 0x00c0), -1)   # R4 factory self-code
        self.assertEqual(se.decode_remap(b'\x01\x0b', 0x00c0), 0x0b) # R4 -> X
        with self.assertRaises(ValueError):
            se.decode_remap(b'\x01\x12', 0x00b2)                     # R4 code on L4
        pkt = se.remap_write(0xf1, 2, 0x00c0, se.remap_record(0x0b, 0x00c0))
        self.assertEqual(pkt, bytes.fromhex('0f00f13c030200c002010b').ljust(64, b'\0'))
        self.assertTrue(se.allowed_app_request(pkt))
        self.assertEqual(se.remap_record(-1, 0x00c0), b'\x00\x00')
        self.assertTrue(se.allowed_app_request(se.remap_write(0xf2, 2, 0x00c0, b'\x00\x00')))

    def test_select_clears_he_remap_self(self):
        se.select(0x0664)
        self.assertEqual(se.REMAP_SELF, {})
        se.select(0x0630)
        self.assertEqual(se.REMAP_SELF, {})


if __name__ == '__main__':
    unittest.main()
