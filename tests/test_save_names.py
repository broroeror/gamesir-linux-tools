"""Save dialogs open with a dated name that is visible, also in Qt's own dialog,
which by itself leaves the box empty for a file that doesn't exist yet."""
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QObject, QMetaObject, QUrl, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickWindow

import save_names
from bridge import GamesirBridge


class Names(unittest.TestCase):
    def test_date_device_and_no_clash(self):
        with tempfile.TemporaryDirectory() as d:
            first = save_names.suggest(d, 'G7 Pro 8K PC', 'json')
            self.assertRegex(first, r'^\d{4}_\d\d_\d\d_G7_Pro_8K_PC\.json$')
            Path(d, first).touch()
            second = save_names.suggest(d, 'G7 Pro 8K PC', 'json')
            self.assertEqual(second, first.replace('.json', '_2.json'))
            Path(d, second).touch()
            self.assertTrue(save_names.suggest(d, 'G7 Pro 8K PC', 'json').endswith('_3.json'))
            self.assertRegex(save_names.suggest(d, 'a/b: c', 'png'), r'_a_b_c\.png$')


class Bridge(QObject):
    @Slot(str, str, str, result=str)
    def suggestFileName(self, folder, what, suffix):
        return save_names.suggest(GamesirBridge._to_path(folder), what, suffix)

    @Slot(str)
    def showFileName(self, name):
        save_names.show(name)


class Dialog(unittest.TestCase):
    def test_the_box_shows_the_name_that_gets_saved(self):
        app = QGuiApplication.instance() or QGuiApplication([])
        with tempfile.TemporaryDirectory(prefix='dead band ') as d:
            engine, bridge = QQmlApplicationEngine(), Bridge()
            engine.addImportPath(str(ROOT / 'qml'))
            engine.rootContext().setContextProperty('bridge', bridge)
            folder = QUrl.fromLocalFile(d).toString(QUrl.ComponentFormattingOption.FullyEncoded)
            engine.loadData(('''import QtQuick
import App 1.0
Window { width: 800; height: 600; visible: true
  property url chosen
  function go() { dlg.openFor("G502 X") }
  function shut() { dlg.close() }
  SaveDialog { id: dlg; defaultSuffix: "json"; nameFilters: ["JSON files (*.json)"]
    currentFolder: "%s"; onSelectedFileChanged: chosen = selectedFile } }''' % folder).encode())
            root = engine.rootObjects()[0]

            def boxes():
                return [i.property('text') for w in app.allWindows()
                        if isinstance(w, QQuickWindow) and w.isVisible()
                        for i in save_names._items(w.contentItem())
                        if i.objectName() == 'fileNameTextField' and i.isVisible()]

            def open_and_read():
                QMetaObject.invokeMethod(root, 'go')
                end = time.monotonic() + 3
                while time.monotonic() < end and not any(boxes()):
                    app.processEvents(); time.sleep(0.01)
                end = time.monotonic() + 0.2
                while time.monotonic() < end:
                    app.processEvents(); time.sleep(0.01)
                return boxes()

            shown = open_and_read()
            self.assertEqual(len(shown), 1)
            self.assertTrue(re.fullmatch(r'\d{4}_\d\d_\d\d_G502_X\.json', shown[0]), shown)
            path = root.property('chosen').toLocalFile()
            self.assertEqual(path, os.path.join(d, shown[0]))
            # saved, then opened again the same day
            Path(path).touch()
            QMetaObject.invokeMethod(root, 'shut')
            for _ in range(20):
                app.processEvents(); time.sleep(0.01)
            self.assertEqual(open_and_read(), [shown[0].replace('.json', '_2.json')])
            root.close()


if __name__ == '__main__':
    unittest.main()
