"""Shared 8K resolution: GameSir Connect's Royal2 USB capture, profile 1."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QTimer
from PySide6.QtGui import QGuiApplication

import backup
import controller_profile as profiles
from bridge import GamesirBridge, control, state


class SharedResolutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.addCleanup(profiles.set_active, profiles.active() if profiles.is_recognized() else None)
        self.prof = profiles.G7_8K
        profiles.set_active(self.prof)
        self.state = patch.dict(state, profile=1, edit_profile=1)
        self.state.start()
        self.addCleanup(self.state.stop)
        self.bridge = GamesirBridge()
        self.addCleanup(self.bridge.deleteLater)
        for timer in self.bridge.findChildren(QTimer):
            timer.stop()
        self.bridge._loaded_profile = 1
        self.bridge._config_generation = control.generation()
        self.values = {addr: [0] * n for addr, n in self.prof.read_fields()}
        self.values.update({addr: [0, 0] for _, addr in self.prof.REMAP_SLOTS})

    def test_connect_values_read_stage_and_revert(self):
        for bits, code in [(9, 3), (10, 2), (11, 1), (12, 0), (8, 4)]:
            self.values[0x0030] = [code]
            self.bridge._config = self.bridge._build_config(self.values)
            self.assertEqual(self.bridge.stickResolution, bits)
            other = 12 if bits == 8 else 8
            self.bridge.setStickResolution(other)
            staged = self.bridge._pending[1, 0x0030]
            self.assertEqual(staged['data'], [12 - other])
            self.assertEqual(self.bridge.stickResolution, other)
            self.bridge.setStickResolution(bits)
            self.assertFalse(self.bridge._pending)
        self.values[0x0030] = [5]
        self.bridge._config = self.bridge._build_config(self.values)
        self.assertEqual(self.bridge.stickResolution, -1)
        self.bridge.setStickResolution(8)
        self.assertFalse(self.bridge._pending)

    def test_backups_include_only_supported_profile_field(self):
        self.assertIn((0x0030, 1, 'Stick resolution (both sticks)'), backup._profile_fields())
        backup._validate_writes([(1, 0x0030, [4])])
        with self.assertRaisesRegex(ValueError, 'resolution'):
            backup._validate_writes([(1, 0x0030, [5])])
        for prof in profiles.ALL:
            if prof is not self.prof:
                self.assertIsNone(prof.SHARED_STICK_RESOLUTION)
