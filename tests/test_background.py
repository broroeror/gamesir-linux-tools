"""Startup and tray settings: the autostart entry, close-to-tray and the claim
release when the window hides. No real tray or home directory is touched."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QSettings
from PySide6.QtGui import QGuiApplication

import background

# one throwaway settings store for the whole run, never the user's
_SETTINGS_DIR = tempfile.TemporaryDirectory()


class DesktopExec(unittest.TestCase):
    def test_plain_arguments_stay_plain(self):
        self.assertEqual(background.desktop_exec(['/usr/bin/deadband', '--tray']),
                         '/usr/bin/deadband --tray')

    def test_a_path_with_a_space_is_quoted(self):
        # the project checkout is literally ".../GameSir Linux/deadband.py"
        self.assertEqual(background.desktop_exec(['/usr/bin/python3', '/home/u/GameSir Linux/deadband.py']),
                         '/usr/bin/python3 "/home/u/GameSir Linux/deadband.py"')

    def test_reserved_characters_are_escaped_twice(self):
        # quoting escapes $ as \\$, and the string value escapes that backslash again
        self.assertEqual(background.desktop_exec(['/a b/$x']), '"/a b/\\\\$x"')

    def test_entry_launches_into_the_tray(self):
        entry = background.autostart_entry(['/usr/bin/deadband'])
        self.assertIn('Exec=/usr/bin/deadband --tray\n', entry)
        self.assertTrue(entry.startswith('[Desktop Entry]\n'))
        self.assertIn('Type=Application\n', entry)

    def test_launch_command_follows_how_it_was_started(self):
        with patch.dict(os.environ, {'APPIMAGE': '/opt/Deadband.AppImage'}):
            self.assertEqual(background.launch_command(), ['/opt/Deadband.AppImage'])
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('APPIMAGE', None)
            with patch.object(sys, 'argv', ['/usr/bin/deadband']), \
                 patch('shutil.which', return_value='/usr/bin/deadband'):
                self.assertEqual(background.launch_command(), ['/usr/bin/deadband'])
            with patch.object(sys, 'argv', ['deadband.py']), \
                 patch('os.path.isdir', return_value=True):          # a git checkout
                cmd = background.launch_command()
                self.assertEqual(cmd[0], sys.executable)
                self.assertTrue(cmd[1].endswith('deadband.py') and os.path.isabs(cmd[1]))
            with patch.object(sys, 'argv', ['/usr/share/deadband/deadband.py']), \
                 patch('os.path.isdir', return_value=False), \
                 patch('shutil.which', return_value='/usr/bin/deadband'):  # the AUR copy
                self.assertEqual(background.launch_command(), ['/usr/bin/deadband'])


class FakeBridge:
    def __init__(self):
        self.configClaimed = True
        self.released = False

    def setConfigClaimed(self, on):
        self.configClaimed = on
        self.released = not on


class Settings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {'XDG_CONFIG_HOME': self.tmp.name})
        env.start(); self.addCleanup(env.stop)
        # a throwaway settings store, never the user's; names restored afterwards
        old = (QCoreApplication.organizationName(), QCoreApplication.applicationName())
        self.addCleanup(lambda: (QCoreApplication.setOrganizationName(old[0]),
                                 QCoreApplication.setApplicationName(old[1])))
        QCoreApplication.setOrganizationName('deadband-test')
        QCoreApplication.setApplicationName('background-test')
        QSettings.setPath(QSettings.Format.NativeFormat, QSettings.Scope.UserScope, _SETTINGS_DIR.name)
        QSettings().clear()
        self.bridge = FakeBridge()

    def make(self, tray=True, hidden=False):
        with patch.object(background.QSystemTrayIcon, 'isSystemTrayAvailable', return_value=tray), \
             patch.object(background.Background, '_sync_tray'):
            bg = background.Background(self.app, self.bridge, start_hidden=hidden)
        bg._sync_tray = lambda: None                # never create a real tray icon
        return bg

    def test_both_settings_start_off(self):
        bg = self.make()
        self.assertFalse(bg.closeToTray)
        self.assertFalse(bg.startAtLogin)
        self.assertFalse(bg.startHidden)

    def test_start_at_login_writes_and_removes_the_entry(self):
        bg = self.make()
        with patch.object(background.QSystemTrayIcon, 'isSystemTrayAvailable', return_value=True), \
             patch.object(background, 'launch_command', return_value=['/usr/bin/deadband']):
            self.assertEqual(bg.setStartAtLogin(True), '')
            path = os.path.join(self.tmp.name, 'autostart', 'deadband.desktop')
            self.assertTrue(os.path.isfile(path))
            self.assertIn('Exec=/usr/bin/deadband --tray', open(path).read())
            self.assertTrue(bg.startAtLogin)
            self.assertEqual(bg.setStartAtLogin(False), '')
            self.assertFalse(os.path.exists(path))
            self.assertFalse(bg.startAtLogin)

    def test_close_to_tray_is_remembered_and_hides_on_close(self):
        bg = self.make()
        with patch.object(background.QSystemTrayIcon, 'isSystemTrayAvailable', return_value=True):
            bg.setCloseToTray(True)
            self.assertTrue(bg.closeToTray)
            bg._tray = object()                     # as if the icon were showing
            self.assertTrue(bg.shouldHideOnClose())
            bg.setCloseToTray(False)
            self.assertFalse(bg.shouldHideOnClose())

    def test_without_a_tray_nothing_hides_or_starts_hidden(self):
        with patch.object(background.QSystemTrayIcon, 'isSystemTrayAvailable', return_value=False):
            bg = self.make(tray=False, hidden=True)
            self.assertFalse(bg.startHidden)        # a hidden window could never come back
            bg.setCloseToTray(True)
            self.assertFalse(bg.closeToTray)
            self.assertFalse(bg.shouldHideOnClose())
            bg.setStartAtLogin(True)
            self.assertFalse(bg.startAtLogin)

    def test_hiding_hands_a_claimed_controller_back(self):
        bg = self.make()
        bg.windowWasHidden()
        self.assertTrue(self.bridge.released)


if __name__ == '__main__':
    unittest.main()
