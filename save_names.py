"""Suggested file names for the save dialogs: 2026_12_17_G7_Pro_8K_PC.json."""
import os
from datetime import datetime

from PySide6.QtCore import QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickWindow


def suggest(folder, what, suffix):
    """YYYY_MM_DD_WHAT.suffix, with _2, _3… when that day already has one."""
    what = '_'.join(''.join(c if c.isalnum() else ' ' for c in what).split()) or 'Deadband'
    base = f'{datetime.now():%Y_%m_%d}_{what}'
    name, n = f'{base}.{suffix}', 1
    while os.path.exists(os.path.join(folder, name)):
        n += 1
        name = f'{base}_{n}.{suffix}'
    return name


def _items(item):
    for child in item.childItems():
        yield child
        yield from _items(child)


def show(name, tries=20):
    """Put `name` in the open save dialog's File name box. Qt's own dialog (used
    when the desktop has none, and by the AppImage) only fills it in for a file
    that already exists, so a suggested new name is used but never shown. The box
    appears a moment after open(); a native dialog has none and shows the name."""
    for window in QGuiApplication.allWindows():
        if isinstance(window, QQuickWindow) and window.isVisible():
            for item in _items(window.contentItem()):
                if item.objectName() == 'fileNameTextField' and item.isVisible():
                    item.setProperty('text', name)
                    return
    if tries > 1:
        QTimer.singleShot(25, lambda: show(name, tries - 1))
