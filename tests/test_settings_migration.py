import json
import os
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QSettings

from settings_migration import VERSION_KEY, migrate_settings


class SettingsMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.new = QSettings(os.path.join(self.tmp.name, 'new.ini'), QSettings.IniFormat)
        self.old = QSettings(os.path.join(self.tmp.name, 'old.ini'), QSettings.IniFormat)
        self.addCleanup(self.new.deleteLater)
        self.addCleanup(self.old.deleteLater)

    def test_legacy_store_merges_without_overwriting_current(self):
        self.old.setValue('appearance/density', 'cozy')
        self.old.setValue('language', 'uk')
        self.old.setValue('appearance/bgDim', 0.8)
        self.old.sync()
        self.new.setValue('appearance/density', 'compact')
        self.new.sync()
        migrate_settings(self.new, self.old)
        self.assertEqual(self.new.value('appearance/density'), 'compact')
        self.assertEqual(self.new.value('language'), 'uk')
        self.assertEqual(float(self.new.value('appearance/bgDim')), 0.8)
        self.assertEqual(self.new.value(VERSION_KEY), 1)
        self.assertEqual(self.old.value('appearance/density'), 'cozy')
        self.assertEqual(self.old.value('language'), 'uk')

    def test_migration_runs_once(self):
        self.old.setValue('language', 'uk')
        self.old.sync()
        migrate_settings(self.new, self.old)
        self.new.remove('language')
        migrate_settings(self.new, self.old)
        self.assertFalse(self.new.contains('language'))

    def test_invalid_values_are_repaired(self):
        self.old.setValue('language', 'xx')
        self.old.setValue('appearance/density', 'tiny')
        self.old.setValue('appearance/bgFill', 'zoom')
        self.old.setValue('appearance/bgDim', '4.5')
        self.old.setValue('appearance/themeJson', '{"accent":"not-a-color","bg":"#112233","card":"bad"}')
        self.old.setValue('appearance/bgPatternJson', 'not json')
        self.old.setValue('appearance/ctrlPicJson', '{"Pad": 5, "Other": "file:///x.png"}')
        self.old.setValue('controllers/namesJson', '[]')
        self.old.sync()
        migrate_settings(self.new, self.old)
        self.assertEqual(self.new.value('language'), '')
        self.assertEqual(self.new.value('appearance/density'), 'comfortable')
        self.assertEqual(self.new.value('appearance/bgFill'), 'crop')
        self.assertEqual(float(self.new.value('appearance/bgDim')), 1.0)
        self.assertEqual(json.loads(self.new.value('appearance/themeJson')), {'bg': '#112233'})
        self.assertEqual(self.new.value('appearance/bgPatternJson'), '{}')
        self.assertEqual(json.loads(self.new.value('appearance/ctrlPicJson')),
                         {'Other': 'file:///x.png'})
        self.assertEqual(self.new.value('controllers/namesJson'), '{}')

    def test_future_keys_and_theme_tokens_survive(self):
        self.old.setValue('appearance/themeJson', '{"accent":"#ff0000","futureToken":"#123456"}')
        self.old.setValue('appearance/futureSetting', 'value')
        self.new.setValue('appearance/newerSetting', 42)
        self.old.sync()
        migrate_settings(self.new, self.old)
        self.assertEqual(json.loads(self.new.value('appearance/themeJson')),
                         {'accent': '#ff0000', 'futureToken': '#123456'})
        self.assertEqual(self.new.value('appearance/futureSetting'), 'value')
        self.assertEqual(self.new.value('appearance/newerSetting'), 42)

    def test_valid_values_are_kept(self):
        values = {
            'language': 'uk',
            'appearance/density': 'cozy',
            'appearance/bgFill': 'tile',
            'appearance/bgDim': 0.25,
            'appearance/themeJson': '{"accent":"#ff0000"}',
            'appearance/bgPatternJson': '{"aurora":{"size":1.5}}',
            'appearance/ctrlPicJson': '{"Pad":"file:///x.png"}',
            'controllers/namesJson': '{"1-2":"Black"}',
        }
        for key, value in values.items():
            self.old.setValue(key, value)
        self.old.sync()
        migrate_settings(self.new, self.old)
        self.assertEqual(self.new.value('language'), 'uk')
        self.assertEqual(self.new.value('appearance/density'), 'cozy')
        self.assertEqual(self.new.value('appearance/bgFill'), 'tile')
        self.assertEqual(float(self.new.value('appearance/bgDim')), 0.25)
        self.assertEqual(self.new.value('appearance/themeJson'), '{"accent":"#ff0000"}')
        self.assertEqual(self.new.value('appearance/bgPatternJson'), '{"aurora":{"size":1.5}}')
        self.assertEqual(self.new.value('appearance/ctrlPicJson'), '{"Pad":"file:///x.png"}')
        self.assertEqual(self.new.value('controllers/namesJson'), '{"1-2":"Black"}')


if __name__ == '__main__':
    unittest.main()
