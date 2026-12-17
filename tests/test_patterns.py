"""Background patterns: what is remembered per pattern, what a theme file may
carry, and that the list, the shader and the compiled shaders belong together."""
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine

from bridge import GamesirBridge

APP = ROOT / 'qml' / 'App'
PATTERN = {'id': 'aurora', 'colors': ['#010203', '#0a0b0c', '#aabbcc', '#ffffff'],
           'size': 1.5, 'seed': 42, 'dim': 0.25}
COLORS = {'accent': '#112233'}


class Store(unittest.TestCase):
    def setUp(self):
        self.app = QGuiApplication.instance() or QGuiApplication([])
        self.engine = QQmlEngine()
        self.engine.addImportPath(str(ROOT / 'qml'))
        c = self.component = QQmlComponent(self.engine)      # it owns what it creates
        c.setData(b'''import QtQuick
import App 1.0
QtObject {
  property string code
  property string result
  onCodeChanged: if (code) result = JSON.stringify(eval(code)) || "null"
}''', QUrl())
        self.obj = c.create()
        self.assertIsNotNone(self.obj, c.errorString())

    def js(self, code):
        for name, value in (('code', ''), ('result', 'ERROR'), ('code', code)):
            self.obj.setProperty(name, value)
        self.assertNotEqual(self.obj.property('result'), 'ERROR', code)
        return json.loads(self.obj.property('result'))

    def test_each_pattern_keeps_its_own_changes(self):
        self.assertIsNone(self.js('Patterns.active'))
        self.js('Patterns.current = "tiedye"')
        default = self.js('Patterns.active')
        self.js('Patterns.setColor(2, Qt.color("#123456"))')
        self.js('Patterns.set("dim", 0)')
        changed = self.js('Patterns.active')
        self.assertEqual(changed['colors'][2], '#123456')
        self.assertEqual(changed['dim'], 0)                 # 0 is a choice, not "unset"
        self.assertEqual(changed['colors'][0], default['colors'][0])
        self.js('Patterns.current = "topo"')
        self.js('Patterns.matchTheme()')
        self.js('Patterns.current = "tiedye"')
        self.assertEqual(self.js('Patterns.active'), changed)
        self.js('Patterns.reset()')
        self.assertEqual(self.js('Patterns.active'), default)

    def test_damaged_settings_and_unknown_patterns_are_harmless(self):
        self.js('Patterns.json = "not json"')
        self.js('Patterns.current = "waves"')
        self.assertEqual(self.js('Patterns.active')['size'], 1)
        self.js('Patterns.apply({id: "from-the-future"})')
        self.assertEqual(self.js('Patterns.current'), 'waves')

    def test_imported_pattern_is_used_as_is(self):
        self.js(f'Patterns.apply({json.dumps(PATTERN)})')
        got = self.js('Patterns.active')
        self.assertEqual({k: got[k] for k in PATTERN}, PATTERN)

    def test_list_matches_the_shader(self):
        ids = self.js('Patterns.all.map(function (p) { return p.id })')
        self.assertEqual(len(set(ids)), len(ids))
        main = (APP / 'patterns.frag').read_text().split('void main()')[1]
        kinds = [int(k) for k in re.findall(r'k==(\d+)\?', main)]
        self.assertEqual(kinds, list(range(len(ids) - 1)))  # the last one is the "else"
        for name in ('patterns.frag', 'patterns.vert'):
            self.assertGreater((APP / f'{name}.qsb').stat().st_size, 1000)
        blocks = [re.search(r'uniform buf \{(.*?)\};', (APP / n).read_text(), re.S)[1].split()
                  for n in ('patterns.frag', 'patterns.vert')]
        self.assertEqual(*blocks)                           # one shared uniform block


class ThemeFile(unittest.TestCase):
    def setUp(self):
        self.app = QGuiApplication.instance() or QGuiApplication([])
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'theme.json')
        self.bridge = GamesirBridge()

    def test_round_trip_with_and_without_a_pattern(self):
        for pattern in (PATTERN, None):
            exported = dict(PATTERN, kind=6) if pattern else None
            self.assertEqual(self.bridge.exportTheme(self.path, json.dumps(COLORS), json.dumps(exported)), '')
            self.assertEqual(json.loads(self.bridge.importTheme(self.path)),
                             {'colors': COLORS, 'pattern': pattern})

    def test_bad_patterns_are_refused(self):
        for key, value in (('colors', ['#000000'] * 3), ('colors', ['red'] * 4), ('size', 50),
                           ('seed', 'x'), ('dim', 2), ('id', 5)):
            data = {'format': 'deadband-theme', 'version': 1, 'colors': COLORS,
                    'pattern': dict(PATTERN, **{key: value})}
            Path(self.path).write_text(json.dumps(data))
            with self.subTest(key=key, value=value):
                self.assertTrue(self.bridge.importTheme(self.path).startswith('ERROR:'))


if __name__ == '__main__':
    unittest.main()
