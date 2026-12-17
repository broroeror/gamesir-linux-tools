"""The G502 X "Choose a key…" picker: modifiers chord, only outside clicks close (#96, #97)."""
import os
import sys
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from PySide6.QtCore import QPoint, QPointF, Qt, QUrl
from PySide6.QtQuick import QQuickView
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

sys.path.insert(0, os.path.join(ROOT, 'vendors', 'logitech'))
import macros

SOURCE = '''
import QtQuick
import App 1.0
Item {
    width: 900; height: 600
    property string got: ""
    property alias active: picker.active
    MouseKeyPicker { id: picker; active: true; onPicked: function (spec) { got = spec } }
}
'''


class MouseKeyPickerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.view = QQuickView()
        self.view.engine().addImportPath(os.path.join(ROOT, 'qml'))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'T.qml')
            with open(path, 'w') as fh:
                fh.write(SOURCE)
            self.view.setSource(QUrl.fromLocalFile(path))
        self.assertEqual(self.view.errors(), [])
        self.view.show()
        self.app.processEvents()
        self.root = self.view.rootObject()

    def tearDown(self):
        self.view.close()
        self.view.deleteLater()
        self.app.processEvents()

    def find(self, text, item=None):
        item = item or self.view.contentItem()
        if item.property('text') == text and item.isVisible():
            return item
        for child in item.childItems():
            hit = self.find(text, child)
            if hit:
                return hit
        return None

    def click_at(self, point):
        QTest.mouseClick(self.view, Qt.LeftButton, Qt.NoModifier, point)
        self.app.processEvents()

    def click(self, text):
        item = self.find(text)
        self.assertIsNotNone(item, f'{text} is not on screen')
        self.click_at(item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint())

    def test_modifiers_chord_onto_the_key(self):
        self.click('Ctrl')
        self.assertTrue(self.root.property('active'))
        self.click('Shift')
        self.click('W')
        self.assertEqual(self.root.property('got'), 'key:ctrl+shift+w')
        self.assertFalse(self.root.property('active'))

    def test_modifiers_do_not_carry_over_to_the_next_time(self):
        self.click('Ctrl')
        self.click('✕')
        self.root.setProperty('active', True)
        self.app.processEvents()
        self.click('W')
        self.assertEqual(self.root.property('got'), 'key:w')

    def test_only_a_click_outside_the_panel_closes(self):
        title = self.find('Assign a key')
        self.click_at(title.mapToScene(QPointF(title.width() + 60, 5)).toPoint())
        self.assertTrue(self.root.property('active'))
        self.click_at(QPoint(5, 5))
        self.assertFalse(self.root.property('active'))
        self.assertEqual(self.root.property('got'), '')

    def test_page_and_insert_keys_are_on_the_main_keyboard(self):
        for text, spec in (('PgUp', 'pageup'), ('PgDn', 'pagedown'), ('Ins', 'insert')):
            self.root.setProperty('active', True)
            self.app.processEvents()
            self.click(text)
            self.assertEqual(self.root.property('got'), 'key:' + spec)
            self.assertTrue(macros.key_usage(spec))


if __name__ == '__main__':
    unittest.main()
