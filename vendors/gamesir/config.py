"""
GameSir Cyclone 2 - per-profile config register map
===================================================
Offsets within a PROFILE bank. byte2 of the read/write command selects the
profile: bank 0x01..0x04 = profiles 1..4 (each a ~0x2a0-byte image). Bank 0x20
is lighting (handled in gamesir_led). Map reverse-engineered from USB captures
of the official app (see USBPcap Controller Tests/ + the assistant memory file).

Writes auto-persist to flash; no commit command is needed.

All scalar values are stored as raw 0..100 (percent) unless noted. The official
app rewrites a small block (mode byte + a few neighbours) for curves and the
hair-trigger toggle, so we replay the exact captured blocks for those.

EDIT BANK: edits target the SELECTED profile's own bank (profile 1..4 -> bank
0x01..0x04) via profile_bank(). An earlier theory had bank 0x01 as a live working
copy of whatever profile was active, but in practice that just wrote profile 1 no
matter which profile was selected, so we address each profile's bank directly.
"""

# --- scalar fields (addr, length) ------------------------------------------
VIB_L = 0x0020         # vibration strength left  (raw 0..100; default 75)
VIB_R = 0x0021         # vibration strength right (raw 0..100; default 75)
POLL_RATE = 0x002e     # 0=250Hz, 1=500Hz, 2=1000Hz (default 2)

LT_DZ_MIN = 0x01f1     # trigger (LT) deadzone min   (default 5)
LT_DZ_MAX = 0x01f2     # trigger (LT) deadzone max   (default 95)
LT_ADZ_MIN = 0x01f3    # trigger anti-deadzone min   (default 0)
LT_ADZ_MAX = 0x01f4    # trigger anti-deadzone max   (default 100)
LT_HAIR = 0x01fa       # hair-trigger mode (block, see HAIR_MODES)
LT_CURVE = 0x01fe      # trigger response curve (block, see CURVE_BLOCKS)

# Right trigger (RT): CONFIRMED as the LT block mirrored at +0x1c
# (16_rt_testing_complete.pcapng: dz/adz min+max, hair, and curve all landed at
# LT_* + 0x1c, matching the edit order exactly). No longer inferred.
RT_OFFSET = 0x1c
RT_DZ_MIN = LT_DZ_MIN + RT_OFFSET     # 0x020d
RT_DZ_MAX = LT_DZ_MAX + RT_OFFSET     # 0x020e
RT_ADZ_MIN = LT_ADZ_MIN + RT_OFFSET   # 0x020f
RT_ADZ_MAX = LT_ADZ_MAX + RT_OFFSET   # 0x0210
RT_HAIR = LT_HAIR + RT_OFFSET         # 0x0216
RT_CURVE = LT_CURVE + RT_OFFSET       # 0x021a

ST_TRAJ = 0x0227       # left stick trajectory: 0=circle, 1=raw
ST_DZ_MIN = 0x0229     # left stick deadzone min  (default 10)
ST_DZ_MAX = 0x022a     # left stick deadzone max  (default 100)
ST_ADZ_MIN = 0x022b    # left stick anti-dz min   (default 0)
ST_ADZ_MAX = 0x022c    # left stick anti-dz max   (default 100)
ST_CURVE = 0x022e      # left stick sensitivity curve (block, see CURVE_BLOCKS)

# Right stick (RS): CAPTURED as the left-stick block mirrored at +0x20
# (15_rs_testing.pcapng: trajectory/deadzone min+max/anti-dz min+max/curve all
# landed at ST_* + 0x20, matching the edit order). Confirmed, not inferred.
RS_OFFSET = 0x20
RS_TRAJ = ST_TRAJ + RS_OFFSET        # 0x0247
RS_DZ_MIN = ST_DZ_MIN + RS_OFFSET    # 0x0249
RS_DZ_MAX = ST_DZ_MAX + RS_OFFSET    # 0x024a
RS_ADZ_MIN = ST_ADZ_MIN + RS_OFFSET  # 0x024b
RS_ADZ_MAX = ST_ADZ_MAX + RS_OFFSET  # 0x024c
RS_CURVE = ST_CURVE + RS_OFFSET      # 0x024e

# --- enumerated fields ------------------------------------------------------
POLL_RATES = ['250 Hz', '500 Hz', '1000 Hz']        # index == raw value

TRAJ = [('Circle', 0x00), ('Raw', 0x01)]

# Hair-trigger: the app writes mode + a couple of neighbour bytes. Replay them.
HAIR_MODES = [
    ('Off',      [0x00, 0x0a, 0x5a]),
    ('Adaptive', [0x81, 0x01, 0x64]),
    ('Fixed',    [0x82]),
]

# Response curves (shared format for trigger 0x01fe and stick 0x022e):
#   [type, 0x64, 0x00, 0x00, p0, p1, p2, p3, p4, p5]
# 'Custom' is whatever the user drew in the app; we only offer the 3 presets.
CURVE_BLOCKS = [
    ('Linear',  [0x00, 0x64, 0x00, 0x00, 0x28, 0x29, 0x80, 0x80, 0xd7, 0xd6]),
    ('Concave', [0x01, 0x64, 0x00, 0x00, 0x5e, 0x17, 0xb0, 0x4f, 0xe8, 0xa1]),
    ('S-Curve', [0x02, 0x64, 0x00, 0x00, 0x28, 0x4d, 0x80, 0x80, 0xd7, 0xb3]),
]
CURVE_NAMES = [name for name, _ in CURVE_BLOCKS]
CURVE_ITEMS = CURVE_NAMES + ['Custom']   # Custom = user-drawn control points

# A custom curve is three (x, y) control points (each 0..255) written under
# type byte 0x03, in the same 10-byte block format as the presets. The default
# shape is Linear's points (a sane neutral starting curve).
CUSTOM_TYPE = 0x03
CUSTOM_DEFAULT = [(0x28, 0x29), (0x80, 0x80), (0xd7, 0xd6)]


def curve_block(name):
    """Bytes to write for a curve selection. A preset writes its full block;
    'Custom' (no points given) falls back to the default custom shape. The GUI
    normally passes points via custom_curve_block() for a complete definition."""
    for n, blk in CURVE_BLOCKS:
        if n == name:
            return blk
    return custom_curve_block(CUSTOM_DEFAULT)


def custom_curve_block(points):
    """10-byte block for a custom curve from three (x, y) control points
    (each clamped 0..255): [0x03, 0x64, 0x00, 0x00, x0,y0,x1,y1,x2,y2]."""
    flat = []
    for x, y in points:
        flat += [max(0, min(255, int(x))), max(0, min(255, int(y)))]
    return [CUSTOM_TYPE, 0x64, 0x00, 0x00, *flat]


def warp_points(points, intensity):
    """Warp a preset's standard control points to `intensity` (0..100). The
    official app stores the curve's strength both in block byte +1 AND baked into
    the points: intensity 100 = the standard shape, 0 = its inverse (reflected
    across the y=x diagonal, i.e. x<->y swapped), 50 = linear. Points move as a
    linear blend between P and transpose(P) -- verified against the captured
    intensity sweeps (16_rt / 17_lt) to within calibration noise."""
    f = max(0, min(100, intensity)) / 100.0
    return [(round(x * f + y * (1 - f)), round(y * f + x * (1 - f)))
            for x, y in points]


def _s_sigmoid(x, a):
    """Symmetric S: y = x^a/(x^a+(1-x)^a). a>1 = steep middle (standard S),
    a<1 = flat middle (inverse), a=1 = linear."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    xa = x ** a
    return xa / (xa + (1 - x) ** a)


def preset_curve_block(name, intensity):
    """Full 10-byte block for a named preset at a given intensity (0..100):
    [type, intensity, 0, 0, points]. The S-Curve is sampled from a smooth steep-
    middle sigmoid (a = 2^((I-50)/50): 100 standard, 50 linear, 0 inverse) so the
    stored points match the rendered curve; the others warp their preset points.
    Returns None for an unknown name."""
    for n, blk in CURVE_BLOCKS:
        if n == name:
            if name == 'S-Curve':
                a = 2 ** ((max(0, min(100, intensity)) - 50) / 50.0)
                pts = [(x, round(_s_sigmoid(x / 255.0, a) * 255)) for x in (40, 128, 215)]
            else:
                pts = warp_points(curve_points(blk), intensity)
            flat = []
            for x, y in pts:
                flat += [max(0, min(255, int(x))), max(0, min(255, int(y)))]
            return [blk[0], max(0, min(100, int(intensity))), 0x00, 0x00, *flat]
    return None


def curve_points(block):
    """Decode a stored curve block's three (x, y) control points from bytes
    4..9. Falls back to CUSTOM_DEFAULT if the block is too short."""
    if len(block) < 10:
        return [tuple(p) for p in CUSTOM_DEFAULT]
    pts = block[4:10]
    return [(pts[0], pts[1]), (pts[2], pts[3]), (pts[4], pts[5])]


def curve_index(value):
    """Combo index for a stored curve type byte (-> 'Custom' if not a preset)."""
    idx = enum_index(value, CURVE_BLOCKS, default=-1)
    return idx if idx >= 0 else len(CURVE_BLOCKS)


def profile_bank(profile):
    """Profile number (1..4) IS the register bank. None when unknown."""
    return profile if profile in (1, 2, 3, 4) else None


# Reads needed to populate the editor: (addr, length) per scalar/block field.
# The reader thread fulfils these against the active profile bank.
# Curve blocks read 10 bytes (type + the three control points) so the custom
# editor can repopulate; all other fields are single scalars.
READ_FIELDS = [
    (VIB_L, 1), (VIB_R, 1), (POLL_RATE, 1),
    (LT_DZ_MIN, 1), (LT_DZ_MAX, 1), (LT_ADZ_MIN, 1), (LT_ADZ_MAX, 1),
    (LT_HAIR, 1), (LT_CURVE, 10),
    (RT_DZ_MIN, 1), (RT_DZ_MAX, 1), (RT_ADZ_MIN, 1), (RT_ADZ_MAX, 1),
    (RT_HAIR, 1), (RT_CURVE, 10),
    (ST_TRAJ, 1), (ST_DZ_MIN, 1), (ST_DZ_MAX, 1),
    (ST_ADZ_MIN, 1), (ST_ADZ_MAX, 1), (ST_CURVE, 10),
    (RS_TRAJ, 1), (RS_DZ_MIN, 1), (RS_DZ_MAX, 1),
    (RS_ADZ_MIN, 1), (RS_ADZ_MAX, 1), (RS_CURVE, 10),
]


# Human-readable name per config address, for labelled backups (see
# gamesir_backup). Remap-record addresses are named from REMAP_SLOTS instead
# (see field_name), so they're not duplicated here.
FIELD_NAMES = {
    VIB_L: 'Vibration L', VIB_R: 'Vibration R', POLL_RATE: 'Poll rate',
    LT_DZ_MIN: 'LT deadzone min', LT_DZ_MAX: 'LT deadzone max',
    LT_ADZ_MIN: 'LT anti-deadzone min', LT_ADZ_MAX: 'LT anti-deadzone max',
    LT_HAIR: 'LT hair-trigger', LT_CURVE: 'LT response curve',
    RT_DZ_MIN: 'RT deadzone min', RT_DZ_MAX: 'RT deadzone max',
    RT_ADZ_MIN: 'RT anti-deadzone min', RT_ADZ_MAX: 'RT anti-deadzone max',
    RT_HAIR: 'RT hair-trigger', RT_CURVE: 'RT response curve',
    ST_TRAJ: 'Left stick trajectory', ST_DZ_MIN: 'Left stick deadzone min',
    ST_DZ_MAX: 'Left stick deadzone max', ST_ADZ_MIN: 'Left stick anti-deadzone min',
    ST_ADZ_MAX: 'Left stick anti-deadzone max', ST_CURVE: 'Left stick curve',
    RS_TRAJ: 'Right stick trajectory', RS_DZ_MIN: 'Right stick deadzone min',
    RS_DZ_MAX: 'Right stick deadzone max', RS_ADZ_MIN: 'Right stick anti-deadzone min',
    RS_ADZ_MAX: 'Right stick anti-deadzone max', RS_CURVE: 'Right stick curve',
}


def enum_index(value, table, default=0):
    """Index of the row in `table` whose code (table[i][1] or table[i][1][0])
    matches `value`; default if none match (e.g. a Custom curve)."""
    for i, (_name, code) in enumerate(table):
        head = code[0] if isinstance(code, list) else code
        if head == value:
            return i
    return default


# --- button remap ----------------------------------------------------------
# Each remappable input has a 7-byte record; we only touch its first two bytes:
#   [enabled (0x01/0x00), target_code]
# leaving the other mapping slots and Continuous Trigger flag untouched.
# Clearing = [0x00, 0x00].
# Decoded from captures 10_*..14_*. '*' = inferred from the regular 7-byte stride
# / "code == index+1" pattern rather than directly captured (high confidence).

REMAP_SLOTS = [           # SOURCE button -> its record address (bank 0x01)
    ('Dpad Up',    0x0042),
    ('Dpad Down',  0x0049),
    ('Dpad Left',  0x0050),
    ('Dpad Right', 0x0057),   # *
    ('LB',         0x005e),
    ('RB',         0x0065),
    ('LS',         0x006c),
    ('RS',         0x0073),
    ('A',          0x007a),
    ('B',          0x0081),
    ('X',          0x0088),
    ('Y',          0x008f),
    ('L4',         0x00b2),
    ('R4',         0x0151),
    ('LT',         0x01f5),
    ('RT',         0x0211),
    # The record before View (0x0096) is Home, which isn't remappable.
    # View/Menu/Capture verified on hardware 2026-10-06 (View -> A).
    ('View',       0x009d),
    ('Menu',       0x00a4),
    ('Capture',    0x00ab),
]

# Cyclone 2 only: the Continuous Trigger flag sits four bytes after a record's
# enable byte, paddle and trigger records included. Verified on hardware
# 2026-10-06 (L4 -> RT toggled); see docs/CONTINUOUS-TRIGGER.md.
CONTINUOUS_TRIGGER_SLOTS = tuple((name, addr + 4) for name, addr in REMAP_SLOTS)


def continuous_trigger_state(raw):
    """0/1 for a known flag; -1 for missing, short or unknown firmware data."""
    if (raw is not None and len(raw) == 1 and type(raw[0]) is int
            and raw[0] in (0, 1)):
        return raw[0]
    return -1

REMAP_TARGETS = [         # what a source can be mapped TO -> code byte
    ('Dpad Up',    0x01),     # *
    ('Dpad Down',  0x02),     # *
    ('Dpad Left',  0x03),     # *
    ('Dpad Right', 0x04),
    ('LB',         0x05),
    ('RB',         0x06),
    ('LS',         0x07),
    ('RS',         0x08),     # *
    ('A',          0x09),
    ('B',          0x0a),
    ('X',          0x0b),
    ('Y',          0x0c),
    ('LT',         0x13),
    ('RT',         0x14),
    ('Disabled',   0xff),
]
REMAP_NONE = 'Default'    # not remapped; written as [00 00]
REMAP_ITEMS = [REMAP_NONE] + [name for name, _ in REMAP_TARGETS]

# --- keyboard + mouse targets (both controllers accept these; caps 29/30) ------
# The controller can emit keyboard/mouse HID. A target is written just like a
# gamepad remap ([type=0x01, code]); the CODE picks the category by range. The
# keyboard is a complete row-major enumeration of the US layout starting at
# ESC=0x32 (verified against 12 captured anchors: A=0x5c, D=0x5e, C=0x6b, B=0x6d,
# E=0x50, 1=0x40, F1=0x33, LShift=0x68, LCtrl=0x74, ...).
# Each key is (label, width-units) so the picker can draw a real keyboard shape.
_KB_ROWS = [
    [('Esc', 1), ('F1', 1), ('F2', 1), ('F3', 1), ('F4', 1), ('F5', 1), ('F6', 1),
     ('F7', 1), ('F8', 1), ('F9', 1), ('F10', 1), ('F11', 1), ('F12', 1)],
    [('`', 1), ('1', 1), ('2', 1), ('3', 1), ('4', 1), ('5', 1), ('6', 1), ('7', 1),
     ('8', 1), ('9', 1), ('0', 1), ('-', 1), ('=', 1), ('Backspace', 2)],
    [('Tab', 1.5), ('Q', 1), ('W', 1), ('E', 1), ('R', 1), ('T', 1), ('Y', 1),
     ('U', 1), ('I', 1), ('O', 1), ('P', 1), ('[', 1), (']', 1), ('\\', 1.5)],
    [('Caps', 1.75), ('A', 1), ('S', 1), ('D', 1), ('F', 1), ('G', 1), ('H', 1),
     ('J', 1), ('K', 1), ('L', 1), (';', 1), ("'", 1), ('Enter', 2.25)],
    [('LShift', 2.25), ('Z', 1), ('X', 1), ('C', 1), ('V', 1), ('B', 1), ('N', 1),
     ('M', 1), (',', 1), ('.', 1), ('/', 1), ('RShift', 2.75)],
    [('LCtrl', 1.25), ('Win', 1.25), ('LAlt', 1.25), ('Space', 8.75),
     ('RAlt', 1.25), ('RCtrl', 1.25)],
]


def _build_keyboard():
    out, code = [], 0x32
    for row in _KB_ROWS:
        for name, _w in row:
            out.append((name, code)); code += 1
    return out


KEYBOARD_TARGETS = _build_keyboard()          # (name, code), ESC=0x32 .. RCtrl=0x79


def keyboard_rows():
    """Rows of {name, code, w} for a keyboard-shaped picker layout."""
    rows, code = [], 0x32
    for row in _KB_ROWS:
        r = []
        for name, w in row:
            r.append({'name': name, 'code': code, 'w': w}); code += 1
        rows.append(r)
    return rows
# Left/Middle/Right confirmed (0xc8/0xc9/0xca); the rest extrapolated from the
# mouse tab's order — verify Mouse4/5 + scroll live.
MOUSE_TARGETS = [
    ('Left Click', 0xc8), ('Middle Click', 0xc9), ('Right Click', 0xca),
    ('Mouse 4', 0xcb), ('Mouse 5', 0xcc), ('Scroll Up', 0xcd), ('Scroll Down', 0xce),
]

# "Numeric Keypad" tab (media / navigation / volume / arrows / numpad), codes
# 0x7a-0x9b. Each one was assigned to a button and its output read from evdev on a
# Cyclone 2 and an 8K (#47); the same codes as the G7 Pro's numpad. The order is
# the USB HID one except the arrows (Up, Down, Left, Right). Numpad keys are
# prefixed "Num " to tell them from the main keyboard's digits/operators. Rows
# roughly mirror the app's layout: nav/media on the left, the numpad on the right.
_NP_ROWS = [
    [('Play/Pause', 0x95, 1.5), ('Prev', 0x98, 1.5), ('Next', 0x97, 1.6),
     ('NumLock', 0x84, 1.7), ('Num /', 0x85, 1.1), ('Num *', 0x86, 1.1), ('Num -', 0x87, 1.1)],
    [('Insert', 0x7a, 1.5), ('Home', 0x7b, 1.5), ('PgUp', 0x7c, 1.6),
     ('Num 7', 0x92, 1.1), ('Num 8', 0x93, 1.1), ('Num 9', 0x94, 1.1), ('Num +', 0x88, 1.1)],
    [('Delete', 0x7d, 1.5), ('End', 0x7e, 1.5), ('PgDn', 0x7f, 1.6),
     ('Num 4', 0x8f, 1.1), ('Num 5', 0x90, 1.1), ('Num 6', 0x91, 1.1), ('Stop', 0x96, 1.1)],
    [('Vol -', 0x9a, 1.5), ('Mute', 0x9b, 1.5), ('Vol +', 0x99, 1.6),
     ('Num 1', 0x8c, 1.1), ('Num 2', 0x8d, 1.1), ('Num 3', 0x8e, 1.1), ('Num Enter', 0x8a, 1.7)],
    [('Up', 0x80, 1.5), ('Left', 0x82, 1.5), ('Down', 0x81, 1.6), ('Right', 0x83, 1.1),
     ('Num 0', 0x8b, 1.1), ('Num .', 0x89, 1.1)],
]
NUMPAD_TARGETS = [(n, c) for row in _NP_ROWS for (n, c, _w) in row]


def numpad_rows():
    """Rows of {name, code, w} for a numpad-shaped picker layout."""
    return [[{'name': n, 'code': c, 'w': w} for (n, c, w) in row] for row in _NP_ROWS]


# categories for a target picker (macros + remaps). 'Buttons' = the gamepad set.
TARGET_CATEGORIES = [
    ('Buttons',  [(n, c) for n, c in REMAP_TARGETS if c != 0xff]),
    ('Keyboard', KEYBOARD_TARGETS),
    ('Numpad',   NUMPAD_TARGETS),
    ('Mouse',    MOUSE_TARGETS),
]
_CODE_TO_LABEL = {c: n for _cat, items in TARGET_CATEGORIES for n, c in items}
# GameSir Connect's SHIFT (hold for the profile's second layer) stores this
# target code (#87). Deadband shows it by name and leaves it alone, but can't set
# it or edit the shift layer yet, so it is NOT one of the offered targets.
SHIFT_CODE = 0xE7
_CODE_TO_LABEL.setdefault(SHIFT_CODE, 'Shift')


def target_label(code):
    """Human name for any target code (gamepad / keyboard / mouse)."""
    return _CODE_TO_LABEL.get(code, '0x%02x' % code)


def remap_target_name(enable, code):
    """Combo label for a record's [enable, code] bytes."""
    if not enable:
        return REMAP_NONE
    for name, c in REMAP_TARGETS:
        if c == code:
            return name
    return f'0x{code:02x}'    # captured something we haven't named yet


def remap_write_bytes(target_name):
    """The 2 bytes to write for a chosen target ('Default' clears the remap)."""
    if target_name == REMAP_NONE:
        return [0x00, 0x00]
    for name, c in REMAP_TARGETS:
        if name == target_name:
            return [0x01, c]
    return [0x00, 0x00]


# A button record starts [type, target, key2, key3, flag]: the two bytes after
# the target hold the extra keys of a key combo set in GameSir's app (01 74 68 81
# = LCtrl+LShift+Down, #47), and byte 4 is the Cyclone's Continuous Trigger flag
# (CONTINUOUS_TRIGGER_SLOTS), which a rebind must leave alone. A 2-byte write left
# an old combo's keys behind, so rebinding sent the leftovers too.
COMBO_KEYS = 2


# Key combos (#30): the record's target plus up to two extra keys, e.g. 01 74 68 3e
# = Ctrl+Shift+F12. Verified on a Cyclone 2 that the pad sends modifiers first
# whatever order they're stored in, so combos are kept in one canonical order.
# Inside the app a combo is ONE int (the codes packed low byte first) so the
# remap plumbing that carries a single target code carries a combo unchanged;
# anything above 0xff is a combo.
COMBO_MODIFIERS = (0x74, 0x68, 0x76, 0x75)        # Ctrl, Shift, Alt, Win
COMBO_MAX_KEYS = 1 + COMBO_KEYS


def pack_combo(codes):
    """Codes -> the app's single remap value: a plain code for one key, else
    the codes (modifiers first, in COMBO_MODIFIERS order) packed into one int."""
    codes = [c & 0xff for c in codes if c]
    mods = [c for c in COMBO_MODIFIERS if c in codes]
    rest = [c for c in codes if c not in COMBO_MODIFIERS]
    ordered = (mods + rest)[:COMBO_MAX_KEYS]
    if len(ordered) <= 1:
        return ordered[0] if ordered else -1
    return sum(c << (8 * i) for i, c in enumerate(ordered))


def unpack_combo(value):
    """The app's remap value -> the codes it stands for (one, or a combo)."""
    if value < 0:
        return []
    return [(value >> (8 * i)) & 0xff for i in range(COMBO_MAX_KEYS) if (value >> (8 * i)) & 0xff]


def decode_remap_record(rec):
    """[type, target, key2, key3, ...] -> the app's remap value (-1 = unmapped)."""
    if not rec or not rec[0]:
        return -1
    return pack_combo(rec[1:1 + COMBO_MAX_KEYS]) if len(rec) > 1 else 0


_COMBO_SHORT = {'LCtrl': 'Ctrl', 'LShift': 'Shift', 'LAlt': 'Alt'}


def combo_label(value, label):
    """'Ctrl+Shift+F12' for a combo, using `label(code)` for each key."""
    return '+'.join(_COMBO_SHORT.get(label(c), label(c)) for c in unpack_combo(value))


def full_remap_record(data):
    """A record padded with cleared combo keys, so a rebind replaces any combo
    stored there rather than adding to it; a combo's own keys are kept."""
    data = list(data[:1 + COMBO_MAX_KEYS])
    return data + [0x00] * (1 + COMBO_MAX_KEYS - len(data))


def field_name(addr):
    """Human-readable label for a config/remap address, for readable backups.
    Falls back to the bare hex address if we haven't named it."""
    if addr in FIELD_NAMES:
        return FIELD_NAMES[addr]
    for name, a in REMAP_SLOTS:
        if a == addr:
            return f'Remap {name}'
    return f'0x{addr:04x}'
