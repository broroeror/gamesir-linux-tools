"""Game profiles: switch the controller's and the mouse's ACTIVE profile while a
chosen game runs, and switch back when it closes.

How a game is recognised: by its processes, not by which window is in front.
Wayland doesn't tell apps which window has focus, so that would need a desktop-
specific workaround; "is it running" works everywhere on Linux. Steam puts the
game's id in the environment of every process it launches (native and Proton
alike), so a Steam game is matched by that id. Anything else is matched by its
program name (the last part of argv[0], so a Wine `Game.exe` works too).

Rules live in QSettings as JSON, one per game:
  {"key": "steam:1234" | "exe:game.exe", "name": str,
   "controller": 0|1..4, "mouse": 0|sector}      0 = leave that device alone

What happens, per device:
  * game starts -> remember the profile it was on, switch to the game's
  * the user switches by hand mid-game -> left alone from then on
  * game closes -> switch back, but only if it's still on the game's profile
  * a device that connects mid-game is switched as it shows up
Only the profile SWITCH is sent (GameSir command 0x07 / HID++ 0x8100), never
profile contents. Linux only: the scan reads /proc.
"""
import json
import os
import re
import sys
import time

from PySide6.QtCore import QObject, Property, QSettings, QTimer, Signal, Slot

ENABLED_KEY = 'gameProfiles/enabled'
RULES_KEY = 'gameProfiles/rules'
DEFAULT_KEY = 'gameProfiles/default'   # JSON {'controller': n, 'mouse': sector}; 0 = back to previous
TICK_MS = 3000
MAX_TRIES = 4           # switch commands per device per game before giving up

# Steam "apps" that are tools, not games.
# Not games: shells, browser/Electron helpers, desktop plumbing, Wine/Proton/Steam internals.
_NOISE = re.compile(
    r'^(bash|zsh|fish|sh|dash|sudo|ssh|python\d*(\.\d+)?|node|electron|kio\w*|kded\d*|'
    r'plasmashell|kwin\w*|pipewire\S*|wireplumber|dbus\S*|systemd\S*|xdg-\S*|'
    r'at-spi\S*|gvfs\S*|steam|steamwebhelper|reaper|pressure-vessel\S*|pv-\S*|'
    r'wineserver|winedevice\.exe|services\.exe|explorer\.exe|plugplay\.exe|svchost\.exe|'
    r'rpcss\.exe|tabtip\.exe|conhost\.exe|start\.exe|steam\.exe|wine\S*|proton|exe)$'
    r'|tab$|crashpad|helper|renderer|utility|zygote|^srt-|bwrap|^p11-kit|^ksecretd|^baloo|'
    r'^krunner|^drkonqi|^[\d.]+$|-launcher-service$', re.I)
_TOOL_NAME = re.compile(r'^(Proton\b|Steam Linux Runtime|Steamworks Common|SteamVR\b)', re.I)


# --------------------------------------------------------------- Steam library
def steam_roots(home=None):
    home = home or os.path.expanduser('~')
    return [os.path.join(home, p) for p in (
        '.local/share/Steam', '.steam/steam',
        '.var/app/com.valvesoftware.Steam/.local/share/Steam')]


def _vdf_values(text, key):
    return re.findall(r'"%s"\s+"((?:[^"\\]|\\.)*)"' % re.escape(key), text)


def steam_games(roots=None):
    """Installed Steam games as [{'appid', 'name'}], sorted by name. Reads only the
    library list and each library's app manifests."""
    libraries, seen_lib = [], set()
    for root in roots if roots is not None else steam_roots():
        try:
            text = open(os.path.join(root, 'steamapps', 'libraryfolders.vdf'),
                        encoding='utf-8', errors='replace').read()
        except OSError:
            continue
        for path in [root] + [p.replace('\\\\', '\\') for p in _vdf_values(text, 'path')]:
            real = os.path.realpath(path)
            if real not in seen_lib:
                seen_lib.add(real)
                libraries.append(path)
    games = {}
    for lib in libraries:
        apps = os.path.join(lib, 'steamapps')
        try:
            names = os.listdir(apps)
        except OSError:
            continue
        for f in names:
            if not (f.startswith('appmanifest_') and f.endswith('.acf')):
                continue
            try:
                text = open(os.path.join(apps, f), encoding='utf-8', errors='replace').read()
            except OSError:
                continue
            ids, title = _vdf_values(text, 'appid'), _vdf_values(text, 'name')
            if ids and title and not _TOOL_NAME.match(title[0]):
                games[ids[0]] = title[0]
    return sorted(({'appid': a, 'name': n} for a, n in games.items()),
                  key=lambda g: g['name'].lower())


# --------------------------------------------------------------- process scan
def _program(cmdline):
    """'game.exe' from argv[0] — Linux or Windows (Wine) path, lower-case."""
    arg0 = cmdline.split(b'\0', 1)[0].decode('utf-8', 'replace')
    # Chromium/Electron helpers rewrite argv[0] into "name --flag=..." strings
    arg0 = arg0.split(' --', 1)[0]
    return re.split(r'[\\/]', arg0)[-1].strip().lower()


class ProcessScanner:
    """Which of the user's processes belong to which game. Each process is read
    once (its environment and argv[0]); later scans only list /proc."""

    def __init__(self, proc_root='/proc', uid=None):
        self.root = proc_root
        self.uid = os.getuid() if uid is None else uid
        self._cache = {}        # pid -> (starttime, steam appid or '', program)

    def _read(self, pid):
        base = os.path.join(self.root, pid)
        try:
            if os.stat(base).st_uid != self.uid:
                return None
            stat = open(os.path.join(base, 'stat'), 'rb').read()
            start = int(stat.rsplit(b')', 1)[1].split()[19])
            env = open(os.path.join(base, 'environ'), 'rb').read()
            cmd = open(os.path.join(base, 'cmdline'), 'rb').read()
        except (OSError, ValueError, IndexError):
            return None
        appid = ''
        for var in env.split(b'\0'):
            if var.startswith((b'SteamAppId=', b'SteamGameId=')):
                v = var.split(b'=', 1)[1].decode('ascii', 'replace')
                if v.isdigit() and v != '0':
                    appid = v
                    break
        return start, appid, _program(cmd)

    def scan(self):
        """{'steam:<id>' / 'exe:<program>': newest start time} for what's running."""
        try:
            pids = [p for p in os.listdir(self.root) if p.isdigit()]
        except OSError:
            return {}
        live = set(pids)
        for gone in [p for p in self._cache if p not in live]:
            del self._cache[gone]
        found = {}
        for pid in pids:
            info = self._cache.get(pid)
            if info is None:
                info = self._read(pid)
                if info is None:
                    continue
                self._cache[pid] = info
            start, appid, prog = info
            for key in (('steam:' + appid) if appid else None, ('exe:' + prog) if prog else None):
                if key and start > found.get(key, -1):
                    found[key] = start
        return found

    def programs(self):
        """Program names of the user's running processes for the picker: Windows
        (.exe) programs first, then the rest, newest first within each, with
        shells, browser tabs and helper processes left out."""
        self.scan()
        best = {}
        for start, _appid, prog in self._cache.values():
            if prog and not _NOISE.search(prog) and start > best.get(prog, -1):
                best[prog] = start
        return [p for p, _ in sorted(best.items(),
                                     key=lambda kv: (not kv[0].endswith('.exe'), -kv[1]))]


# --------------------------------------------------------------- switching
class DeviceSlot:
    """One device's side of the state machine. `current()` returns its active
    profile (or None when it can't be switched right now), `send(n)` asks for a
    switch. Pure logic, so it's testable without hardware."""

    def __init__(self, name, current, send):
        self.name, self.current, self.send = name, current, send
        self.prev = None        # profile before we touched it
        self.applied = None     # profile we've asked it to be on
        self.confirmed = None   # ...and the last one it was SEEN on
        self.goal = None
        self.mode = 'idle'      # idle | applying | restoring
        self.tries = 0

    def start(self, target):
        """A game became the active one; `target` 0 = leave this device alone."""
        if target:
            self.goal, self.mode, self.tries = target, 'applying', 0
        elif self.applied is not None:
            self.goal, self.mode, self.tries = self.prev, 'restoring', 0
        else:
            self.mode = 'idle'

    def stop(self, default=0):
        """No game is running any more. A device we switched goes to `default`
        if one is set, else back to the profile it was on before."""
        if self.applied is not None:
            self.goal, self.mode, self.tries = (default or self.prev), 'restoring', 0
        else:
            self.mode, self.prev = 'idle', None

    def _forget(self):
        self.prev = self.applied = self.confirmed = self.goal = None
        self.mode = 'idle'

    def tick(self):
        if self.mode == 'idle':
            return
        cur = self.current()
        if cur is None:
            return                              # not connected / busy: try later
        if self.mode == 'applying':
            if self.prev is None:
                self.prev = cur                 # what to go back to afterwards
            if cur == self.goal:
                self.applied = self.confirmed = self.goal
                self.mode = 'idle'
            elif self.tries < MAX_TRIES:
                self.tries += 1
                self.applied = self.goal        # so a quick exit still switches back
                self.send(self.goal)
            else:
                self.applied, self.mode = self.confirmed, 'idle'    # it never took
        elif self.mode == 'restoring':
            if self.applied is not None and cur != self.applied and cur != self.goal:
                self._forget()                  # changed by hand: leave it
            elif cur == self.goal or self.goal is None:
                self._forget()
            elif self.tries < MAX_TRIES:
                self.tries += 1
                self.send(self.goal)
            else:
                self._forget()


def pick_game(running, rules):
    """The rule whose game started most recently, or None."""
    best, best_start = None, -1
    for rule in rules:
        start = running.get(rule.get('key'))
        if start is not None and start > best_start:
            best, best_start = rule, start
    return best


class GameProfiles(QObject):
    changed = Signal()          # enabled / rules / active game
    lists = Signal()            # steam games / running programs
    devicesChanged = Signal()   # whether the connected controller can be switched

    def __init__(self, bridge=None, mouse=None, parent=None, scanner=None):
        super().__init__(parent)
        self._bridge, self._mouse = bridge, mouse
        self._scanner = scanner or ProcessScanner()
        self._game = None       # active rule's key
        self._steam = []
        self._programs = []
        self._controller = DeviceSlot('controller', self._ctl_current, self._ctl_send)
        self._mouse_slot = DeviceSlot('mouse', self._mouse_current, self._mouse_send)
        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self.tick)
        self._switchable = False
        if bridge is not None and hasattr(bridge, 'controllerChanged'):
            bridge.controllerChanged.connect(self._check_devices)
            bridge.statusChanged.connect(self._check_devices)
        if self.available and self.enabled:
            self._timer.start()

    # ---- devices
    def _ctl_switchable(self):
        b = self._bridge
        if b is None or not b.connected:
            return False
        import controller_profile as profiles
        prof = profiles.active()
        return (profiles.is_recognized() and prof.software_profile_switch
                and prof not in (profiles.G7_PRO, profiles.G7_SE)
                and not getattr(b, '_backup_busy', False))

    def _ctl_current(self):
        # A docked or sleeping pad still shows its last profile but doesn't answer a
        # switch: wait for it instead of using up the tries.
        if not self._ctl_switchable() or not self._bridge.modeOk or self._ctl_docked():
            return None
        return self._bridge.activeProfile or None

    @staticmethod
    def _ctl_docked():
        """An 8K in its dock: its dongle goes back to the idle id 3537:0575 while
        the pad keeps streaming status, but config reads go unanswered."""
        import controller_profile as profiles
        from gs_state import state
        return profiles.active() is profiles.G7_8K and any(
            c['id'] == state['selected'] and c.get('pid') == 0x0575
            for c in state['controllers'])

    def _ctl_send(self, n):
        self._bridge.setProfile(int(n))

    def _mouse_current(self):
        m = self._mouse
        if m is None or not m.present or m.busy:
            return None
        return m.activeProfile or None

    def _mouse_send(self, sector):
        self._mouse.makeActive(int(sector))

    # ---- settings
    @Property(bool, constant=True)
    def available(self):
        return sys.platform.startswith('linux')

    @Property(bool, notify=changed)
    def enabled(self):
        return bool(QSettings().value(ENABLED_KEY, False, bool))

    @Slot(bool)
    def setEnabled(self, on):
        QSettings().setValue(ENABLED_KEY, bool(on) and self.available)
        if self.enabled:
            self._timer.start()
            self.tick()
        else:
            self._timer.stop()
            self._set_game(None)            # hand back whatever we switched
            self._controller.tick(); self._mouse_slot.tick()
        self.changed.emit()

    def _rules(self):
        try:
            rules = json.loads(QSettings().value(RULES_KEY, '[]', str) or '[]')
        except (ValueError, TypeError):
            return []
        return [r for r in rules if isinstance(r, dict) and isinstance(r.get('key'), str)
                and r['key'].startswith(('steam:', 'exe:'))]

    def _save(self, rules):
        QSettings().setValue(RULES_KEY, json.dumps(rules))
        self.changed.emit()

    def _default(self):
        try:
            d = json.loads(QSettings().value(DEFAULT_KEY, '{}', str) or '{}')
        except (ValueError, TypeError):
            d = {}
        d = d if isinstance(d, dict) else {}
        return {k: max(0, int(d.get(k) or 0)) if str(d.get(k) or 0).isdigit() else 0
                for k in ('controller', 'mouse')}

    @Property('QVariantMap', notify=changed)
    def defaults(self):
        """Profiles to use when no game is running (0 = back to previous)."""
        return self._default()

    @Slot(str, int)
    def setDefaultProfile(self, device, value):
        if device not in ('controller', 'mouse'):
            return
        d = self._default()
        d[device] = max(0, int(value))
        QSettings().setValue(DEFAULT_KEY, json.dumps(d))
        self.changed.emit()

    @Property('QVariantList', notify=changed)
    def rules(self):
        return [{'key': r['key'], 'name': str(r.get('name') or r['key'].split(':', 1)[1]),
                 'steam': r['key'].startswith('steam:'),
                 'controller': int(r.get('controller') or 0),
                 'mouse': int(r.get('mouse') or 0)} for r in self._rules()]

    def _add(self, key, name):
        rules = self._rules()
        if any(r['key'] == key for r in rules):
            return
        rules.append({'key': key, 'name': name, 'controller': 0, 'mouse': 0})
        self._save(rules)

    @Slot(str, str)
    def addSteamGame(self, appid, name):
        if str(appid).isdigit():
            self._add('steam:' + str(appid), name)

    @Slot(str)
    def addProgram(self, program):
        program = re.split(r'[\\/]', program.strip())[-1].lower()
        if program:
            self._add('exe:' + program, program)

    @Slot(str)
    def removeRule(self, key):
        self._save([r for r in self._rules() if r['key'] != key])
        if key == self._game:
            self._set_game(None)

    @Slot(str, str, int)
    def setDeviceProfile(self, key, device, value):
        if device not in ('controller', 'mouse'):
            return
        rules = self._rules()
        for r in rules:
            if r['key'] == key:
                r[device] = max(0, int(value))
        self._save(rules)
        if key == self._game:               # playing it now: apply the new choice
            slot = self._controller if device == 'controller' else self._mouse_slot
            slot.start(int(value))
            slot.tick()

    # ---- pickers
    @Property('QVariantList', notify=lists)
    def steamGames(self):
        return self._steam

    @Property('QVariantList', notify=lists)
    def runningPrograms(self):
        return self._programs

    @Slot()
    def refreshLists(self):
        if not self.available:
            return
        self._steam = steam_games()
        self._programs = self._scanner.programs()[:60]
        self.lists.emit()

    @Property(bool, notify=devicesChanged)
    def controllerSwitchable(self):
        return self._switchable

    def _check_devices(self):
        now = self._ctl_switchable()
        if now != self._switchable:
            self._switchable = now
            self.devicesChanged.emit()

    # ---- the loop
    @Property(str, notify=changed)
    def activeKey(self):
        return self._game or ''

    @Property(str, notify=changed)
    def activeGame(self):
        for r in self.rules:
            if r['key'] == self._game:
                return r['name']
        return ''

    def _set_game(self, rule):
        key = rule['key'] if rule else None
        if key == self._game:
            return
        self._game = key
        if rule:
            self._controller.start(int(rule.get('controller') or 0))
            self._mouse_slot.start(int(rule.get('mouse') or 0))
        else:
            d = self._default()
            self._controller.stop(d['controller'])
            self._mouse_slot.stop(d['mouse'])
        self.changed.emit()

    @Slot()
    def tick(self):
        if self.enabled and self.available:
            self._set_game(pick_game(self._scanner.scan(), self._rules()))
        self._controller.tick()
        self._mouse_slot.tick()
