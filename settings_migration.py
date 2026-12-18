import json
import math

from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor

from i18n import LANGUAGES

OLD_ORG = 'gamesir-linux'
OLD_APP = 'GameSir Cyclone 2'
VERSION_KEY = 'settings/schemaVersion'
VERSION = 1
DENSITIES = {'compact', 'comfortable', 'cozy'}
FILLS = {'crop', 'fit', 'stretch', 'tile'}
JSON_KEYS = ('appearance/themeJson', 'appearance/bgPatternJson',
             'appearance/ctrlPicJson', 'controllers/namesJson')
THEME_KEYS = {'accent', 'bg', 'bgGlow', 'card', 'cardBorder', 'navBar',
              'button', 'track', 'ringSelect', 'text', 'textDim'}


def _parse_obj(value):
    try:
        parsed = json.loads(value if isinstance(value, str) else '')
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _fix_json(key, value):
    data = _parse_obj(value)
    if data is None:
        return '{}'
    if key == 'appearance/themeJson':
        fixed = {k: v for k, v in data.items()
                 if k not in THEME_KEYS or (isinstance(v, str) and QColor(v).isValid())}
    elif key in ('appearance/ctrlPicJson', 'controllers/namesJson'):
        fixed = {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}
    else:
        fixed = {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, dict)}
    return value if fixed == data else json.dumps(fixed, separators=(',', ':'))


def _normalize(settings):
    if settings.contains('language'):
        if settings.value('language', '', str) not in dict(LANGUAGES):
            settings.setValue('language', '')
    if settings.contains('appearance/density'):
        if settings.value('appearance/density', '', str) not in DENSITIES:
            settings.setValue('appearance/density', 'comfortable')
    if settings.contains('appearance/bgFill'):
        if settings.value('appearance/bgFill', '', str) not in FILLS:
            settings.setValue('appearance/bgFill', 'crop')
    if settings.contains('appearance/bgDim'):
        try:
            dim = float(settings.value('appearance/bgDim'))
            if not math.isfinite(dim):
                dim = 0.55
        except (TypeError, ValueError):
            dim = 0.55
        dim = min(1.0, max(0.0, dim))
        if settings.value('appearance/bgDim') != dim:
            settings.setValue('appearance/bgDim', dim)
    for key in JSON_KEYS:
        if settings.contains(key):
            value = settings.value(key, '', str)
            fixed = _fix_json(key, value)
            if fixed != value:
                settings.setValue(key, fixed)


def migrate_settings(settings=None, legacy=None):
    if settings is None:
        settings = QSettings()
    try:
        version = int(settings.value(VERSION_KEY, 0))
    except (TypeError, ValueError):
        version = 0
    if version < VERSION:
        if legacy is None:
            legacy = QSettings(OLD_ORG, OLD_APP)
        copied = 0
        for key in legacy.allKeys():
            if key != VERSION_KEY and not settings.contains(key):
                settings.setValue(key, legacy.value(key))
                copied += 1
        if copied:
            print(f'[deadband] migrated {copied} setting(s) from "{OLD_APP}"')
        settings.setValue(VERSION_KEY, VERSION)
    _normalize(settings)
    settings.sync()
