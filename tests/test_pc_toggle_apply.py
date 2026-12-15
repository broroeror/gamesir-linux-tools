"""Saving a G502 X Toggle macro through the mouse bridge's real Apply, against a
fake mouse: the button gets a trigger key (F24 first), the steps go to the
settings store, the Macros page sees it again, and rebinding the button drops it."""
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QSettings
from PySide6.QtGui import QGuiApplication

import mouse_bridge
from vendors.logitech import hostmacro, offline_checks as oc, onboard, pctoggles

_SETTINGS_DIR = tempfile.TemporaryDirectory()
STEPS = [{'t': 'key', 'combo': 'a', 'hold': 0, 'delay': 50}]


class FakeMouse(oc.FakeMouse):
    def __enter__(self): return self
    def __exit__(self, *exc): return False
    def onboard_info(self): return dict(oc.INFO, macro_format=1, profile_format=10,
                                        memory_model_id=1, button_count=oc.NBTN,
                                        has_gshift=True)
    def current_profile(self): return 1
    def reload_profile(self, sector): return True
    def battery(self): return None
    def dpi_range(self, sensor=0): return None


class PcToggleApply(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        old = (QCoreApplication.organizationName(), QCoreApplication.applicationName())
        self.addCleanup(lambda: (QCoreApplication.setOrganizationName(old[0]),
                                 QCoreApplication.setApplicationName(old[1])))
        QCoreApplication.setOrganizationName('deadband-test')
        QCoreApplication.setApplicationName('pc-toggle-test')
        QSettings.setPath(QSettings.Format.NativeFormat, QSettings.Scope.UserScope, _SETTINGS_DIR.name)
        QSettings().clear()
        self.dev = FakeMouse()
        p = patch.object(mouse_bridge.hidpp, 'find_device', return_value=self.dev)
        p.start(); self.addCleanup(p.stop)
        # the save path backs the profile up first: into a temp dir, never the
        # user's real mouse-backups folder
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        b = patch.object(mouse_bridge.logi_config.remap, 'backup_all',
                         lambda *a, **k: os.path.join(tmp.name, 'b.txt'))
        b.start(); self.addCleanup(b.stop)
        self.m = mouse_bridge.MouseBridge.__new__(mouse_bridge.MouseBridge)
        mouse_bridge.MouseBridge.__init__(self.m)
        for t in self.m.findChildren(mouse_bridge.QTimer):
            t.stop()
        self.m._present, self.m._needs_setup, self.m._selected, self.m._active = True, False, 1, 1

    def apply(self):
        done = threading.Event()
        self.m._applyDone.connect(lambda *a: done.set())
        self.assertTrue(self.m._pending or self.m._pending_macros, 'nothing staged')
        self.assertFalse(self.m._busy, 'bridge busy before Apply')
        self.m.apply()
        # the result arrives as a queued signal: keep the event loop turning
        deadline = time.monotonic() + 5
        while not done.is_set() and time.monotonic() < deadline:
            self.app.processEvents(); time.sleep(0.02)
        self.assertTrue(done.is_set(), f'Apply never finished: {self.m._apply_status!r}')
        self.app.processEvents()

    def button(self, i):
        return onboard.OnboardProfile.decode(self.dev.read_sector(1, oc.SIZE)).buttons[i]

    def test_saving_a_toggle_binds_f24_and_stores_the_steps(self):
        changed = []
        self.m.pcTogglesChanged.connect(lambda: changed.append(1))
        self.m.stageMacro(5, '{"steps": %s, "mode": "pctoggle"}' % str(STEPS).replace("'", '"'))
        self.apply()
        b = self.button(5)
        self.assertEqual((b.kind, b.key, b.modifiers), ('send-key', 0x73, 0))   # F24
        stored = pctoggles.load()
        self.assertEqual(list(stored), [0x73])
        self.assertEqual((stored[0x73]['profile'], stored[0x73]['button']), (1, 5))
        self.assertEqual(stored[0x73]['steps'], STEPS)
        self.assertTrue(changed)
        self.assertEqual(pctoggles.by_keycode()[194]['mode'], 'pctoggle')     # KEY_F24
        # no onboard macro slot was used
        self.assertNotEqual(b.kind, 'macro')

    def test_the_macros_page_sees_it_again(self):
        self.m.stageMacro(5, '{"steps": %s, "mode": "pctoggle"}' % str(STEPS).replace("'", '"'))
        self.apply()
        self.assertEqual(self.m.bindings['5'], mouse_bridge.TOGGLE_LABEL)
        saved = self.m.savedMacro(5)
        self.assertEqual((saved['mode'], saved['steps']), ('pctoggle', STEPS))

    def test_a_second_toggle_gets_f23_and_resaving_keeps_its_key(self):
        js = '{"steps": %s, "mode": "pctoggle"}' % str(STEPS).replace("'", '"')
        self.m.stageMacro(5, js); self.apply()
        self.m.stageMacro(3, js); self.apply()
        self.assertEqual(self.button(3).key, 0x72)                               # F23
        self.m.stageMacro(5, js.replace('"a"', '"b"')); self.apply()
        self.assertEqual(self.button(5).key, 0x73)                               # still F24
        self.assertEqual(sorted(pctoggles.load()), [0x72, 0x73])

    def test_rebinding_the_button_drops_its_toggle(self):
        self.m.stageMacro(5, '{"steps": %s, "mode": "pctoggle"}' % str(STEPS).replace("'", '"'))
        self.apply()
        self.m.stage('default', 5, 'mouse:5')
        self.apply()
        self.assertEqual(pctoggles.load(), {})
        self.assertEqual(self.button(5).kind, 'send-button')

    def test_an_empty_toggle_is_refused_at_staging(self):
        self.m.stageMacro(5, '{"steps": [], "mode": "pctoggle"}')
        self.assertNotIn(5, self.m._pending_macros)


class PickTrigger(unittest.TestCase):
    def test_skips_keys_the_profile_already_sends(self):
        self.assertEqual(pctoggles.pick_trigger({}, 1, 5, {0x73}), 0x72)

    def test_none_when_all_twelve_are_taken(self):
        taken = {u: {'profile': 2, 'button': 0} for u, _c in hostmacro.TRIGGERS}
        self.assertIsNone(pctoggles.pick_trigger(taken, 1, 5, set()))


if __name__ == '__main__':
    unittest.main()
