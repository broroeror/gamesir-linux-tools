"""Running in the background: the tray icon, close-to-tray, and start at login.

Both settings are OFF by default. They live here rather than in QML because the
tray is a Qt Widgets object and the login entry is a file on disk.

* Close to tray (QSettings 'general/closeToTray'): closing the window hides it,
  and the tray icon brings it back or quits.
* Start at login: an XDG autostart entry (~/.config/autostart/deadband.desktop)
  that launches Deadband with --tray, i.e. straight into the tray. Whether it's
  on is read from the file itself, so deleting the file by hand turns it off.

Hiding the window releases any controller claimed for configuration (G7 Pro,
G7 SE, Kaleid): a claim takes the pad away from games, and nobody is looking at
the editor while it's hidden.

Both need a system tray. Where there is none (GNOME without the AppIndicator
extension), neither is offered and a window is never hidden: an app with no
window and no tray icon could only be found again with a process manager.
"""
import os
import shutil
import sys

from PySide6.QtCore import QCoreApplication, QObject, Property, QSettings, Signal, Slot
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

AUTOSTART_NAME = 'deadband.desktop'
CLOSE_TO_TRAY_KEY = 'general/closeToTray'
HERE = os.path.dirname(os.path.abspath(__file__))


def autostart_path():
    base = os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config')
    return os.path.join(base, 'autostart', AUTOSTART_NAME)


def launch_command():
    """argv that starts THIS Deadband again: the AppImage, the installed
    launcher, or the source checkout run with this Python."""
    appimage = os.environ.get('APPIMAGE')
    if appimage:
        return [appimage]
    if os.path.basename(sys.argv[0]) == 'deadband':
        return [shutil.which('deadband') or os.path.abspath(sys.argv[0])]
    # an installed copy (the AUR launcher runs /usr/share/deadband/deadband.py):
    # its own `deadband` command. A source checkout (a git tree, including
    # install.sh's) runs again with the Python running it now.
    launcher = shutil.which('deadband')
    if launcher and not os.path.isdir(os.path.join(HERE, '.git')):
        return [launcher]
    return [sys.executable, os.path.join(HERE, 'deadband.py')]


def desktop_exec(argv):
    """An Exec= value per the Desktop Entry spec: arguments with reserved
    characters go in double quotes with " ` $ \\ escaped, and then the whole
    value's backslashes are escaped again as a string value."""
    reserved = set(' \t\n"\'\\><~|&;$*?#()`')
    parts = []
    for arg in argv:
        if any(c in reserved for c in arg):
            arg = '"' + ''.join('\\' + c if c in '"`$\\' else c for c in arg) + '"'
        parts.append(arg)
    return ' '.join(parts).replace('\\', '\\\\')


def autostart_entry(argv=None):
    return ('[Desktop Entry]\n'
            'Type=Application\n'
            'Name=Deadband\n'
            'Comment=Starts Deadband in the system tray\n'
            f'Exec={desktop_exec((argv or launch_command()) + ["--tray"])}\n'
            'Icon=deadband\n'
            'Terminal=false\n'
            'X-GNOME-Autostart-enabled=true\n')


class Background(QObject):
    changed = Signal()
    showRequested = Signal()        # tray: open the window
    windowHidden = Signal()         # the window went to the tray

    def __init__(self, app, bridge, start_hidden=False, icon_path=None, parent=None):
        super().__init__(parent)
        self._app = app
        self._bridge = bridge
        self._tray = None
        self._icon = QIcon(icon_path) if icon_path else app.windowIcon()
        # started by the login entry: hidden, which needs the tray to come back
        self._started_hidden = bool(start_hidden) and self.trayAvailable
        app.setQuitOnLastWindowClosed(False)    # Main.qml decides on close
        self._sync_tray()

    # ---- properties ------------------------------------------------------
    @Property(bool, constant=True)
    def trayAvailable(self):
        # Linux only: macOS keeps apps running from the Dock its own way, and the
        # login entry is an XDG file
        return sys.platform.startswith('linux') and QSystemTrayIcon.isSystemTrayAvailable()

    @Property(bool, constant=True)
    def startHidden(self):
        return self._started_hidden

    @Property(bool, notify=changed)
    def closeToTray(self):
        return bool(QSettings().value(CLOSE_TO_TRAY_KEY, False, bool))

    @Property(bool, notify=changed)
    def startAtLogin(self):
        return os.path.isfile(autostart_path())

    # ---- setters ---------------------------------------------------------
    @Slot(bool)
    def setCloseToTray(self, on):
        QSettings().setValue(CLOSE_TO_TRAY_KEY, bool(on) and self.trayAvailable)
        self._sync_tray()
        self.changed.emit()

    @Slot(bool, result=str)
    def setStartAtLogin(self, on):
        """Write or remove the autostart entry; returns an error text or ''."""
        path = autostart_path()
        try:
            if on and self.trayAvailable:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tmp = path + '.tmp'
                with open(tmp, 'w') as f:
                    f.write(autostart_entry())
                os.replace(tmp, path)
            elif os.path.isfile(path):
                os.remove(path)
        except OSError as e:
            self.changed.emit()
            return str(e)
        self._sync_tray()
        self.changed.emit()
        return ''

    # ---- window events (from Main.qml) -----------------------------------
    @Slot(result=bool)
    def shouldHideOnClose(self):
        return self.trayAvailable and self._tray is not None and self.closeToTray

    @Slot()
    def windowWasHidden(self):
        """Hand any claimed controller back to games while nobody's looking."""
        if self._bridge is not None and self._bridge.configClaimed:
            self._bridge.setConfigClaimed(False)
        self.windowHidden.emit()

    @Slot()
    def windowShown(self):
        if self._started_hidden:
            self._started_hidden = False
            self._sync_tray()

    @Slot()
    def quit(self):
        if self._tray is not None:
            self._tray.hide()
        self._app.quit()

    # ---- tray ------------------------------------------------------------
    def _wanted(self):
        return self.trayAvailable and (self.closeToTray or self._started_hidden)

    def _sync_tray(self):
        if self._wanted() and self._tray is None:
            tray = QSystemTrayIcon(self._icon, self)
            tray.setToolTip('Deadband')
            menu = QMenu()
            show = QAction(menu)
            show.triggered.connect(self.showRequested.emit)
            quit_ = QAction(menu)
            quit_.triggered.connect(self.quit)
            self._actions = (show, quit_)
            menu.addAction(show)
            menu.addSeparator()
            menu.addAction(quit_)
            tray.setContextMenu(menu)
            tray.activated.connect(self._activated)
            self._menu = menu                    # keep it alive with the tray
            self._tray = tray
            self.retranslate()
            tray.show()
        elif not self._wanted() and self._tray is not None:
            self._tray.hide()
            self._tray.deleteLater()
            self._tray = None

    @Slot()
    def retranslate(self):
        """Menu labels in the current language (i18n strings, context UI)."""
        if self._tray is None:
            return
        tr = lambda s: QCoreApplication.translate('UI', s)
        show, quit_ = self._actions
        show.setText(tr('Show Deadband'))
        quit_.setText(tr('Quit'))

    def _activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                      QSystemTrayIcon.ActivationReason.DoubleClick):
            self.showRequested.emit()


class InertBackground(QObject):
    """Same interface, no tray, no files: for tests and screenshot harnesses that
    load Main.qml, so they never touch the real tray or autostart entry."""
    changed = Signal()
    showRequested = Signal()
    windowHidden = Signal()

    @Property(bool, constant=True)
    def trayAvailable(self): return False

    @Property(bool, constant=True)
    def startHidden(self): return False

    @Property(bool, notify=changed)
    def closeToTray(self): return False

    @Property(bool, notify=changed)
    def startAtLogin(self): return False

    @Slot(bool)
    def setCloseToTray(self, on): pass

    @Slot(bool, result=str)
    def setStartAtLogin(self, on): return ''

    @Slot(result=bool)
    def shouldHideOnClose(self): return False

    @Slot()
    def windowWasHidden(self): pass

    @Slot()
    def windowShown(self): pass

    @Slot()
    def retranslate(self): pass
