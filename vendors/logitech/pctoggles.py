"""Where Deadband keeps the G502 X's Toggle macros (see hostmacro.py).

The mouse stores only each button's trigger key (F24, F23, ...). The steps live
here, in Deadband's settings, keyed by that trigger's HID usage:

    {"0x73": {"profile": 1, "button": 5, "steps": [...], "speed": 1.0}}

A trigger key is unique across every profile, so the listener needs no idea
which profile the mouse is running: a key maps to exactly one macro.
"""
import json

from PySide6.QtCore import QSettings

from vendors.logitech import hostmacro

SETTINGS_KEY = 'mouse/pcToggles'


def load():
    """{trigger usage: entry}; a damaged store reads as empty."""
    try:
        return parse(json.loads(QSettings().value(SETTINGS_KEY, '{}', str) or '{}'))
    except (TypeError, ValueError):
        return {}


def parse(raw):
    """The usable entries of a stored (or backed up) {trigger: entry} map."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k, e in raw.items():
        try:
            usage = int(k, 0)
        except (TypeError, ValueError):
            continue
        if usage in hostmacro.TRIGGER_NAMES and isinstance(e, dict) \
                and isinstance(e.get('steps'), list):
            out[usage] = e
    return out


def dump(toggles):
    """JSON-ready form of load()'s map; parse() reads it back."""
    return {f'0x{u:02x}': e for u, e in sorted(toggles.items())}


def save(toggles):
    QSettings().setValue(SETTINGS_KEY, json.dumps(dump(toggles)))


def macrodef(entry):
    return {'steps': entry.get('steps', []), 'speed': entry.get('speed', 1.0),
            'mode': 'pctoggle'}


def by_keycode(toggles=None):
    """{Linux keycode of the trigger: macrodef} for hostmacro.ToggleService."""
    toggles = load() if toggles is None else toggles
    return {hostmacro.hid_key(u): macrodef(e) for u, e in toggles.items()}


def entry_for(toggles, profile, button):
    """(usage, entry) of the toggle on this profile's button, or (None, None)."""
    for u, e in toggles.items():
        if e.get('profile') == profile and e.get('button') == button:
            return u, e
    return None, None


def pick_trigger(toggles, profile, button, keys_in_use):
    """The trigger usage for this button: the one it already has, else the
    highest free one from F24 down. `keys_in_use` are key usages the profile's
    buttons already send (a trigger must not collide with a real binding).
    None when all twelve are taken."""
    own, _e = entry_for(toggles, profile, button)
    if own is not None:
        return own
    taken = set(toggles) | set(keys_in_use)
    for usage, _code in hostmacro.TRIGGERS:
        if usage not in taken:
            return usage
    return None
