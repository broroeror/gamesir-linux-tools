"""Game profiles: Steam library reading, the /proc scan, and the per-device
switch/restore logic. Uses fake directories and fake devices only."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QSettings
from PySide6.QtGui import QGuiApplication

import controller_profile as profiles
import game_profiles as gp
from gs_state import state

_SETTINGS_DIR = tempfile.TemporaryDirectory()


def write(path, text, mode='w'):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode) as f:
        f.write(text)


class SteamLibrary(unittest.TestCase):
    def test_games_from_every_library_without_tools(self):
        with tempfile.TemporaryDirectory() as d:
            root, extra = os.path.join(d, 'Steam'), os.path.join(d, 'Games')
            write(f'{root}/steamapps/libraryfolders.vdf',
                  '"libraryfolders"\n{\n "0"\n {\n  "path"  "%s"\n }\n "1"\n {\n  "path"  "%s"\n }\n}\n'
                  % (root, extra))
            write(f'{root}/steamapps/appmanifest_10.acf', '"AppState"\n{\n "appid" "10"\n "name" "Zeta Game"\n}\n')
            write(f'{root}/steamapps/appmanifest_1493710.acf',
                  '"AppState"\n{\n "appid" "1493710"\n "name" "Proton Experimental"\n}\n')
            write(f'{extra}/steamapps/appmanifest_20.acf', '"AppState"\n{\n "appid" "20"\n "name" "alpha game"\n}\n')
            write(f'{extra}/steamapps/appmanifest_228980.acf',
                  '"AppState"\n{\n "appid" "228980"\n "name" "Steamworks Common Redistributables"\n}\n')
            self.assertEqual(gp.steam_games([root]),
                             [{'appid': '20', 'name': 'alpha game'}, {'appid': '10', 'name': 'Zeta Game'}])

    def test_no_steam_is_an_empty_list(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(gp.steam_games([os.path.join(d, 'nope')]), [])


class ProcessScan(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = self.dir.name

    def proc(self, pid, start, argv, env=()):
        base = os.path.join(self.root, str(pid))
        fields = ['S'] + ['0'] * 18 + [str(start)] + ['0'] * 5
        write(f'{base}/stat', f'{pid} (some (odd) name) ' + ' '.join(fields), 'w')
        write(f'{base}/cmdline', b'\0'.join(a.encode() for a in argv) + b'\0', 'wb')
        write(f'{base}/environ', b'\0'.join(e.encode() for e in env) + b'\0', 'wb')

    def test_steam_id_and_program_names(self):
        self.proc(100, 500, ['/usr/bin/bash'])
        self.proc(200, 900, ['Z:\\Games\\Elden\\eldenring.exe', '-x'], ['SteamAppId=1245620', 'HOME=/h'])
        self.proc(201, 950, ['/opt/game/run'], ['SteamGameId=1245620'])
        self.proc(300, 700, ['steam'], ['SteamAppId=0'])
        found = gp.ProcessScanner(self.root).scan()
        self.assertEqual(found['steam:1245620'], 950)       # newest process of that game
        self.assertEqual(found['exe:eldenring.exe'], 900)
        self.assertIn('exe:bash', found)
        self.assertNotIn('steam:0', found)

    def test_ended_processes_drop_out(self):
        self.proc(200, 900, ['game'], ['SteamAppId=5'])
        scan = gp.ProcessScanner(self.root)
        self.assertIn('steam:5', scan.scan())
        for f in os.listdir(f'{self.root}/200'):
            os.remove(f'{self.root}/200/{f}')
        os.rmdir(f'{self.root}/200')
        self.assertEqual(scan.scan(), {})

    def test_other_users_processes_are_skipped(self):
        self.proc(200, 900, ['game'], ['SteamAppId=5'])
        self.assertEqual(gp.ProcessScanner(self.root, uid=os.getuid() + 1).scan(), {})

    def test_programs_newest_first(self):
        self.proc(1, 10, ['/usr/bin/old'])
        self.proc(2, 30, ['/usr/bin/new'])
        self.proc(3, 20, ['/usr/bin/mid'])
        self.assertEqual(gp.ProcessScanner(self.root).programs(), ['new', 'mid', 'old'])


class PickGame(unittest.TestCase):
    def test_most_recently_started_game_wins(self):
        rules = [{'key': 'steam:1'}, {'key': 'exe:b.exe'}, {'key': 'steam:9'}]
        self.assertEqual(gp.pick_game({'steam:1': 5, 'exe:b.exe': 8, 'exe:x': 99}, rules)['key'], 'exe:b.exe')
        self.assertIsNone(gp.pick_game({'exe:x': 1}, rules))


class FakeDevice:
    def __init__(self, profile=1):
        self.profile, self.present, self.sent = profile, True, []

    def current(self):
        return self.profile if self.present else None

    def send(self, n):
        self.sent.append(n)
        self.profile = n            # switches immediately


class DeviceSlotLogic(unittest.TestCase):
    def slot(self, dev):
        return gp.DeviceSlot('x', dev.current, dev.send)

    def test_switches_for_the_game_and_back_afterwards(self):
        dev = FakeDevice(1); s = self.slot(dev)
        s.start(3); s.tick(); s.tick()
        self.assertEqual(dev.profile, 3)
        s.stop(); s.tick()
        self.assertEqual(dev.profile, 1)
        self.assertEqual(dev.sent, [3, 1])

    def test_a_hand_switch_mid_game_is_kept(self):
        dev = FakeDevice(1); s = self.slot(dev)
        s.start(3); s.tick(); s.tick()
        dev.profile = 2                 # the user picked another one
        s.tick()
        s.stop(); s.tick(); s.tick()
        self.assertEqual(dev.profile, 2)
        self.assertEqual(dev.sent, [3])

    def test_dont_change_leaves_the_device_alone(self):
        dev = FakeDevice(2); s = self.slot(dev)
        s.start(0); s.tick(); s.stop(); s.tick()
        self.assertEqual(dev.sent, [])

    def test_a_device_connecting_mid_game_is_switched_and_restored_to_its_own(self):
        dev = FakeDevice(4); dev.present = False; s = self.slot(dev)
        s.start(2); s.tick()
        self.assertEqual(dev.sent, [])
        dev.present = True; s.tick()
        self.assertEqual(dev.profile, 2)
        s.stop(); s.tick()
        self.assertEqual(dev.profile, 4)

    def test_a_device_that_never_switches_is_not_hammered(self):
        dev = FakeDevice(1); dev.send = lambda n: dev.sent.append(n)   # ignores the command
        s = self.slot(dev)
        s.start(3)
        for _ in range(20):
            s.tick()
        self.assertEqual(len(dev.sent), gp.MAX_TRIES)
        s.stop(); s.tick()
        self.assertEqual(len(dev.sent), gp.MAX_TRIES)               # nothing to undo

    def test_game_to_game_returns_to_the_original_at_the_end(self):
        dev = FakeDevice(1); s = self.slot(dev)
        s.start(3); s.tick()
        s.start(4); s.tick()
        self.assertEqual(dev.profile, 4)
        s.stop(); s.tick()
        self.assertEqual(dev.profile, 1)

    def test_a_default_replaces_the_previous_profile_afterwards(self):
        dev = FakeDevice(1); s = self.slot(dev)
        s.start(3); s.tick()
        s.stop(2); s.tick()
        self.assertEqual(dev.profile, 2)

    def test_a_default_leaves_a_device_the_game_never_touched(self):
        dev = FakeDevice(1); s = self.slot(dev)
        s.start(0); s.tick()
        s.stop(2); s.tick()
        self.assertEqual(dev.sent, [])

    def test_a_default_still_respects_a_hand_switch(self):
        dev = FakeDevice(1); s = self.slot(dev)
        s.start(3); s.tick(); s.tick()
        dev.profile = 4
        s.stop(2); s.tick()
        self.assertEqual(dev.profile, 4)

    def test_second_game_with_dont_change_puts_the_original_back(self):
        dev = FakeDevice(1); s = self.slot(dev)
        s.start(3); s.tick()
        s.start(0); s.tick()
        self.assertEqual(dev.profile, 1)


class FakeScanner:
    def __init__(self):
        self.running = {}

    def scan(self):
        return dict(self.running)

    def programs(self):
        return []


class FakeMouse:
    def __init__(self):
        self.present, self.busy, self.activeProfile, self.sent = True, False, 2, []

    def makeActive(self, sector):
        self.sent.append(sector); self.activeProfile = sector


class GameProfilesObject(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        old = (QCoreApplication.organizationName(), QCoreApplication.applicationName())
        self.addCleanup(lambda: (QCoreApplication.setOrganizationName(old[0]),
                                 QCoreApplication.setApplicationName(old[1])))
        QCoreApplication.setOrganizationName('deadband-test')
        QCoreApplication.setApplicationName('game-profiles-test')
        QSettings.setPath(QSettings.Format.NativeFormat, QSettings.Scope.UserScope, _SETTINGS_DIR.name)
        QSettings().clear()

    def make(self):
        self.scanner, self.mouse = FakeScanner(), FakeMouse()
        return gp.GameProfiles(None, self.mouse, scanner=self.scanner)

    def test_off_by_default_and_does_nothing(self):
        g = self.make()
        g.addSteamGame('5', 'Game'); g.setDeviceProfile('steam:5', 'mouse', 4)
        self.scanner.running = {'steam:5': 1}
        g.tick()
        self.assertFalse(g.enabled)
        self.assertEqual(self.mouse.sent, [])

    def test_mouse_follows_the_game(self):
        if not sys.platform.startswith('linux'):
            self.skipTest('Linux only')
        g = self.make()
        g.addSteamGame('5', 'Game'); g.setDeviceProfile('steam:5', 'mouse', 4)
        g.setEnabled(True)
        self.scanner.running = {'steam:5': 1}
        g.tick()
        self.assertEqual(g.activeGame, 'Game')
        self.assertEqual(self.mouse.activeProfile, 4)
        self.scanner.running = {}
        g.tick()
        self.assertEqual(self.mouse.activeProfile, 2)
        self.assertEqual(g.activeGame, '')

    def test_mouse_goes_to_the_default_after_the_game(self):
        if not sys.platform.startswith('linux'):
            self.skipTest('Linux only')
        g = self.make()
        g.addSteamGame('5', 'Game'); g.setDeviceProfile('steam:5', 'mouse', 4)
        g.setDefaultProfile('mouse', 1)
        self.assertEqual(g.defaults, {'controller': 0, 'mouse': 1})
        g.setEnabled(True)
        self.scanner.running = {'steam:5': 1}; g.tick()
        self.scanner.running = {}; g.tick()
        self.assertEqual(self.mouse.activeProfile, 1)

    def test_broken_default_reads_as_back_to_previous(self):
        QSettings().setValue(gp.DEFAULT_KEY, '{"controller": "x", "mouse": -3}')
        self.assertEqual(self.make().defaults, {'controller': 0, 'mouse': 0})

    def test_rules_are_stored_and_deduplicated(self):
        g = self.make()
        g.addSteamGame('5', 'Game'); g.addSteamGame('5', 'Game again')
        g.addProgram('C:\\Games\\Thing.EXE'); g.addSteamGame('not-a-number', 'x')
        self.assertEqual([r['key'] for r in g.rules], ['steam:5', 'exe:thing.exe'])
        g.removeRule('steam:5')
        self.assertEqual([r['key'] for r in g.rules], ['exe:thing.exe'])
        self.assertEqual(json.loads(QSettings().value(gp.RULES_KEY))[0]['key'], 'exe:thing.exe')

    def test_broken_stored_rules_are_ignored(self):
        QSettings().setValue(gp.RULES_KEY, '{not json')
        self.assertEqual(self.make().rules, [])
        QSettings().setValue(gp.RULES_KEY, json.dumps([{'key': 'rm -rf'}, 5, {'key': 'exe:ok'}]))
        self.assertEqual([r['key'] for r in self.make().rules], ['exe:ok'])

    def test_turning_it_off_mid_game_switches_back(self):
        if not sys.platform.startswith('linux'):
            self.skipTest('Linux only')
        g = self.make()
        g.addProgram('game'); g.setDeviceProfile('exe:game', 'mouse', 5)
        g.setEnabled(True)
        self.scanner.running = {'exe:game': 1}
        g.tick()
        self.assertEqual(self.mouse.activeProfile, 5)
        g.setEnabled(False)
        self.assertEqual(self.mouse.activeProfile, 2)


class FakePad:
    """The bridge's side of an 8K. Docked or asleep it stays connected and shows
    its last profile, but a switch command does nothing."""
    def __init__(self, active=1):
        self.connected = self.modeOk = True
        self.docked = False
        self.activeProfile, self.sent = active, []

    def dock(self, docked):
        self.docked = docked
        state['selected'] = 'pad'
        state['controllers'] = [{'id': 'pad', 'pid': 0x0575 if docked else 0x10c6}]

    def sleep(self, asleep):
        self.modeOk = not asleep

    def setProfile(self, n):
        self.sent.append(n)
        if self.modeOk and not self.docked:
            self.activeProfile = n


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux only')
class ControllerAway(unittest.TestCase):
    def setUp(self):
        QSettings().clear()
        before = profiles.active()
        profiles.set_active(profiles.G7_8K)
        self.addCleanup(profiles.set_active, before)
        saved = {k: state[k] for k in ('selected', 'controllers')}
        self.addCleanup(state.update, saved)
        self.scanner, self.pad = FakeScanner(), FakePad()
        self.pad.dock(False)
        self.g = gp.GameProfiles(self.pad, None, scanner=self.scanner)
        self.g.addProgram('game')
        self.g.setDeviceProfile('exe:game', 'controller', 2)
        self.g.setEnabled(True)

    def ticks(self, running, n=gp.MAX_TRIES + 2):
        self.scanner.running = {'exe:game': 1} if running else {}
        for _ in range(n):
            self.g.tick()

    def test_game_starts_while_the_pad_is_away(self):
        for away in (self.pad.dock, self.pad.sleep):
            with self.subTest(away.__name__):
                away(True)
                self.ticks(True)
                self.assertEqual(self.pad.sent, [])
                away(False)
                self.ticks(True)
                self.assertEqual(self.pad.activeProfile, 2)
                self.ticks(False)
                self.assertEqual(self.pad.activeProfile, 1)
                self.pad.sent.clear()

    def test_game_closes_while_the_pad_is_docked(self):
        self.ticks(True)
        self.pad.dock(True)
        self.ticks(False)
        self.pad.dock(False)
        self.ticks(False)
        self.assertEqual(self.pad.activeProfile, 1)

    def test_docked_pad_still_counts_as_switchable(self):
        self.pad.dock(True)
        self.g._check_devices()
        self.assertTrue(self.g.controllerSwitchable)


if __name__ == '__main__':
    unittest.main()
