"""
GameSir controller PROFILES  (multi-controller abstraction)
===========================================================
A `ControllerProfile` bundles everything that differs between GameSir models:
USB identity, the register-write transport, the config register map, and the
enum/block formats. The app selects the profile for whichever controller is
plugged in, so the rest of the stack (bridge, editor) works against one
controller = one profile of addresses, instead of hard-coded Cyclone constants.

Key reverse-engineering result that makes this tidy: across GameSir's vendor
family the *internal* layout of the trigger and stick config blocks is IDENTICAL
(hair at base+0x09, curve at base+0x0d, stick DZ at base+0x02, RT mirror +0x1c,
RS mirror +0x20). Only the block BASE addresses move between models. Likewise the
curve-block format, hair-trigger modes, trajectory codes and remap TARGET codes
are shared. So a profile is mostly: {USB PID, a handful of base addresses}.

Profiles include:
  * CYCLONE  - GameSir Cyclone 2 (3537:0575 / 3537:100b). Sourced from the
               existing, battle-tested `gamesir_config` so there is a single
               source of truth for the Cyclone and nothing changes for it.
  * G7 Pro   - wired (3537:109b) or dongle (3537:109c), via claimed raw USB.
  * G7 Pro 8K PC - its separate hidraw register map and feature set.
  * Super Nova - 103e dongle: remaps, vibration, stick/trigger deadzones over
                 its own command protocol; 100e wired: recognised only.
"""

from dataclasses import dataclass, field
from typing import Optional

import vendors.gamesir.config as _cy
from vendors.gamesir.models.g7pro import protocol as _g7
from vendors.gamesir.models.kaleid import protocol as _kal
from vendors.gamesir.models.g7se import protocol as _se
from vendors.gamesir.models.nova2lite import protocol as _n2l
from vendors.gamesir.models.supernova import protocol as _sn


# --- shared enums / block formats (identical across the vendor family) -------
# Response curves (shared 10-byte format for triggers and sticks):
#   [type, 0x64, 0x00, 0x00, x0,y0, x1,y1, x2,y2]
# type: 0x00 linear, 0x01 curve/concave, 0x02 s-curve, 0x03 custom (user points)
CURVE_BLOCKS = list(_cy.CURVE_BLOCKS)      # reuse the exact captured presets
CURVE_NAMES = [n for n, _ in CURVE_BLOCKS]
CURVE_ITEMS = CURVE_NAMES + ['Custom']

# Hair-trigger: mode byte + a couple of neighbours the app replays.
HAIR_MODES = list(_cy.HAIR_MODES)          # Off / Adaptive / Fixed

TRAJ = list(_cy.TRAJ)                       # ('Circle',0)/('Raw',1)

# Button remap TARGET codes: confirmed shared between Cyclone and G7 (A=0x09,
# B=0x0a, X=0x0b, Y=0x0c, LB=0x05..RT=0x14). See gamesir_config.REMAP_TARGETS.
REMAP_TARGETS = list(_cy.REMAP_TARGETS)
REMAP_NONE = _cy.REMAP_NONE
REMAP_ITEMS = [REMAP_NONE] + [n for n, _ in REMAP_TARGETS]


@dataclass
class ControllerProfile:
    """One controller model expressed as identity + a register-address map.

    Config addresses are absolute offsets within a profile bank. Fields a model
    lacks are left as None. RT_*/RS_* mirror addresses are derived in
    __post_init__ from the LT_/ST_ bases plus the per-model mirror offset.
    """
    name: str                              # display name
    short: str                             # short label (status line)
    usb_products: tuple                    # USB product ids that identify it
    wired_products: tuple = ()             # of those, the ids that are the WIRED
                                           # controller (its dongle is the rest).
                                           # Empty = this model needs another
                                           # discriminator (the Cyclone uses bcdDevice).
    write_style: str = 'cyclone'           # 'cyclone' bare 0f03 / 'g7' enveloped
    input_style: str = 'cyclone_0x12'      # 'cyclone_0x12' (vendor hidraw) / 'evdev'
    transport: str = 'hidraw'              # 'hidraw' or claimed vendor-class USB
    dz_wide: bool = False                   # analog stick/trigger deadzones are
                                           # 16-bit big-endian = percent×10 (0..1000,
                                           # the 8K high-rate block) vs 8-bit % (Cyclone)
    stick_curve_npts: int = 3               # stick response-curve control points
                                           # (8K sticks use 5, everything else 3)
    trigger_curve_npts: int = 3             # trigger response-curve control points
    profile_banks: tuple = (1, 2, 3, 4)    # banks that hold editable profiles
    factory_reset: bool = False            # a captured factory-default image exists
                                           # (gamesir_factory bytes are Cyclone-only)

    # capability hints for the editor UI (which pages/logic a model supports).
    # The whole `gamesir_led` module assumes the Cyclone keyframe/palette RGB, so
    # only 'cyclone_keyframe' models may be driven through it; others must not.
    lighting_style: str = 'none'    # 'cyclone_keyframe' / 'simple_8k' / 'none'
    diagram: str = 'cyclone'        # which controller drawing the Buttons page uses:
                                    # 'cyclone' (also the 8K/G7 Pro) or 'tarantula'
    has_motion: bool = False        # gyro Aim/Tilt config (8K)
    has_macros: bool = False        # per-paddle macro editor
    has_battery: bool = True        # False for wired-only pads with no battery
    supports_hair_thresholds: bool = True
    vibration_step: int = 1               # grip strength percent per supported level
    device_settings_style: str = 'none'

    # Vendor command 0x07 selects a profile across most of the family. The Kaleid
    # has the command but it corrupts the profile->lighting link instead of
    # switching (see models/kaleid/protocol.py), so this gates it at
    # control.set_profile() -- the one place in the app that sends it.
    software_profile_switch: bool = True

    # Sub-features of 'cyclone_keyframe' lighting. The Kaleid shares the record
    # format exactly -- its four records ARE the Cyclone's captured factory
    # presets, byte for byte -- but has none of these three.
    # Largest data payload one register READ reply can carry. TRANSPORT-dependent,
    # not model-dependent taste: the Cyclone's hidraw reply fits 56 data bytes, the
    # Kaleid's GIP body only 55 (a 5-byte header inside a 60-byte payload). Asking
    # for more than the transport carries fails SILENTLY -- the pad answers short,
    # and a caller that advances by the requested size shifts every later byte. Hit
    # for real on the Kaleid, whose 124-byte lighting record came back 2 bytes short
    # and decoded into a palette that looked plausible and was wrong.
    read_chunk: int = 56

    lighting_slot_select: bool = True   # writing bank 0x20 0x0000 selects a record
    lighting_power: bool = True         # the audio-reactive / wake / sleep block
    lighting_playback: bool = True      # vendor command 0x0d pause/resume


    # Override the Cyclone light map in models/cyclone2/led.py: one entry per
    # addressable light, as (name, default colour, the render-frame positions it
    # drives). Empty keeps the Cyclone's own four. A light may drive SEVERAL
    # positions -- the Kaleid floods a whole side from each of a pair of them --
    # and any position no light claims is a hole the renderer fills rather than
    # zeroes. Measured per model; guessing it wrong shows up as colours landing on
    # the wrong half of the pad.
    lighting_lights: tuple = ()

    # vibration
    VIB_L: Optional[int] = None
    VIB_R: Optional[int] = None

    # poll / report rate (address AND encoding vary; see poll_rates)
    POLL_RATE: Optional[int] = None
    POLL_RATES: tuple = tuple(_cy.POLL_RATES)
    SHARED_STICK_RESOLUTION: Optional[int] = None

    # trigger block: LT base + these fixed intra-block offsets, RT = +RT_OFFSET
    LT_DZ_MIN: Optional[int] = None
    LT_DZ_MAX: Optional[int] = None
    LT_ADZ_MIN: Optional[int] = None
    LT_ADZ_MAX: Optional[int] = None
    LT_HAIR: Optional[int] = None
    LT_CURVE: Optional[int] = None
    RT_OFFSET: int = 0x1c

    # stick block: LS base fields, RS = +RS_OFFSET
    ST_TRAJ: Optional[int] = None
    ST_DZ_MIN: Optional[int] = None
    ST_DZ_MAX: Optional[int] = None
    ST_ADZ_MIN: Optional[int] = None
    ST_ADZ_MAX: Optional[int] = None
    ST_CURVE: Optional[int] = None
    RS_OFFSET: int = 0x20

    # enum/format tables (shared defaults; a model can override)
    TRAJ: tuple = tuple(TRAJ)
    HAIR_MODES: tuple = tuple(HAIR_MODES)
    CURVE_BLOCKS: tuple = tuple(CURVE_BLOCKS)
    REMAP_TARGETS: tuple = tuple(REMAP_TARGETS)
    REMAP_SLOTS: tuple = ()                 # (name, addr) source-button records
    REMAP_DEFAULTS: dict = field(default_factory=dict)  # addr -> default self-code
    REMAP_SHORT: frozenset = frozenset()    # slots whose bytes after [type, target]
                                            # are unmapped: rebinds write 2 bytes only
    CONTINUOUS_TRIGGER_SLOTS: tuple = ()    # independently verified per model
    MACRO_SLOTS: tuple = ()                 # (name, addr) paddles that hold macros
    macro_max: int = 32                     # max macro steps (paddle-block dependent)
    motion: dict = field(default_factory=dict)   # per-controller gyro block map

    # model-specific registers not in the common set (name -> addr), e.g. the
    # G7's trigger-vibration, resolution, dpad options and dock settings.
    extras: dict = field(default_factory=dict)

    # RT_*/RS_* derived mirrors (filled by __post_init__)
    RT_DZ_MIN: Optional[int] = field(default=None, init=False)
    RT_DZ_MAX: Optional[int] = field(default=None, init=False)
    RT_ADZ_MIN: Optional[int] = field(default=None, init=False)
    RT_ADZ_MAX: Optional[int] = field(default=None, init=False)
    RT_HAIR: Optional[int] = field(default=None, init=False)
    RT_CURVE: Optional[int] = field(default=None, init=False)
    RS_TRAJ: Optional[int] = field(default=None, init=False)
    RS_DZ_MIN: Optional[int] = field(default=None, init=False)
    RS_DZ_MAX: Optional[int] = field(default=None, init=False)
    RS_ADZ_MIN: Optional[int] = field(default=None, init=False)
    RS_ADZ_MAX: Optional[int] = field(default=None, init=False)
    RS_CURVE: Optional[int] = field(default=None, init=False)

    def __post_init__(self):
        def mirror(base, off):
            return None if base is None else base + off
        self.RT_DZ_MIN = mirror(self.LT_DZ_MIN, self.RT_OFFSET)
        self.RT_DZ_MAX = mirror(self.LT_DZ_MAX, self.RT_OFFSET)
        self.RT_ADZ_MIN = mirror(self.LT_ADZ_MIN, self.RT_OFFSET)
        self.RT_ADZ_MAX = mirror(self.LT_ADZ_MAX, self.RT_OFFSET)
        self.RT_HAIR = mirror(self.LT_HAIR, self.RT_OFFSET)
        self.RT_CURVE = mirror(self.LT_CURVE, self.RT_OFFSET)
        self.RS_TRAJ = mirror(self.ST_TRAJ, self.RS_OFFSET)
        self.RS_DZ_MIN = mirror(self.ST_DZ_MIN, self.RS_OFFSET)
        self.RS_DZ_MAX = mirror(self.ST_DZ_MAX, self.RS_OFFSET)
        self.RS_ADZ_MIN = mirror(self.ST_ADZ_MIN, self.RS_OFFSET)
        self.RS_ADZ_MAX = mirror(self.ST_ADZ_MAX, self.RS_OFFSET)
        self.RS_CURVE = mirror(self.ST_CURVE, self.RS_OFFSET)

    # --- curve format (per side) --------------------------------------------
    # A curve block is [type, intensity, <points>]. 3-point blocks pad two zero
    # bytes after the intensity ([type,int,0,0, x0y0 x1y1 x2y2] = 10B, Cyclone +
    # 8K triggers); 5-point blocks have no padding ([type,int, 5×(x,y)] = 12B, 8K
    # sticks). So "padded" tracks point-count.
    def curve_npts(self, key):
        return self.stick_curve_npts if key in ('st', 'rs') else self.trigger_curve_npts

    def curve_padded(self, key):
        return self.curve_npts(key) == 3

    def curve_len(self, key):
        return (4 if self.curve_padded(key) else 2) + 2 * self.curve_npts(key)

    # --- read plan: (addr, length) reads to populate the editor -------------
    def read_fields(self):
        """(addr, length) pairs for every supported field. Deadzone/anti-deadzone
        read 2 bytes on a 16-bit model (dz_wide) else 1; curve blocks read their
        format length; other scalars read 1. Skips unsupported (None) fields."""
        dzlen = 2 if self.dz_wide else 1
        bytes1 = [self.VIB_L, self.VIB_R, self.POLL_RATE, self.SHARED_STICK_RESOLUTION,
                  self.ST_TRAJ, self.RS_TRAJ]
        if self.write_style == 't4n2':
            bytes1 += [self.extras.get('DPAD_SWAP'), self.extras.get('DPAD_LOCK')]
        dz = [self.LT_DZ_MIN, self.LT_DZ_MAX, self.LT_ADZ_MIN, self.LT_ADZ_MAX,
              self.RT_DZ_MIN, self.RT_DZ_MAX, self.RT_ADZ_MIN, self.RT_ADZ_MAX,
              self.ST_DZ_MIN, self.ST_DZ_MAX, self.ST_ADZ_MIN, self.ST_ADZ_MAX,
              self.RS_DZ_MIN, self.RS_DZ_MAX, self.RS_ADZ_MIN, self.RS_ADZ_MAX]
        fields = [(a, 1) for a in bytes1 if a is not None]
        fields += [(a, dzlen) for a in dz if a is not None]
        # Hair-trigger is a [mode, min, max] block: read all 3 so the editor can show
        # the adjustable min/max thresholds, not just the mode.
        fields += [(a, 3) for a in (self.LT_HAIR, self.RT_HAIR) if a is not None]
        for key, base in (('st', self.ST_CURVE), ('rs', self.RS_CURVE),
                          ('lt', self.LT_CURVE), ('rt', self.RT_CURVE)):
            if base is not None:
                fields.append((base, self.curve_len(key)))
        fields += [(addr, 1) for _name, addr in self.CONTINUOUS_TRIGGER_SLOTS]
        return fields

    def remap_len(self, addr):
        """Bytes in a button record that Deadband reads, backs up and writes:
        [type, target] plus the two combo keys on Cyclone-protocol pads (#47),
        stopping before byte 4 (the Cyclone's Continuous Trigger flag), except
        slots whose following bytes aren't mapped (REMAP_SHORT)."""
        if self.write_style == 'cyclone' and addr not in self.REMAP_SHORT:
            return 4
        return 2

    def profile_bank(self, profile):
        """Profile number -> register bank (identity map for these models)."""
        return profile if profile in self.profile_banks else None

    def field_labels(self):
        """{addr: human label} for this model's analog/vib/poll/remap fields, so a
        backup names them regardless of model (the 8K's analog addresses differ from
        the Cyclone's, so a flat address table can't cover both)."""
        pairs = [
            (self.VIB_L, 'Vibration L'), (self.VIB_R, 'Vibration R'),
            (self.POLL_RATE, 'Poll rate'),
            (self.SHARED_STICK_RESOLUTION, 'Stick resolution (both sticks)'),
            (self.ST_TRAJ, 'Left stick trajectory'), (self.RS_TRAJ, 'Right stick trajectory'),
            (self.LT_DZ_MIN, 'LT deadzone min'), (self.LT_DZ_MAX, 'LT deadzone max'),
            (self.LT_ADZ_MIN, 'LT anti-deadzone min'), (self.LT_ADZ_MAX, 'LT anti-deadzone max'),
            (self.LT_HAIR, 'LT hair-trigger'), (self.LT_CURVE, 'LT response curve'),
            (self.RT_DZ_MIN, 'RT deadzone min'), (self.RT_DZ_MAX, 'RT deadzone max'),
            (self.RT_ADZ_MIN, 'RT anti-deadzone min'), (self.RT_ADZ_MAX, 'RT anti-deadzone max'),
            (self.RT_HAIR, 'RT hair-trigger'), (self.RT_CURVE, 'RT response curve'),
            (self.ST_DZ_MIN, 'Left stick deadzone min'), (self.ST_DZ_MAX, 'Left stick deadzone max'),
            (self.ST_ADZ_MIN, 'Left stick anti-deadzone min'),
            (self.ST_ADZ_MAX, 'Left stick anti-deadzone max'), (self.ST_CURVE, 'Left stick curve'),
            (self.RS_DZ_MIN, 'Right stick deadzone min'), (self.RS_DZ_MAX, 'Right stick deadzone max'),
            (self.RS_ADZ_MIN, 'Right stick anti-deadzone min'),
            (self.RS_ADZ_MAX, 'Right stick anti-deadzone max'), (self.RS_CURVE, 'Right stick curve'),
            (self.extras.get('DPAD_SWAP') if self.write_style == 't4n2' else None, 'Swap left stick / D-pad'),
            (self.extras.get('DPAD_LOCK') if self.write_style == 't4n2' else None, 'Diagonal lock'),
        ]
        labels = {a: n for a, n in pairs if a is not None}
        for name, addr in self.REMAP_SLOTS:
            labels[addr] = 'Remap ' + name
        for name, addr in self.CONTINUOUS_TRIGGER_SLOTS:
            labels[addr] = 'Continuous Trigger ' + name
        return labels


# --- Cyclone 2 : sourced verbatim from the proven gamesir_config -------------
CYCLONE = ControllerProfile(
    name='GameSir Cyclone 2',
    short='Cyclone 2',
    # 0575 = extras/macro mode, 100b = pure XInput; 1053 = XInput identity of the
    # firmware images in the flash library (a flashed unit enumerates as this).
    usb_products=(0x0575, 0x100b, 0x1053),
    write_style='cyclone',
    input_style='cyclone_0x12',
    profile_banks=(1, 2, 3, 4),
    factory_reset=True,                     # captured Cyclone factory-default image
    lighting_style='cyclone_keyframe',      # the app's LED module IS the Cyclone's
    # Macros use the Cyclone's own RE'd paddle blocks (L4/R4) -> safe + verified.
    has_motion=True,
    has_macros=True,
    # Cyclone motion block (cap 26) — a COMPACT variant of the 8K's: 3-point curve,
    # byte-width deadzone max, single activation button, X/Y inverts, no sensitivity.
    motion={
        'act_method': 0x0266, 'act_buttons': (0x0267,), 'xaxis': 0x0268,
        'dz_min': 0x026a, 'dz_max': 0x026b, 'dz_wide': False,
        'adz_min': 0x026c, 'adz_max': 0x026d, 'adz_wide': False,
        'curve': 0x026f, 'curve_npts': 3,
        'inverts': (('Invert X', 0x027c), ('Invert Y', 0x027d)),
        'xaxis_gates_inverts': False,
        # Tilt block = Aim block + 0x21 (cap 33_cyclone_tilt: ACT_METHOD 0x0266→0x0287,
        # OUTPUT 0x0280→0x02a1, DZ_MIN 0x026a→0x028b — all +0x21). Same layout as Aim.
        'xy_scale': 0x027e, 'output': 0x0280, 'sens': None, 'tilt_offset': 0x21,
        # Directional-Macros output: 4 single-byte target-code slots
        # (top/bottom/left/right), same layout as the 8K (output+2..+5). From
        # cap 31_cyclone_dir_macros: Output=03@0x0280, then 0x0282=A/0x0283=B/
        # 0x0284=X/0x0285=Y written for Up/Down/Left/Right.
        'dir_macros': (0x0282, 0x0283, 0x0284, 0x0285),
    },

    VIB_L=_cy.VIB_L, VIB_R=_cy.VIB_R,
    POLL_RATE=_cy.POLL_RATE,
    LT_DZ_MIN=_cy.LT_DZ_MIN, LT_DZ_MAX=_cy.LT_DZ_MAX,
    LT_ADZ_MIN=_cy.LT_ADZ_MIN, LT_ADZ_MAX=_cy.LT_ADZ_MAX,
    LT_HAIR=_cy.LT_HAIR, LT_CURVE=_cy.LT_CURVE, RT_OFFSET=_cy.RT_OFFSET,
    ST_TRAJ=_cy.ST_TRAJ, ST_DZ_MIN=_cy.ST_DZ_MIN, ST_DZ_MAX=_cy.ST_DZ_MAX,
    ST_ADZ_MIN=_cy.ST_ADZ_MIN, ST_ADZ_MAX=_cy.ST_ADZ_MAX,
    ST_CURVE=_cy.ST_CURVE, RS_OFFSET=_cy.RS_OFFSET,
    REMAP_SLOTS=tuple(_cy.REMAP_SLOTS),
    # The Cyclone's standard targets plus View/Menu/Capture (codes 0e/0f/10).
    REMAP_TARGETS=tuple(_cy.REMAP_TARGETS[:-1]) + (
        ('View', 0x0e), ('Menu', 0x0f), ('Capture', 0x10), _cy.REMAP_TARGETS[-1]),
    CONTINUOUS_TRIGGER_SLOTS=_cy.CONTINUOUS_TRIGGER_SLOTS,
    MACRO_SLOTS=(('L4', 0xb2), ('R4', 0x151)),   # Cyclone has 2 back paddles
    macro_max=30,                                # tighter paddle block (R4 @0x151) -> 30 steps
)


# --- G7 Pro wired / wireless -------------------------------------------------
# 109b (wired) and 109c (dongle) are configuration-ready vendor interfaces.
# 100a is a transitional HID identity changed automatically before configuration.
# 1022 is detected separately so the UI can give the physical Menu+Share mode
# instruction, but is never written.
#
# EDITION SCOPE: the G7 Pro ships in editions that differ ONLY by USB product id
# (the same trap as the 8K's Nioh/Aimlabs pair — they all report a generic
# product string). The editions and their USB ids -- Shadow Ember, Amazon,
# White Trimode, Wuchang, and the detect-only Zenless -- live in models/g7pro/protocol.py,
# along with the evidence behind each; do not restate PIDs here (a copy of this
# list once drifted and carried a wrong claim about 1004).
#
# 3537:1004 is SHARED with the T4 Kaleid in mainline xpad's table; detect_one
# resolves it by product string. See protocol.py and issue #14.
#
# The register map looks UNIVERSAL across editions: upstream keeps its variant
# table (name + PIDs, no addresses) entirely separate from its protocol, uses
# one address map and command set with no variant branching anywhere, and treats
# an unrecognised PID as "don't know the edition name yet" rather than a
# different device. Consistent with one board in several shells, where the PID
# exists so the vendor app can show the right picture.
#
# That argument makes a new edition PLAUSIBLE. It is NOT sufficient to enable
# one: an edition earns a write path through evidence from a real pad, not by
# resembling one.
#
# CAVEAT: 100a and 1022 are NOT unique to one edition (upstream confirms 100a on
# both Shadow Ember and White Trimode, 1022 on both Shadow Ember and Zenless).
# So a pad matched on 100a alone is not provably Shadow Ember, and the transition
# aims it at 109b regardless. Untested against another edition; if that turns out
# to misbehave, gate the transition on something narrower than the id alone.
G7_PRO = ControllerProfile(
    name='GameSir G7 Pro',
    short='G7 Pro',
    usb_products=_g7.CONFIG_PIDS + _g7.TRANSITION_PIDS,   # derived, never hand-listed
    write_style='g7',
    input_style='g7_usb',
    transport='usb_vendor',
    profile_banks=(1, 2, 3, 4),
    supports_hair_thresholds=False,
    device_settings_style='g7pro',
    has_motion=True,
    motion=_g7.MOTION_MAP,
    VIB_L=0x0020, VIB_R=0x0021,             # grip vibration L/R
    POLL_RATE=0x0030,                       # report rate (encoding differs)
    LT_DZ_MIN=0x00cf, LT_DZ_MAX=0x00d0,
    LT_ADZ_MIN=0x00d1, LT_ADZ_MAX=0x00d2,
    LT_HAIR=0x00d8, LT_CURVE=0x00dc, RT_OFFSET=0x1c,
    ST_TRAJ=0x013d, ST_DZ_MIN=0x013f, ST_DZ_MAX=0x0140,
    ST_ADZ_MIN=0x0141, ST_ADZ_MAX=0x0142,
    ST_CURVE=0x0144, RS_OFFSET=0x20,
    REMAP_SLOTS=_g7.REMAP_SLOTS,
    REMAP_TARGETS=_g7.GAMEPAD_TARGETS,
    extras={
        'VIB_TRIG_L': 0x0022, 'VIB_TRIG_R': 0x0023,   # trigger-motor strength
        'VIB_MODE_L': 0x0024, 'VIB_MODE_R': 0x0025,   # bit0 force / bit1 sync
        'DPAD_SWAP': 0x002b, 'DPAD_LOCK': 0x002d,
        'ST_RESOLUTION': 0x0032, 'RS_RESOLUTION': 0x0052,
        'ST_INVERT_X': 0x0151, 'ST_INVERT_Y': 0x0152, 'ST_SENS': 0x0153,
        'RS_INVERT_X': 0x0171, 'RS_INVERT_Y': 0x0172, 'RS_SENS': 0x0173,
        'DOCK_AUTO': 0x01f6, 'DOCK_BRIGHT': 0x01f9,    # bank 0x20
        # minutes idle before the pad switches itself off; same block order as
        # the 8K's (auto, sleep, dock mode, brightness). Confirmed on a Zenless
        # Zone Zero pad (#56: 5 and 25 both took effect) and read as 10 on an
        # Amazon edition. What 0 does here is untested, so it isn't offered.
        'DOCK_SLEEP': 0x01f7,
    },
)

# Wrong-mode identity: detection/help only, deliberately no writable fields.
G7_NATIVE = ControllerProfile(
    name='GameSir G7 Pro',
    short='G7 Pro',
    usb_products=(_g7.PID_NATIVE,),
    write_style='none',
    input_style='evdev',
    profile_banks=(),
)

# Editions we can name but have never driven. Detection only -- no write style,
# no banks -- so the app can say "this is a G7 Pro, just not one I can configure
# yet" instead of leaving the device unrecognised or printing a bare hex id.
# Deliberately NOT given the Shadow Ember register map: the map looks universal
# (see the note above), but "looks universal" and "confirmed on that hardware"
# are different things, and only the second one earns a write path.
G7_PRO_OTHER = ControllerProfile(
    name='GameSir G7 Pro',
    short='G7 Pro',
    usb_products=_g7.UNCONFIRMED_PIDS,
    write_style='none',
    input_style='evdev',
    profile_banks=(),
)

# A configurable edition in a mode that answers no configuration request
# (protocol.LOCKED_MODES). Detection only, so the app can say how to get back.
G7_PRO_LOCKED = ControllerProfile(
    name='GameSir G7 Pro',
    short='G7 Pro',
    usb_products=_g7.LOCKED_PIDS,
    write_style='none',
    input_style='evdev',
    profile_banks=(),
)

# G7 SE: verified rear-button records and controller-wide report rate.
# Configuration is gated by the tested firmware descriptor.
G7_SE = ControllerProfile(
    name='GameSir G7 SE', short='G7 SE', usb_products=_se.CONFIG_PIDS,
    wired_products=_se.CONFIG_PIDS, write_style='g7se', input_style='evdev', transport='usb_vendor',
    software_profile_switch=False,
    POLL_RATE=_se.POLL_RATE, POLL_RATES=_se.POLL_RATES,
    profile_banks=_se.PROFILE_BANKS, REMAP_TARGETS=_se.GAMEPAD_TARGETS,
    REMAP_SLOTS=_se.REMAP_SLOTS, supports_hair_thresholds=False,
)



# 6.64 stores these at the G7 Pro's addresses (see protocol.SETTINGS_664).
_G7SE_664_FIELDS = dict(
    VIB_L=0x0020, VIB_R=0x0021,
    LT_DZ_MIN=0x00cf, LT_DZ_MAX=0x00d0, LT_ADZ_MIN=0x00d1, LT_ADZ_MAX=0x00d2,
    LT_CURVE=0x00dc, LT_HAIR=0x00d8, RT_OFFSET=0x1c,
    ST_TRAJ=0x013d, ST_DZ_MIN=0x013f, ST_DZ_MAX=0x0140, ST_ADZ_MIN=0x0141, ST_ADZ_MAX=0x0142,
    ST_CURVE=0x0144, RS_OFFSET=0x20,
)
_G7SE_664_EXTRAS = {
    'VIB_TRIG_L': 0x0022, 'VIB_TRIG_R': 0x0023,
    'ST_INVERT_X': 0x0151, 'ST_INVERT_Y': 0x0152, 'ST_SENS': 0x0153,
    'RS_INVERT_X': 0x0171, 'RS_INVERT_Y': 0x0172, 'RS_SENS': 0x0173,
}


def _apply_se_family_layout(prof):
    """Refresh one SE-family profile's register fields after protocol.select()/
    select_he() switched firmware. The 6.64 field addresses are shared by both
    members (verified byte-for-byte on the G7 HE), so `editable` -- and with it
    every non-offset address -- follows the selected layout's SETTINGS map."""
    prof.POLL_RATE = _se.POLL_RATE
    prof.POLL_RATES = _se.POLL_RATES
    prof.profile_banks = _se.PROFILE_BANKS
    prof.REMAP_TARGETS = _se.GAMEPAD_TARGETS
    prof.REMAP_SLOTS = _se.REMAP_SLOTS
    editable = bool(_se.SETTINGS)
    for name, addr in _G7SE_664_FIELDS.items():
        if name.endswith('_OFFSET'):
            setattr(prof, name, addr)
        else:
            setattr(prof, name, addr if editable else None)
    prof.extras = dict(_G7SE_664_EXTRAS) if editable else {}
    prof.__post_init__()                    # re-derive the RT_*/RS_* mirrors


def apply_g7se_layout():
    """Refresh G7_SE's register fields after protocol.select() switched firmware."""
    _apply_se_family_layout(G7_SE)


def apply_g7he_layout():
    """Same, for the G7 HE after protocol.select_he() loaded its own layout."""
    _apply_se_family_layout(G7_HE)


# G7 SE firmware 6.64 fallback identities (XInput 10a0, and the DirectInput
# 1082 it shares with the Kaleid). Detection only: input over evdev, no writes.
G7_SE_OTHER = ControllerProfile(
    name='GameSir G7 SE', short='G7 SE', usb_products=(_se.PID_XINPUT_664,),
    wired_products=(_se.PID_XINPUT_664, _se.PID_HID_664),
    write_style='none', input_style='evdev', profile_banks=(),
)

# Compatibility name for code/tests that referred to the old misidentified G7.
G7 = G7_PRO


# --- G7 Pro 8K : GameSir G7 Pro 8K (3537:10c7 wired / 3537:10c8 wireless) ----
# Reverse-engineered 2026-07-07 from live vendor-channel probing + 11 USBPcap
# captures of the official app (see the `g7-pro-8k` memory + "Controller Testing/
# G7 Pro 8k/"). Despite a different board it speaks the CYCLONE register protocol
# (bare 0f03 writes, live 0x12 input, 4 profile banks) and its ANALOG config block
# is byte-for-byte the Cyclone's (33/33 register reads matched), so those fields
# reuse `_cy.*` for a single source of truth.
#
# It diverges from the Cyclone in two measured ways:
#   * REMAPS: the standard 12 buttons + L4 sit at the Cyclone addresses, but the
#     extra-paddle blocks are re-spaced (stride 0xa9): L4=0xb2, R4=0x15b (NOT the
#     Cyclone's 0x151), L5=0x204, R5=0x2ad. LT/RT-as-remap-source were not captured
#     and are deliberately omitted until confirmed. Remap record = 7B
#     [type, code, 0,0,0,0,0]: type 0x01=gamepad button (codes = REMAP_TARGETS),
#     0x00=keyboard key; 00 00 = unmapped.
#   * LIGHTING is a single power/home RGB indicator (a 4-quadrant ring) + global
#     device settings, NOT the Cyclone's per-key keyframe RGB. All of it lives in
#     bank 0x20 (see extras) and is GLOBAL, not per-profile.
G7_8K = ControllerProfile(
    # Officially "G7 Pro 8K PC" — the PC (non-Xbox-licensed) line; reviewers and
    # GameSir's own shorthand often drop the "PC", and there is no Xbox 8K.
    name='GameSir G7 Pro 8K PC',
    short='G7 Pro 8K PC',
    # EDITIONS get their own (wired, dongle) PID pair but are the same controller,
    # same register map — add new pairs here as they turn up. The pair is USUALLY
    # consecutive but not always (Championship: 10b7/10b9), so confirm the wired id
    # with an owner rather than guessing it.
    usb_products=(0x10c7, 0x10c8,           # Nioh edition:    10c7 wired / 10c8 dongle
                  0x10c5, 0x10c6,           # Aimlabs edition: 10c5 wired / 10c6 dongle
                                            #   (reported in issue #5; the wired/dongle
                                            #   split follows the pair convention, not
                                            #   verified here — we own the Nioh edition)
                  0x1032, 0x1033,           # Royal2 edition:  1032 wired / 1033 dongle
                  0x10b7, 0x10b9,           # Championship edition: 10b7 wired / 10b9
                                            #   dongle, both owner-verified (issue #23).
                                            #   NOT a consecutive pair: 10b8 was the
                                            #   guess, and it was wrong
                  0x1034, 0x1035,           # newer plain black units: 1034 wired / 1035
                                            #   receiver (Windows hardware IDs, #29;
                                            #   probed on Linux, #44). 10b8 is its plain-
                                            #   HID fallback -> G7_8K_HID below
                  0x0913, 0x0914),          # plain white units: 0913 wired / 0914 dongle,
                                            #   reads and writes owner-tested (#57)
    wired_products=(0x10c7, 0x10c5, 0x1032, 0x10b7, 0x1034, 0x0913),
    write_style='cyclone',                  # bare 0f03 writes (NOT the g7 envelope)
    input_style='cyclone_0x12',             # live 0x12 on the vendor hidraw
    profile_banks=(1, 2, 3, 4),             # 4 profiles, confirmed via the app
    factory_reset=False,
    lighting_style='simple_8k',             # mode/brightness/home-ring/dock (bank 0x20);
                                            # NOT the Cyclone keyframe model
    has_motion=True,                        # Aim/Tilt gyro block (bank 0x01)
    has_macros=True,                        # per-paddle macros
    macro_max=31,                           # the block's last byte (+0xa8) is a setting
                                            # (0x0a on every paddle), not step 32 (#51)

    # Vibration + poll ARE shared with the Cyclone (verified live). But the
    # stick/trigger ANALOG SHAPING is NOT — the 8K's high-rate engine reads it
    # from its OWN block at 0x0357-0x03c4 in a 16-bit (percent×10) format, and the
    # Cyclone's 0x01fe/0x022e are a dead zero region on the 8K (the "33/33 match"
    # was READS of default values, not proof the engine uses them). Decoded from
    # captures 34-49 (2026-07-09). So: dz_wide + 8K addresses + 5-point stick curve.
    VIB_L=_cy.VIB_L, VIB_R=_cy.VIB_R,
    POLL_RATE=_cy.POLL_RATE,                # same reg (0x002e) as the Cyclone, but
    SHARED_STICK_RESOLUTION=0x0030,         # Royal2 Connect capture: either stick writes 12 - bits
    POLL_RATES=('250 Hz', '500 Hz', '1000 Hz',   # the 8K exposes a much taller
                '2000 Hz', '4000 Hz', '8000 Hz'),  # ladder: codes 0..5 (live cap 17)
    dz_wide=True, stick_curve_npts=5,       # 16-bit ×10 deadzones; 5-point stick curves
    LT_DZ_MIN=0x0357, LT_DZ_MAX=0x0359,
    LT_ADZ_MIN=0x035b, LT_ADZ_MAX=0x035d,
    LT_HAIR=0x0364, LT_CURVE=0x0368, RT_OFFSET=0x20,  # hair mode @0x0364 (off/adaptive/
                                                      # fixed, same codes+block as Cyclone,
                                                      # cap 50); trigger curve = 3-point
    ST_TRAJ=0x0395, ST_DZ_MIN=0x0397, ST_DZ_MAX=0x0399,
    ST_ADZ_MIN=0x039b, ST_ADZ_MAX=0x039d,
    ST_CURVE=0x03a0, RS_OFFSET=0x24,        # LS→RS stride 0x24 (Cyclone is 0x20)

    # remaps: Cyclone's standard-12 + L4 unchanged, then 8K-specific paddles
    REMAP_SLOTS=tuple(_cy.REMAP_SLOTS[:13]) + (
        ('R4', 0x015b),
        ('L5', 0x0204),
        ('R5', 0x02ad),
        ('Share', 0x00ab),                  # the Cyclone's Capture slot (#50)
    ),
    # Paddles store [0x01, self_code] when unmapped at factory defaults (#57).
    REMAP_DEFAULTS={0x00b2: 0x11, 0x015b: 0x12, 0x0204: 0x1f, 0x02ad: 0x20},
    MACRO_SLOTS=(('L4', 0x00b2), ('R4', 0x015b),   # 8K has 4 back paddles
                 ('L5', 0x0204), ('R5', 0x02ad)),
    # 8K motion block (caps 14/15/27) — full feature set: 5-point curve, 16-bit
    # deadzone max (/1000), 3-button activation combo, Roll/Y/Yaw inverts, sens.
    motion={
        'act_method': 0x03dc, 'act_buttons': (0x03dd, 0x03de, 0x03df), 'xaxis': 0x03e0,
        'dz_min': 0x03e3, 'dz_max': 0x03e4, 'dz_wide': True,
        'adz_min': 0x03e7, 'adz_max': 0x03e8, 'adz_wide': True,
        'curve': 0x03eb, 'curve_npts': 5,
        'inverts': (('Invert Roll', 0x03f8), ('Invert Y', 0x03f9), ('Invert Yaw', 0x03fa)),
        'xaxis_gates_inverts': True,
        'xy_scale': 0x03fb, 'output': 0x03fd, 'sens': 0x0404, 'tilt_offset': 0x29,
        # Directional-Macros output: 4 target-code slots (top/bottom/left/right),
        # each a gamepad/keyboard/mouse code (cap 14c: 09/4e/84/c8). Single byte.
        'dir_macros': (0x03ff, 0x0400, 0x0401, 0x0402),
    },

    # Extra registers documented from USBPcap RE, kept here until the editor
    # grows UI for them; read_fields() (the per-profile editor plan) does NOT
    # touch these. NOTE the two address spaces:
    #   LIGHT_*/HOME_*/AUTO_/SLEEP_/DOCK_*  live in BANK 0x20 (global, not per-profile)
    #   MOTION_*                            live in BANK 0x01 (per-profile)
    extras={
        # --- bank 0x20: lighting + global device settings ---
        'LIGHT_MODE':     0x0000,   # rainbow=00 off=01 colorful=03 static=04
        'LIGHT_BRIGHT':   0x0001,   # 0..100 (levels 0-4 x25)
        # 4-quadrant home ring, 4B each: [hue_hi, hue_lo, sat, bright]. Hue is
        # 16-bit BE and holds the angle in DEGREES (0..359) — linear, no correction.
        'HOME_Q1':        0x000c,
        'HOME_Q2':        0x0010,
        'HOME_Q3':        0x0014,
        'HOME_Q4':        0x0018,
        'AUTO_ONOFF':     0x00a0,   # 0/1
        'SLEEP_TIMER':    0x00a1,   # minutes (0=off)
        'DOCK_LED_MODE':  0x00a2,   # 0=follow battery, 1=follow animation
        'DOCK_LED_BRIGHT':0x00a3,   # 0..100

        # --- bank 0x01: MOTION "Aim" block 0x03dc..0x0404 (addresses confirmed by
        # the clean 15a/15b captures; NOTE Activate-Method and Output were swapped
        # in the earlier 14a guess). "Tilt" is a consecutive ~0x29-byte block
        # starting 0x0405; its fields mirror these at the same intra-block offsets.
        # LT/RT motion tabs still TBD.
        'MOTION_ACT_METHOD':  0x03dc,  # off/hold/press-to-switch/always-on (codes 00-03)
        'MOTION_ACT_BUTTON':  0x03dd,  # reuses remap target codes (none/disabled=0xff)
        'MOTION_XAXIS_MODE':  0x03e0,  # yaw / roll / both (3 options; couples the inverts)
        'MOTION_DZ':          0x03e3,  # deadzone (shaping sub-block 0x03e3..0x03f6)
        'MOTION_ADZ':         0x03e7,  # anti-deadzone
        'MOTION_CURVE_TYPE':  0x03eb,  # 00 linear/01 curve/02 s-curve/03 custom, then points
        'MOTION_INVERT_A':    0x03f8,  # 3 invert bools (Roll/Yaw/Y); editable only for the
        'MOTION_INVERT_B':    0x03f9,  #   axis the X-Axis mode currently exposes
        'MOTION_INVERT_C':    0x03fa,
        'MOTION_XY_SCALE':    0x03fb,  # 0..100 (0=horiz max, 100=vert max, 50=center)
        'MOTION_OUTPUT':      0x03fd,  # LS/RS/Directional/Mouse (codes ~01-04)
        'MOTION_SENS':        0x0404,  # stick sensitivity 0..100 (shared across LS/RS)
        'MOTION_TILT_BASE':   0x0405,  # Tilt block base (Aim+0x29), same field layout
    },
    # MACRO (per-paddle, inside the 0xa9 paddle block; L5 example @0x204):
    #   +0x05 = macro enable(01), +0x08 = event COUNT, +0x09.. = events.
    #   event = 5 bytes: [target_code, hold_ms(BE16), delay_ms(BE16)]; default 100/100.
    #   target_code reuses REMAP_TARGETS (A=09..RT=14) + keyboard codes (0x28+).
)


# --- registry + detection ----------------------------------------------------
# --- Tarantula Pro 8K : GameSir Tarantula Pro 8K (3537:103d, 10ff) -----------
# Wired-only PC pad. Decoded from Windows captures of GameSir Connect v1.16.7 and
# a read-only dump of the project's own pad on Linux (2026-10-02); details in
# Controller Testing/Tarantula Pro 8k/FINDINGS.md.
#
# IDENTITY: it auto-detects its host. In PC/XBOX mode it is 3537:103d (XInput on
# iface 0 + the family channel on iface 1) -- the mode this profile drives. On
# Linux it can come up as 3537:103c instead (plain HID; the family channel is
# declared there but never answers), so 103c is deliberately NOT listed.
#
# MAP: the 8K's, plus five more 0xa9-byte button blocks. The 8K has 4 extra-button
# blocks (L4 R4 L5 R5); the Tarantula has 9 (L4 R4 C1 C2 C3 C4 T1 T2 T3), so every
# register AFTER the blocks sits 5 x 0xa9 = 0x34d higher than on the 8K. Proven by
# T4 (stick deadzone write at 0x06e5 = 8K 0x0397 + 0x34d) and T9 (motion
# activation at 0x0729 = 8K 0x03dc + 0x34d), and by a full Linux dump that decodes
# with the shifted map into textbook defaults (sticks 5-100%, linear 5-point
# curves; triggers 5-95% with the family's default 3-point curve; motion off,
# xy 50, sens 50). Everything BEFORE the blocks matches the 8K/Cyclone: poll rate
# 0x002e (same 0..5 ladder), standard remap slots (A @0x007a seen in T3).
_TAR_SHIFT = 5 * 0xa9


def _tar(addr):
    return addr + _TAR_SHIFT


def _tar_motion(m):
    out = {}
    for k, v in m.items():
        if k == 'inverts':
            out[k] = tuple((n, _tar(a)) for n, a in v)
        elif k in ('act_buttons', 'dir_macros'):
            out[k] = tuple(_tar(a) for a in v)
        elif isinstance(v, bool) or k in ('curve_npts', 'tilt_offset'):
            out[k] = v
        elif isinstance(v, int):
            out[k] = _tar(v)
        else:
            out[k] = v
    return out


TARANTULA_PRO_8K = ControllerProfile(
    name='GameSir Tarantula 8K',
    short='Tarantula 8K',
    # 10ff: newer units, the green MenaRD edition among them (#73). Same
    # firmware family (0242 on one, 0249 on another), same answers to the
    # family questions, and the same registers read back (0x20/0x21 = 75/75,
    # poll rate 0x002e with the same codes; reported by jyehughes on #21).
    usb_products=(0x103d, 0x10ff),
    wired_products=(0x103d, 0x10ff),        # wired-only controller
    write_style='cyclone',                  # bare 0f03 writes (captures T3/T4/T7/T10)
    input_style='cyclone_0x12',             # live 0x12 on the vendor hidraw
    profile_banks=(1, 2, 3, 4),             # the manual's four configurations; the
                                            # pad also has a bank 5 (role unknown --
                                            # possibly the Shift layer), left alone
    factory_reset=False,
    diagram='tarantula',                    # its own drawing, traced from GameSir's render
    lighting_style='none',                  # top-button + logo lighting only partly
                                            # mapped (bank 0x20); no Lights tab yet
    has_motion=True,                        # Aim/Tilt gyro, the 8K's block shifted
    has_macros=True,                        # 9 programmable buttons, 32 steps each
    has_battery=False,                      # wired-only esports pad; no battery
    macro_max=32,                           # 9-byte header + 32 x 5 = 0xa9 exactly
    POLL_RATE=_cy.POLL_RATE,                # 0x002e; codes 0..5 (T7: 0=250 2=1000
    POLL_RATES=('250 Hz', '500 Hz', '1000 Hz',   # 4=4000 5=8000 observed; 1/3 by the
                '2000 Hz', '4000 Hz', '8000 Hz'),  # doubling ladder, as on the 8K).
                                            # NB the pad RE-ENUMERATES on change.
    dz_wide=True, stick_curve_npts=5,       # the 8K's 16-bit x10 analog engine
    LT_DZ_MIN=_tar(0x0357), LT_DZ_MAX=_tar(0x0359),
    LT_ADZ_MIN=_tar(0x035b), LT_ADZ_MAX=_tar(0x035d),
    LT_HAIR=_tar(0x0364), LT_CURVE=_tar(0x0368), RT_OFFSET=0x20,
    ST_TRAJ=_tar(0x0395), ST_DZ_MIN=_tar(0x0397), ST_DZ_MAX=_tar(0x0399),
    ST_ADZ_MIN=_tar(0x039b), ST_ADZ_MAX=_tar(0x039d),
    ST_CURVE=_tar(0x03a0), RS_OFFSET=0x24,
    # standard 12 + L4 as the Cyclone/8K, then the other 8 programmable buttons
    # (block addresses mapped by capture R1, one button at a time), plus triggers
    # and the top-row View/Menu/Share slots.
    REMAP_SLOTS=tuple(_cy.REMAP_SLOTS[:13]) + (
        ('R4', 0x015b),
        ('C1', 0x0204), ('C2', 0x02ad), ('C3', 0x0356), ('C4', 0x03ff),
        ('T1', 0x04a8), ('T2', 0x0551), ('T3', 0x05fa),
        ('LT', _tar(0x035f)), ('RT', _tar(0x037f)),
        ('View', 0x009d), ('Menu', 0x00a4), ('Share', 0x00ab),
    ),
    # Programmable button blocks store [0x01, self_code] when unmapped at factory
    # defaults (L4/R4=11/12, C1-C4=1f-22, T1-T3=23-25).
    REMAP_DEFAULTS={
        0x00b2: 0x11, 0x015b: 0x12,
        0x0204: 0x1f, 0x02ad: 0x20, 0x0356: 0x21, 0x03ff: 0x22,
        0x04a8: 0x23, 0x0551: 0x24, 0x05fa: 0x25,
    },
    # LT/RT records match the Cyclone's ([type, key x3, flag, setting, 0a]); a
    # Ctrl+Shift+F12 combo on LT played and restored cleanly (2026-11-21), so they
    # take full records like every other button.
    MACRO_SLOTS=(('L4', 0x00b2), ('R4', 0x015b),
                 ('C1', 0x0204), ('C2', 0x02ad), ('C3', 0x0356), ('C4', 0x03ff),
                 ('T1', 0x04a8), ('T2', 0x0551), ('T3', 0x05fa)),
    # the family's gamepad targets (identical codes, capture R2) plus three the
    # Cyclone list lacks. Shift layer (0xe7) is left out until the Shift layer
    # itself can be edited.
    REMAP_TARGETS=tuple((n, c) for n, c in REMAP_TARGETS if c != 0xff) + (
        ('View', 0x0e), ('Menu', 0x0f), ('Screenshot', 0x10),
    ) + tuple((n, c) for n, c in REMAP_TARGETS if c == 0xff),
    motion={
        **_tar_motion(G7_8K.motion),
        'buttons': tuple((n, c) for n, c in REMAP_TARGETS if c != 0xff) + (
            ('View', 0x0e), ('Menu', 0x0f), ('Share', 0x10),
            ('L4', 0x11), ('R4', 0x12),
            ('C1', 0x1f), ('C2', 0x20), ('C3', 0x21), ('C4', 0x22),
            ('T1', 0x23), ('T2', 0x24), ('T3', 0x25),
        ),
    },
)


# --- GameSir G7 HE : 3537:1065, SE-family configuration on fw 6.64 -----------
# Wired only (no dongle, no battery). Hardware-verified on fw 0x0664:
# authenticated reads across all 480-byte banks (two passes, byte-identical)
# and a snapshot-checked single-byte write + restore on bank 4 offset 0x00b3.
# Bank 5 stays probe-only (nexus_request/match_read allow banks 1..4 only).
# software_profile_switch=False matches G7 SE: _apply_transactional writes
# straight into the edited bank without sending 0x07.
G7_HE = ControllerProfile(
    name='GameSir G7 HE', short='G7 HE', usb_products=(0x1065,),
    wired_products=(0x1065,),             # wired only; there is no dongle
    write_style='g7se',                   # same SE-family framing as the G7 SE
    input_style='evdev',                 # standard gamepad over xpad/evdev
    transport='usb_vendor',              # bridge.hasConfigSession requires it
    profile_banks=(1, 2, 3, 4),          # 480-byte banks; bank 5 probe-only
    software_profile_switch=False,       # edits go straight into the selected bank
    has_battery=False,                   # wired-only pad
    supports_hair_thresholds=False,      # matches G7 SE
)


# --- GameSir Kaleid : Xbox-licensed pad, configured over GIP ------------------
# NOT the "T4 Kaleid" (3537:1004) that mainline xpad names and the G7 Pro White
# Trimode's dock collides with -- a different, older product. This is the Xbox
# Kaleid, which calls itself "GameSir-K1 Controller for Xbox".
#
# Reverse-engineered 2026-10-08 on a firmware-1.65 unit; see
# models/kaleid/protocol.py for the identities, the wire format and the one
# command that must never be sent to it.
#
# WHY THIS PROFILE IS LIGHTING-ONLY. Two things are separately true:
#   * LIGHTING is fully confirmed. Bank 0x20 is the Cyclone 2's lighting layout
#     byte for byte -- selector at 0x0000, five 124-byte records at 0x0001 +
#     n*0x7c, header [count, 0x05, speed, brightness] then 8 frames x 5 triplets.
#     Proven past argument by the pad's own contents: all four of its populated
#     records have palettes IDENTICAL to this project's captured Cyclone presets,
#     matching on count and speed too (Flow 5/3, Rainbow 8/10, Pulse 2/15,
#     Standoff 1/10). Writes were verified by a blink test plus a full-bank diff
#     that came back at zero bytes changed. So lighting_style is the Cyclone's,
#     and models/cyclone2/led.py drives it unchanged.
#   * The PROFILE BANKS are read-confirmed only. They decode cleanly against the
#     G7 Pro's map (four vibration strengths at the family default of 75, the
#     stride-7 remap table from 0x42), but nothing there has been written on real
#     hardware, so no banks and no analog/remap/vibration addresses are declared.
#     Resembling a mapped device is not evidence about this one; enabling any of
#     it means a read/write round-trip, the bar every other model here cleared.
#
# Lighting lives in bank 0x20, which is global rather than per-profile, so
# lighting is fully editable with profile_banks empty.
KALEID = ControllerProfile(
    name='GameSir Kaleid',
    short='Kaleid',
    usb_products=_kal.CONFIG_PIDS,          # derived, never hand-listed
    wired_products=_kal.CONFIG_PIDS,        # wired-only pad
    write_style='gip',                      # register commands inside GIP messages
    input_style='gip_usb',
    transport='usb_vendor',
    profile_banks=(),                       # read-confirmed only; see above
    factory_reset=False,                    # no captured Kaleid factory image, and
                                            # the Cyclone's bytes are another unit's
    lighting_style='cyclone_keyframe',       # the Cyclone's records, over GIP
    read_chunk=_kal.READ_CHUNK,             # 55: GIP body, not the Cyclone's 56
    # Two visible lights, not four: each zone floods an ENTIRE side at 90-100%
    # with only a faint positional bias, so left = frame positions 0 and 2,
    # right = 1 and 4, and position 3 drives nothing at all (the Cyclone's hole
    # is at 2). Measured one zone at a time with the pad released; see §7i.
    lighting_lights=(('Left', (0, 128, 255), (0, 2)),
                     ('Right', (0, 128, 255), (1, 4))),
    software_profile_switch=False,          # ⚠ 0x07 corrupts this pad
    lighting_slot_select=False,             # 0x0000 is a read-back here: writing it
                                            # does not switch record (verified). The
                                            # owner picks one with M + Y/B/A/X.
    lighting_power=False,                   # the Cyclone's audio/wake/sleep block
                                            # reads all zeros; presence unknown
    lighting_playback=False,                # command 0x0d untried on this pad
)

# The two non-GIP modes. Detection only, so the app can name the pad and say
# which chord reaches a configurable mode instead of mistaking it for a Cyclone
# and reporting a protocol error (which is exactly what it used to do: 0x1082
# matched nothing, detect() returned None, and the Cyclone fallback then found no
# 0x12 report and blamed the controller's mode).
KALEID_OTHER = ControllerProfile(
    name='GameSir Kaleid',
    short='Kaleid',
    usb_products=_kal.OTHER_MODE_PIDS,
    wired_products=_kal.OTHER_MODE_PIDS,
    write_style='none',
    input_style='evdev',
    profile_banks=(),
)


# The 1034/1035 8K's plain-HID mode (3537:10b8, wired and receiver alike).
# Linux's first setup request makes its XInput identity (1034) fail with -71 and
# fall back here -- the same as the G7 SE's 10a0 (#41), and the same cure: the
# usbcore quirk `r` keeps it on 1034 (#44). Input only; no config channel.
G7_8K_HID = ControllerProfile(
    name='GameSir G7 Pro 8K PC', short='G7 Pro 8K PC', usb_products=(0x10b8,),
    wired_products=(), write_style='none', input_style='evdev', profile_banks=(),
)


# --- GameSir Nova 2 Lite (T4N2) : 0xFF7A vendor HID protocol -----------------
# Wired (3537:100f) and 2.4 GHz wireless dongle (3537:1098). Speaks the T4N2
# opcode-based HID protocol on the 0xFF7A vendor interface (see
# models/nova2lite/protocol.py). Exposes one active profile bank so the full
# Sticks / Triggers / Rebinds / Vibration / Backup editor works seamlessly.
NOVA_2_LITE = ControllerProfile(
    name='GameSir Nova 2 Lite',
    short='Nova 2 Lite',
    usb_products=_n2l.CONFIG_PIDS,
    wired_products=_n2l.WIRED_PIDS,
    write_style='t4n2',
    input_style='t4n2_0xf4',
    profile_banks=(1,),
    factory_reset=False,
    lighting_style='none',
    has_motion=False,
    has_macros=False,
    supports_hair_thresholds=False,
    vibration_step=_n2l.VIBRATION_STEP,
    software_profile_switch=False,
    VIB_L=_n2l.VIB_L, VIB_R=_n2l.VIB_R,
    LT_DZ_MIN=_n2l.LT_DZ_MIN, LT_DZ_MAX=_n2l.LT_DZ_MAX,
    LT_HAIR=_n2l.LT_HAIR, RT_OFFSET=_n2l.RT_OFFSET,
    ST_TRAJ=_n2l.ST_TRAJ, ST_DZ_MIN=_n2l.ST_DZ_MIN, ST_DZ_MAX=_n2l.ST_DZ_MAX,
    ST_ADZ_MIN=_n2l.ST_ADZ_MIN, ST_ADZ_MAX=_n2l.ST_ADZ_MAX,
    ST_CURVE=_n2l.ST_CURVE, RS_OFFSET=_n2l.RS_OFFSET,
    REMAP_SLOTS=_n2l.REMAP_SLOTS,
    REMAP_TARGETS=_n2l.GAMEPAD_TARGETS,
    extras={
        'DPAD_SWAP': _n2l.DPAD_SWAP,
        'DPAD_LOCK': _n2l.DPAD_LOCK,
    },
)



# --- GameSir Super Nova : the 2.4 GHz dongle, four verified features ----------
# A different protocol family from every model above: request/reply commands
# over the hidraw node of HID interface 1 (models/supernova/), whole blocks per
# setting, no register map. The fields below are therefore VIRTUAL addresses
# (protocol.VADDR_*) that only models/supernova/editor.py decodes; bridge.py
# stages edits under them and hands them to the editor on Apply.
#
# Exactly the four features whose writes round-tripped on a real pad from Linux
# (see CHANGELOG.md): remaps, vibration, stick and trigger begin
# deadzones. Everything else stays None and its UI hidden. Configuring does not
# take the pad from games: hidraw on interface 1 leaves xpad on interface 0 bound.
#
# 3537:103e is shared with the T3 Pro's dongle; the reader session confirms
# device type 3 before publishing the link, else falls back to input-only.
SUPER_NOVA = ControllerProfile(
    name='GameSir Super Nova',
    short='Super Nova',
    usb_products=_sn.CONFIG_PIDS,           # derived, never hand-listed
    wired_products=(),                      # the dongle only
    write_style='supernova',
    input_style='evdev',                    # xpad on interface 0
    transport='hidraw_cmd',
    profile_banks=(1,),                     # one configuration page
    software_profile_switch=False,          # no 0x07 profile command on this pad
    diagram='cyclone',                      # standard layout; L4/R4 = its back buttons
    lighting_style='none',
    POLL_RATES=(),
    VIB_L=_sn.VADDR_VIB + _sn.VIB_LEFT, VIB_R=_sn.VADDR_VIB + _sn.VIB_RIGHT,
    LT_DZ_MIN=_sn.VADDR_TRIG_DZ, RT_OFFSET=1,
    ST_DZ_MIN=_sn.VADDR_STICK_DZ, RS_OFFSET=1,
    REMAP_SLOTS=tuple((n, _sn.VADDR_KEY | c) for n, c in _sn.REMAP_SOURCES),
    REMAP_TARGETS=_sn.REMAP_TARGETS,
)


# --- GameSir Super Nova, wired : recognised, input-only ----------------------
# Detection only, like G7_PRO_OTHER: input works through the kernel's driver and
# the app names the pad, but there is no write style, no banks and no addresses.
# The wired identity (100e) has no config channel on a real pad, so it gets no
# write path until one is verified like the dongle's was.
SUPER_NOVA_OTHER = ControllerProfile(
    name='GameSir Super Nova',
    short='Super Nova',
    usb_products=_sn.INPUT_ONLY_PIDS,
    write_style='none',
    input_style='evdev',
    profile_banks=(),
)


ALL = (CYCLONE, G7_PRO, G7_NATIVE, G7_PRO_OTHER, G7_PRO_LOCKED, G7_SE, G7_SE_OTHER, G7_8K,
       G7_8K_HID, TARANTULA_PRO_8K, G7_HE, KALEID, KALEID_OTHER, NOVA_2_LITE,
       SUPER_NOVA, SUPER_NOVA_OTHER)
DEFAULT = CYCLONE


from vendors.gamesir import known_ids as _known_ids   # noqa: E402


def by_product_id(pid):
    """ControllerProfile for a USB product id, or None if unrecognised."""
    for prof in ALL:
        if pid in prof.usb_products:
            return prof
    return None


def detect(product_ids):
    """Pick a profile from an iterable of connected GameSir product ids.
    Returns the first recognised profile, else None."""
    for pid in product_ids or ():
        prof = by_product_id(pid)
        if prof is not None:
            return prof
    return None


# The ONLY USB product id the Cyclone and the 8K share: a wired Cyclone
# ("GameSir-Cyclone 2") and an IDLE 8K wireless dongle ("Gamepad") both enumerate
# as 3537:0575. Every other Cyclone id (0x100b pure-XInput, 0x1053 flashed) is
# Cyclone-EXCLUSIVE, and the 8K's active ids (0x10c7 wired, 0x10c8 dongle) are
# 8K-exclusive (as are every other edition's), so only 0x0575 ever needs the
# product-string tie-breaker.
_SHARED_PID = 0x0575


def detect_one(pid, product=None):
    """Profile for a single device. Only the shared 0x0575 id is ambiguous, so ONLY
    that id consults the product string: a real Cyclone's is "GameSir-Cyclone 2"
    (contains 'cyclone'); the idle 8K dongle's is "Gamepad". Every other id maps
    straight through by_product_id — crucially a Cyclone in pure-XInput mode
    (0x100b, product NOT containing 'cyclone') must stay a Cyclone, not be
    mis-tagged an 8K, which is the "2 Cyclones show as 2 8Ks" bug."""
    prof = by_product_id(pid)
    # A model Deadband can only name (known_ids) is never tried as anything else,
    # even if its product string sounds like a G7 Pro (the 8K editions may).
    if prof is None and pid in _known_ids.KNOWN:
        return None
    # An unreported G7 Pro edition is tried as a G7 Pro (#72; see is_candidate).
    if prof is None and _g7.is_candidate(pid, product):
        return G7_PRO
    if (prof is CYCLONE and pid == _SHARED_PID
            and product and 'cyclone' not in product.lower()):
        return G7_8K
    # 3537:1004 is shared too: the G7 Pro White Trimode's dock identity AND, in
    # mainline xpad, the T4 Kaleid. Only claim it when the device names itself a
    # G7 Pro; anything else is left alone (not recognised, never written).
    if prof is G7_PRO and not _g7.is_g7_device(pid, product):
        return None
    # 3537:1082 is the Kaleid's DirectInput mode and also where a G7 SE on
    # firmware 6.64 lands when hot-plugged; the product string tells them apart.
    if prof is KALEID_OTHER and pid == _se.PID_HID_664 and _se.is_g7se_product(product):
        return G7_SE_OTHER
    return prof


# --- active profile ----------------------------------------------------------
# The rest of the app addresses the connected controller through the ACTIVE
# profile. The reader sets it on connect (detect -> set_active); everything else
# reads it via active(). Defaults to the Cyclone so behaviour is unchanged when
# nothing is plugged in yet.
_active = DEFAULT
_recognized = False     # True only when the active profile was matched to a
                        # connected controller (not the idle/unknown fallback)


def active():
    """The profile for the currently connected controller (Cyclone default)."""
    return _active


def is_recognized():
    """True when `active()` was matched to a real connected controller. False for
    the idle default (nothing plugged in) or an unrecognised device — callers
    should NOT expose the register editor in that case, since the fallback map is
    the Cyclone's and writing it to an unknown device could corrupt it."""
    return _recognized


def set_active(prof):
    """Set the active profile. None (nothing connected, or an unrecognised
    device) falls back to the default map but marks the profile unrecognised."""
    global _active, _recognized
    _recognized = prof is not None
    _active = prof or DEFAULT


def is_se_family(prof):
    """True for the two pads sharing the G7 SE configuration channel: G7_SE and
    G7_HE. Identity, not equality -- ControllerProfile is a dataclass whose
    default __eq__ compares every field, and two different profiles must never
    compare equal."""
    return prof is G7_SE or prof is G7_HE
