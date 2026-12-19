"""Controller selection and edition boundaries; no USB access required."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import controller_profile as profiles
import doctor
import reader
from gs_state import state
from vendors.gamesir.models.g7pro import protocol as g7
from vendors.gamesir.models.supernova import protocol as supernova


def controller(name, pid, product='GameSir-G7 Pro'):
    return {'id': name, 'pid': pid, 'product': product, 'nodes': []}


class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.old_state = dict(state)
        state.update(selected=None, driving=None)

    def tearDown(self):
        state.clear()
        state.update(self.old_state)

    def test_wuchang_wired_and_dongle_are_configurable(self):
        self.assertIs(profiles.detect_one(0x10a7, 'GameSir-G7 Pro'), profiles.G7_PRO)
        self.assertEqual(g7.edition_name(0x10a7), 'Wuchang Edition (wired)')
        self.assertTrue(g7.connection_kind(0x10a7))
        self.assertIs(profiles.detect_one(0x10a8, 'GameSir-G7 Pro'), profiles.G7_PRO)
        self.assertEqual(g7.edition_name(0x10a8), 'Wuchang Edition (dongle)')
        self.assertFalse(g7.connection_kind(0x10a8))
        self.assertIn(0x10a8, g7.CONFIG_PIDS)
        # Native mode keeps its gate.
        self.assertIs(profiles.detect_one(0x1022, 'GameSir-G7 Pro'), profiles.G7_NATIVE)
        self.assertEqual(profiles.G7_NATIVE.write_style, 'none')

    def test_wuchang_1000hz_receiver_is_named_not_configured(self):
        self.assertIs(profiles.detect_one(0x10a9, 'GameSir-G7 Pro'), profiles.G7_PRO_LOCKED)
        self.assertEqual(profiles.G7_PRO_LOCKED.write_style, 'none')
        self.assertNotIn(0x10a9, g7.CONFIG_PIDS)
        self.assertEqual(g7.LOCKED_MODES[0x10a9][1], 'Home + Share')

    def test_unknown_g7_pro_edition_is_tried_by_name(self):
        # #72: an unreported id that calls itself a G7 Pro is an untested edition
        self.assertTrue(g7.is_candidate(0x10f1, 'GameSir-G7 Pro'))
        self.assertIs(profiles.detect_one(0x10f1, 'GameSir-G7 Pro'), profiles.G7_PRO)
        with patch.object(reader, '_probe_live', return_value=True):
            label = reader._label(dict(controller('new', 0x10f1), port='1-1', bcd=0x0100))
        self.assertEqual(label['name'], 'G7 Pro (untested edition)')
        # never: known ids, other models, the 8K, or a nameless device
        for pid, product in ((0x10ba, 'GameSir-G7 Pro'), (0x1022, 'GameSir-G7 Pro'),
                             (0x10a9, 'GameSir-G7 Pro'), (0x1004, 'GameSir-G7 Pro'),
                             (0x10f1, 'GameSir-G7 Pro 8K'), (0x10f1, 'GameSir-G7 SE'),
                             (0x10f1, ''), (0x10f1, None)):
            with self.subTest(pid=hex(pid), product=product):
                self.assertFalse(g7.is_candidate(pid, product))
        self.assertIsNone(profiles.detect_one(0x10f1, 'GameSir-T4 Kaleid'))

    def test_black_yellow_edition_is_configurable(self):
        for pid, wired in ((0x106a, True), (0x106b, False)):
            self.assertIs(profiles.detect_one(pid, 'GameSir-G7 Pro'), profiles.G7_PRO)
            self.assertIn(pid, g7.CONFIG_PIDS)
            self.assertEqual(g7.connection_kind(pid), wired)

    def test_zenless_wired_and_dongle_are_configurable(self):
        for pid, wired in ((0x105d, True), (0x105e, False)):
            self.assertIs(profiles.detect_one(pid, 'GameSir-G7 Pro'), profiles.G7_PRO)
            self.assertIn(pid, g7.CONFIG_PIDS)
            self.assertEqual(g7.connection_kind(pid), wired)
        self.assertEqual(g7.edition_name(0x105d), 'Zenless Zone Zero (wired)')
        self.assertEqual(g7.UNCONFIRMED_PIDS, ())

    def test_plain_white_8k_is_recognised(self):
        name = 'Xbox 360 Controller for Windows'
        self.assertIs(profiles.detect_one(0x0913, name), profiles.G7_8K)
        self.assertIs(profiles.detect_one(0x0914, name), profiles.G7_8K)
        self.assertIn(0x0913, profiles.G7_8K.wired_products)
        self.assertNotIn(0x0914, profiles.G7_8K.wired_products)

    def test_8k_paddle_self_codes_read_as_default(self):
        slots = dict(profiles.G7_8K.REMAP_SLOTS)
        self.assertEqual({n: profiles.G7_8K.REMAP_DEFAULTS[slots[n]] for n in ('R4', 'L5', 'R5')},
                         {'R4': 0x12, 'L5': 0x1f, 'R5': 0x20})
        self.assertEqual(profiles.G7_8K.REMAP_DEFAULTS[slots['L4']], 0x11)

    def test_native_g7_button_order_matches_physical_presses(self):
        # Owner pressed A/B/X/Y, LB/RB, View/Menu, LS/RS in native mode.
        keys = set(range(0x130, 0x13f))  # descriptor also advertises unused BTN_C
        mapping, layout = reader._key_map(keys, g7.PID_NATIVE)
        measured = (0x130, 0x131, 0x133, 0x134, 0x136, 0x137,
                    0x13a, 0x13b, 0x13d, 0x13e)
        self.assertEqual([mapping[c] for c in measured],
                         ['a', 'b', 'x', 'y', 'lb', 'rb', 'view', 'menu', 'ls', 'rs'])
        self.assertEqual(layout, 'standard')
        self.assertEqual(reader._key_map(keys)[1], 'sequential')
        self.assertEqual(reader._key_map(keys, 0x1082)[1], 'sequential')

    def test_g7se_664_gip_configures_and_fallbacks_follow_the_product(self):
        product = 'GameSir-G7 SE Controller for Xbox'
        self.assertIs(profiles.detect_one(0x1069, product), profiles.G7_SE)
        for pid in (0x10a0, 0x1082):
            self.assertIs(profiles.detect_one(pid, product), profiles.G7_SE_OTHER)
        self.assertEqual(profiles.G7_SE_OTHER.write_style, 'none')
        self.assertIs(profiles.detect_one(0x1082, 'GameSir-K1 Controller for Xbox'),
                      profiles.KALEID_OTHER)
        self.assertIs(profiles.detect_one(0x1082, None), profiles.KALEID_OTHER)

    def test_wired_controller_wins_over_input_only_receiver_without_hid_probe(self):
        receiver = controller('receiver', 0x1022)
        wired = controller('wired', 0x10a7)
        with patch.object(reader, 'has_live_pad') as probe:
            self.assertIs(reader._pick_selected([receiver, wired]), wired)
            probe.assert_not_called()

    def test_explicit_selection_of_input_only_receiver_is_respected(self):
        receiver = controller('receiver', 0x10a8)
        wired = controller('wired', 0x10a7)
        state['selected'] = 'receiver'
        self.assertIs(reader._pick_selected([receiver, wired]), receiver)

    def test_legacy_live_selection_order_and_empty_dongle_fallback_remain(self):
        cyclone = controller('cyclone', 0x100b, 'GameSir-Cyclone 2')
        eight_k = controller('8k', 0x10c7, 'GameSir-G7 Pro 8K PC')
        tarantula = controller('tarantula', 0x103d, 'GameSir-Tarantula Pro')
        with patch.object(reader, '_probe_live', return_value=True):
            for first, second in ((cyclone, eight_k), (eight_k, cyclone), (tarantula, eight_k)):
                self.assertIs(reader._pick_selected([first, second]), first)
        with patch.object(reader, '_probe_live', side_effect=lambda c: c is eight_k):
            self.assertIs(reader._pick_selected([cyclone, eight_k]), eight_k)
        with patch.object(reader, '_probe_live', return_value=False):
            self.assertIs(reader._pick_selected([cyclone, eight_k]), cyclone)

    def test_super_nova_dongle_is_configurable_and_wired_is_input_only(self):
        # The dongle names itself only "GameSir-Dongle"; the session checks the
        # device type, so detection must not depend on the product string.
        for product in ('GameSir-Dongle', None):
            self.assertIs(profiles.detect_one(0x103e, product), profiles.SUPER_NOVA)
        self.assertEqual(supernova.CONFIG_PIDS, (0x103e,))
        self.assertIs(profiles.detect_one(0x100e, 'GameSir Super Nova'),
                      profiles.SUPER_NOVA_OTHER)
        self.assertEqual(supernova.identity_name(0x100e), 'wired')
        self.assertEqual(profiles.SUPER_NOVA_OTHER.write_style, 'none')
        self.assertEqual(profiles.SUPER_NOVA_OTHER.profile_banks, ())
        # Its neighbour stays the Tarantula: adjacency is not identity.
        self.assertIs(profiles.detect_one(0x103d, 'GameSir-Tarantula Pro'),
                      profiles.TARANTULA_PRO_8K)

    def test_super_nova_profile_maps_exactly_the_four_verified_features(self):
        p = profiles.SUPER_NOVA
        self.assertEqual(p.write_style, 'supernova')
        self.assertEqual(p.transport, 'hidraw_cmd')   # not a claiming session
        self.assertFalse(p.software_profile_switch)
        for f in ('VIB_L', 'VIB_R', 'ST_DZ_MIN', 'RS_DZ_MIN', 'LT_DZ_MIN', 'RT_DZ_MIN'):
            self.assertIsNotNone(getattr(p, f), f)
        for f in ('ST_DZ_MAX', 'ST_ADZ_MIN', 'ST_CURVE', 'ST_TRAJ', 'LT_DZ_MAX',
                  'LT_ADZ_MIN', 'LT_CURVE', 'LT_HAIR', 'POLL_RATE'):
            self.assertIsNone(getattr(p, f), f)
        self.assertEqual((p.lighting_style, p.has_motion, p.has_macros, p.POLL_RATES),
                         ('none', False, False, ()))
        self.assertEqual([n for n, _ in p.REMAP_SLOTS], [n for n, _ in supernova.REMAP_SOURCES])

    def test_wired_super_nova_does_not_steal_selection_from_a_configurable_pad(self):
        nova = controller('nova', 0x100e, 'GameSir Super Nova')
        wired = controller('wired', 0x10a7)
        self.assertIs(reader._pick_selected([nova, wired]), wired)

    def test_shared_or_foreign_pids_do_not_gain_configuration_access(self):
        self.assertIsNone(profiles.detect_one(0x1004, 'GameSir T4 Kaleid'))
        self.assertIsNone(profiles.detect_one(0x1004, None))
        self.assertIs(profiles.detect_one(0x1004, 'GameSir-G7 Pro'), profiles.G7_PRO)
        for pid in (0x100f, 0x1010):
            self.assertNotIn(pid, g7.CONFIG_PIDS)
        self.assertIs(profiles.detect_one(0x0575, 'GameSir-Cyclone 2'), profiles.CYCLONE)
        self.assertIs(profiles.detect_one(0x0575, 'Gamepad'), profiles.G7_8K)

    def test_g7_he_is_named_and_offers_se_family_configuration(self):
        """3537:1065 is a real product with its own identity. It configures over
        the G7 SE family channel on firmware 6.64, but must not join g7pro's
        CONFIG_PIDS/NEEDS_USB sets or doctor's G7 SE labelling."""
        product = 'GameSir-G7 HE Controller for Xbox'
        self.assertIs(profiles.detect_one(0x1065, product), profiles.G7_HE)
        self.assertIs(profiles.detect_one(0x1065, None), profiles.G7_HE)
        self.assertEqual(profiles.G7_HE.write_style, 'g7se')
        self.assertEqual(profiles.G7_HE.profile_banks, (1, 2, 3, 4))
        self.assertEqual(profiles.G7_HE.wired_products, (0x1065,))
        self.assertFalse(profiles.G7_HE.has_battery)
        # Its channel belongs to the SE family, not to g7pro's framing sets,
        # and NEEDS_USB feeds the G7 Pro/Kaleid verdict text, not doctor's
        # access-status loop (which learns about the HE via _se.HE_PIDS).
        self.assertNotIn(0x1065, g7.CONFIG_PIDS)
        self.assertNotIn(0x1065, doctor.NEEDS_USB)
        self.assertIn(0x1065, doctor.USB_IDENTITIES)

    def test_tarantula_profile_properties(self):
        self.assertIs(profiles.detect_one(0x103d, 'GameSir-Tarantula Pro'), profiles.TARANTULA_PRO_8K)
        self.assertIn(0x103d, profiles.TARANTULA_PRO_8K.usb_products)
        self.assertIn(0x103d, profiles.TARANTULA_PRO_8K.wired_products)
        # newer units / MenaRD edition (#73), with the PC-mode product string
        self.assertIs(profiles.detect_one(0x10ff, 'Xbox 360 Controller for Windows'),
                      profiles.TARANTULA_PRO_8K)
        self.assertIn(0x10ff, profiles.TARANTULA_PRO_8K.wired_products)
        self.assertNotIn(0x103c, profiles.TARANTULA_PRO_8K.usb_products)
        self.assertFalse(profiles.TARANTULA_PRO_8K.has_battery)

    def test_tarantula_enhanced_report_decodes_c_and_t_buttons_and_omits_battery(self):
        from vendors.gamesir.enhanced import parse_enhanced
        old_prof = profiles.active() if profiles.is_recognized() else None
        try:
            profiles.set_active(profiles.TARANTULA_PRO_8K)
            pkt = [0] * 64
            pkt[0] = 0x12
            pkt[1:5] = [128, 128, 128, 128]
            pkt[5] = 0x0f
            pkt[35] = 0x01
            pkt[36] = 42
            pkt[60] = 0x01 | 0x02 | 0x08 | 0x10 | 0x20
            pkt[61] = 0x7f
            pkt[63] = 0xff  # RT analog (does not trigger C/T buttons)
            parsed = parse_enhanced(pkt)
            for k in ('home', 'share', 'l4', 'r4', 'm',
                      'c1', 'c2', 'c3', 'c4', 't1', 't2', 't3'):
                self.assertTrue(parsed[k], k)
            self.assertFalse(parsed['l5'])
            self.assertFalse(parsed['r5'])
            self.assertEqual(parsed['battery'], 0)
            self.assertFalse(parsed['charging'])
        finally:
            profiles.set_active(old_prof)

    def test_8k_charging_flag_in_byte_30_or_35(self):
        """#89: the Aimlabs 8K flags charging only in byte 30 bit 4; the Nioh
        sets byte 35 too. The Cyclone 2 keeps reading byte 35 alone."""
        from vendors.gamesir.enhanced import parse_enhanced
        old_prof = profiles.active() if profiles.is_recognized() else None

        def charging(prof, b30, b35):
            profiles.set_active(prof)
            pkt = [0] * 64
            pkt[0], pkt[5], pkt[30], pkt[35], pkt[36] = 0x12, 0x0f, b30, b35, 96
            return parse_enhanced(pkt)['charging']
        try:
            self.assertTrue(charging(profiles.G7_8K, 0x1b, 0))     # Aimlabs, charging
            self.assertFalse(charging(profiles.G7_8K, 0x0a, 0))    # Aimlabs, battery
            self.assertTrue(charging(profiles.G7_8K, 0x1a, 1))     # Nioh, docked
            self.assertFalse(charging(profiles.G7_8K, 0x0a, 0))    # Nioh, lifted
            self.assertFalse(charging(profiles.CYCLONE, 0x1b, 0))  # unchanged
            self.assertTrue(charging(profiles.CYCLONE, 0x00, 1))
        finally:
            profiles.set_active(old_prof)

    def test_tarantula_remap_slots_and_defaults_cover_all_buttons(self):
        from bridge import GamesirBridge
        prof = profiles.TARANTULA_PRO_8K
        names = [n for n, _a in prof.REMAP_SLOTS]
        for expected in ('Dpad Up', 'Dpad Down', 'Dpad Left', 'Dpad Right',
                         'LB', 'RB', 'LS', 'RS', 'A', 'B', 'X', 'Y',
                         'L4', 'R4', 'C1', 'C2', 'C3', 'C4',
                         'T1', 'T2', 'T3', 'LT', 'RT', 'View', 'Menu', 'Share'):
            self.assertIn(expected, names)
        old_prof = profiles.active() if profiles.is_recognized() else None
        try:
            profiles.set_active(prof)
            state.update(connected=True, profile=1, edit_profile=1,
                         selected='tar', driving='tar', controller=prof.short)
            b = GamesirBridge()
            b._apply_profile(prof)
            self.assertFalse(b.hasBattery)
            vals = {addr: [0] * ln for addr, ln in prof.read_fields()}
            for _n, addr in prof.REMAP_SLOTS:
                def_code = prof.REMAP_DEFAULTS.get(addr)
                vals[addr] = [0x01, def_code] if def_code is not None else [0x00, 0x00]
            cfg_out = b._build_config(vals)
            for n in names:
                self.assertEqual(cfg_out['remap'][n], -1, f'{n} factory self-code should decode as Default (-1)')
            b.setRemapCode('T1', -1)
            self.assertEqual(b._pending[(1, 0x04a8)]['data'], [0x01, 0x23, 0, 0])
            b.setRemapCode('C1', -1)
            self.assertEqual(b._pending[(1, 0x0204)]['data'], [0x01, 0x1f, 0, 0])
            b.setRemapCode('A', -1)
            self.assertEqual(b._pending[(1, 0x007a)]['data'], [0x00, 0x00, 0, 0])
            # a rebind replaces a key combo set in GameSir's app (#47)
            b.setRemapCode('L4', 0x9a)
            self.assertEqual(b._pending[(1, 0x00b2)]['data'], [0x01, 0x9a, 0, 0])
            slot_map = dict(prof.REMAP_SLOTS)
            b.setRemapCode('LT', -1)
            self.assertEqual(b._pending[(1, slot_map['LT'])]['data'], [0x00, 0x00, 0, 0])
            b.setRemapCode('RT', -1)
            self.assertEqual(b._pending[(1, slot_map['RT'])]['data'], [0x00, 0x00, 0, 0])
        finally:
            profiles.set_active(old_prof)


if __name__ == '__main__':
    unittest.main()
