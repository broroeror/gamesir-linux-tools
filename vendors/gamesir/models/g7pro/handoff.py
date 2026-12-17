"""Opt-in xpad hand-off for the G7 Pro on firmware 2.55 (#88).

Measured on a Shadow Ember (pad firmware 2.55, dongle 1.57; 109b cable, 109c
dongle): the GIP start-up the kernel's xpad driver sends to every 0x3537 GIP
pad moves it out of its configuration identity within milliseconds, so with
xpad bound Deadband can never hold a configuration session. Keeping xpad off
the pad fixes that, but then nothing moves it into its game mode for games.

The hand-off is two udev rules plus a small helper, for 3537:109b/109c only
(other GameSir pads keep xpad):

  81-deadband-g7-no-xpad.rules   replaces 80-drivers.rules' `kmod load` for
                                 the pad's vendor-class interfaces, so udev
                                 doesn't load xpad for it;
  71-deadband-g7-game-mode.rules runs the helper when the pad shows up in a
                                 configuration identity: it sends xpad's
                                 start-up itself (and SET_INTERFACE(1, 0),
                                 which is what switches the cable identity),
                                 unless Deadband wants a configuration session
                                 (the lock file below).

Deadband itself sends the same start-up when it lets go of the pad, while the
hand-off is installed. Nothing here installs anything: Settings -> Controllers
writes the files to a folder and shows the commands to copy them in or take
them out.
"""
from __future__ import annotations

import atexit
import os
import time

PIDS = (0x109B, 0x109C)
RULES_DIR = '/etc/udev/rules.d'
NO_XPAD_RULE = '81-deadband-g7-no-xpad.rules'
GAME_MODE_RULE = '71-deadband-g7-game-mode.rules'
HELPER_PATH = '/usr/local/libexec/deadband-g7-game-mode'
HELPER_SOURCE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             'game_mode_helper.py')
LOCK_NAME = 'deadband-g7-config.lock'

# xpad.c's xboxone_init_packets for 0x3537: power on, LED on, auth done.
GAME_MODE_INIT = (bytes.fromhex('05 20 00 01 00'), bytes.fromhex('0a 20 01 03 00 01 14'),
                  bytes.fromhex('06 20 02 02 01 00'))

_PRODUCTS = '|'.join(f'{pid:04x}' for pid in PIDS)

_PRODUCT_KEYS = '|'.join(f'3537/{pid:x}/*' for pid in PIDS)

NO_XPAD_RULES = f"""\
# Deadband: keep xpad off the GameSir G7 Pro Shadow Ember (3537:109b cable,
# 3537:109c dongle) so firmware 2.55 stays configurable (#88). Installed from
# Settings -> Controllers; remove it there too.
#
# 80-drivers.rules queues `kmod load` for every interface with a MODALIAS. This
# file runs after it and REPLACES (RUN=, not +=) that for the pad's vendor-class
# interfaces only, so udev loads no module because of them. Every other
# controller, GameSir ones included, keeps xpad. If xpad is already loaded
# for another pad, it still binds this one: `sudo rmmod xpad` first.
#
# Matched on the event's own keys, not on sysfs attributes (ATTRS{{...}}): the
# pad can leave an identity ~0.1 s after it appears, and by the time udev
# handles the interface event its sysfs is gone, so an ATTRS match fails and
# xpad gets loaded anyway.
ACTION=="add", SUBSYSTEM=="usb", ENV{{DEVTYPE}}=="usb_interface", ENV{{PRODUCT}}=="{_PRODUCT_KEYS}", ENV{{INTERFACE}}=="255/*", RUN="/bin/true"
"""

GAME_MODE_RULES = f"""\
# Deadband: with xpad kept off the G7 Pro (81-deadband-g7-no-xpad.rules), send
# the pad to its game mode when it shows up, unless Deadband is configuring
# it (#88). Installed from Settings -> Controllers; remove it there too.
ACTION=="add", SUBSYSTEM=="usb", ENV{{DEVTYPE}}=="usb_device", ATTR{{idVendor}}=="3537", ATTR{{idProduct}}=="{_PRODUCTS}", RUN+="{HELPER_PATH} $sys$devpath"
"""


def applies(pid) -> bool:
    return pid in PIDS


def installed() -> bool:
    return os.path.exists(os.path.join(RULES_DIR, NO_XPAD_RULE))


def staging_dir() -> str:
    base = os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache')
    return os.path.join(base, 'deadband', 'g7-xpad-handoff')


def write_files(folder=None) -> str:
    """Write the two rules and the helper where the install commands copy
    them from. Returns the folder."""
    folder = folder or staging_dir()
    os.makedirs(folder, exist_ok=True)
    with open(HELPER_SOURCE, encoding='utf-8') as stream:
        helper = stream.read()
    for name, text in ((NO_XPAD_RULE, NO_XPAD_RULES), (GAME_MODE_RULE, GAME_MODE_RULES),
                       ('deadband-g7-game-mode', helper)):
        with open(os.path.join(folder, name), 'w', encoding='utf-8') as stream:
            stream.write(text)
    return folder


def install_commands(folder) -> str:
    return (f'sudo install -Dm755 "{folder}/deadband-g7-game-mode" {HELPER_PATH}\n'
            f'sudo install -m644 "{folder}/{NO_XPAD_RULE}" "{folder}/{GAME_MODE_RULE}" '
            f'{RULES_DIR}/\n'
            'sudo udevadm control --reload-rules\n'
            'sudo rmmod xpad    # only if it is loaded; then replug the controller')


def remove_commands() -> str:
    return (f'sudo rm -f {RULES_DIR}/{NO_XPAD_RULE} {RULES_DIR}/{GAME_MODE_RULE} '
            f'{HELPER_PATH}\n'
            'sudo udevadm control --reload-rules\n'
            '# then replug the controller')


def hand_to_games(handle, sleep=time.sleep):
    """Send xpad's start-up and SET_INTERFACE(1, 0) on a claimed configuration
    handle. Best effort, never raises."""
    for packet in GAME_MODE_INIT:
        try:
            handle.write(packet)
        except Exception:
            return
        sleep(0.005)
    try:
        handle.set_interface_alt(1, 0)
    except Exception:
        pass


# --- the lock the helper honours -------------------------------------------
def _lock_path():
    runtime = os.environ.get('XDG_RUNTIME_DIR')
    return os.path.join(runtime, LOCK_NAME) if runtime else None


def sync_lock(want: bool):
    """Hold the lock (our pid) while Deadband wants a configuration session;
    drop it otherwise. Only while the hand-off is installed."""
    path = _lock_path()
    if path is None:
        return
    want = want and installed()
    mine = str(os.getpid())
    try:
        try:
            with open(path, encoding='ascii') as stream:
                current = stream.read().strip()
        except OSError:
            current = None
        if want and current != mine:
            # missing, or left behind by a Deadband that was killed
            with open(path, 'w', encoding='ascii') as stream:
                stream.write(mine)
        elif not want and current == mine:
            os.unlink(path)
    except OSError:
        pass


def drop_lock():
    sync_lock(False)


atexit.register(drop_lock)
