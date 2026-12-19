"""
Deadband diagnostics ("doctor") — why can't the app talk to my device?
======================================================================
One shared engine behind three faces:

  * `deadband --doctor`            (terminal, for maintainers / bug reports)
  * Settings → Diagnostics window  (in-app, with a "Copy report" button)
  * the reader's access classifier (the "found but can't open" banner)

The core insight (from issue #1): sysfs ENUMERATION needs no permissions, so a
controller can look perfectly detected while every actual open() fails — and the
app used to show that as an eternal "Searching…". The doctor walks the same
ladder for every device node and says exactly which rung broke:

  stat  →  os.open(O_RDWR)  →  hidapi open_path  →  vendor stream probe

Dependency-light on purpose: stdlib + hid only, NO Qt — it must run headless
(`--doctor`) and never take down the app if something here breaks.
"""

import glob
import os
import platform
import re
import stat
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))

# vendors we care about: GameSir controllers + the Logitech mouse work
VENDOR_NAMES = {0x3537: 'GameSir', 0x046D: 'Logitech'}
# Logitech ids Deadband configures: the G502 X (wired, wireless) and its
# LIGHTSPEED receiver (vendors/logitech/hidpp.py).
LOGI_SUPPORTED = (0xC098, 0x409F, 0xC547)

# Sourced from the protocol module rather than copied, because the copy already
# drifted: the app learned to name other G7 Pro editions and this table didn't,
# so a pad on one of them was skipped entirely and never appeared in a report --
# hiding the single most likely explanation for "it's found but I see no config".
try:
    from vendors.gamesir.models.g7pro import protocol as _g7
    # Every configurable identity comes from CONFIG_PIDS, never a hand list.
    # This used to name 109b/109c literally and then add the UNCONFIRMED
    # editions, so a CONFIGURABLE edition other than Shadow Ember fell through
    # both: when 10ba was promoted it vanished from every diagnostics report,
    # device line and verdict alike, while the app itself drove it fine.
    G7_IDENTITIES = {
        pid: '%s configuration (%s)' % (
            {True: 'wired', False: 'dongle'}.get(_g7.connection_kind(pid), 'config'),
            _g7.edition_name(pid).replace(' (dongle)', ''))
        for pid in _g7.CONFIG_PIDS
    }
    G7_IDENTITIES.update({
        _g7.PID_HID: 'HID transition',
        _g7.PID_NATIVE: 'native/GIP',
    })
    G7_UNCONFIRMED = dict(_g7.UNCONFIRMED_EDITIONS)
    G7_WRITABLE = tuple(_g7.CONFIG_PIDS)
    G7_NEEDS_USB = frozenset(_g7.CONFIG_PIDS + _g7.TRANSITION_PIDS)
except Exception:                      # partial install -- report what we can
    G7_IDENTITIES = {
        0x109B: 'wired configuration', 0x109C: 'dongle configuration',
        0x10BA: 'wired configuration', 0x10BB: 'dongle configuration',
        0x100A: 'HID transition', 0x1022: 'native/GIP',
    }
    G7_UNCONFIRMED = {}
    G7_WRITABLE = (0x109B, 0x109C, 0x10BA, 0x10BB)
    G7_NEEDS_USB = frozenset((0x109B, 0x109C, 0x10BA, 0x10BB, 0x100A))
G7_IDENTITIES.update({pid: f'{name} (not configurable)'
                      for pid, name in G7_UNCONFIRMED.items()})
try:
    G7_IDENTITIES.update({pid: f'{mode} (not configurable; hold {combo} to switch back)'
                          for pid, (mode, combo) in _g7.LOCKED_MODES.items()})
except NameError:                      # partial install, no protocol module
    pass

# The Kaleid, which also configures over raw USB rather than hidraw. Its three
# identities are all worth naming in a report: a reader who sees only "3537:1082"
# has no way to know the pad has a configurable mode one chord away.
try:
    from vendors.gamesir.models.kaleid import protocol as _kal
    KALEID_IDENTITIES = {
        _kal.PID_GIP: 'Kaleid GIP configuration',
        _kal.PID_HID: 'Kaleid DirectInput mode (not configurable)',
        _kal.PID_XINPUT: 'Kaleid XInput mode (not configurable)',
    }
    KALEID_WRITABLE = tuple(_kal.CONFIG_PIDS)
except Exception:                      # partial install -- report what we can
    KALEID_IDENTITIES = {}
    KALEID_WRITABLE = ()

# GameSir models Deadband can name but not configure yet.
try:
    from vendors.gamesir import known_ids as _known
except Exception:                      # partial install -- report what we can
    class _known:
        model = describe = staticmethod(lambda pid: None)

# The Super Nova: recognised, never opened for configuration. Named so a report
# says "Super Nova dongle" rather than an unknown 3537 id.
try:
    from vendors.gamesir.models.supernova import protocol as _sn
    SUPER_NOVA_IDENTITIES = {
        pid: f'Super Nova {_sn.identity_name(pid)}'
             + (' (configurable in PC mode)' if pid in _sn.CONFIG_PIDS
                else ' (not configurable yet)')
        for pid in _sn.ALL_PIDS
    }
    _SN_WIRED_DS4 = _sn.PID_WIRED_DS4
except Exception:                      # partial install -- report what we can
    SUPER_NOVA_IDENTITIES = {}
    _SN_WIRED_DS4 = (0x054C, 0x09CC)

# Identities Deadband opens over raw USB, so a permission denial on one is a real
# fault; anything else is never opened and a denial there is the intended state.
USB_IDENTITIES = dict(G7_IDENTITIES)
USB_IDENTITIES.update(KALEID_IDENTITIES)
# G7 SE firmware 6.64 hot-plug fallbacks (input only; its configurable identity
# is 1069). The 1082 fallback shares the Kaleid's id and is relabelled per
# device from the product string.
try:
    from vendors.gamesir.models.g7se import protocol as _se
    USB_IDENTITIES.update({
        _se.PID_XINPUT_664: 'G7 SE 6.64 XInput mode (input only)',
        _se.PID_GIP_ALT_664: 'G7 SE 6.64 Xbox mode, not tested for configuration yet',
    })
except Exception:                      # partial install -- report what we can
    _se = None

# The G7 HE (3537:1065): a real product with its own identity, wired only. On
# firmware 6.64 it configures over the G7 SE family channel (HE_LAYOUT in
# vendors/gamesir/models/g7se/protocol.py), so like the SE it is opened over raw
# USB when configuring. It still stays OUT of NEEDS_USB: that set feeds the
# G7 Pro/Kaleid verdict text, while the access-status loop below learns about
# the HE from _se.HE_PIDS instead.
G7_HE_IDENTITIES = {0x1065: 'G7 HE (configurable on firmware 6.64)'}
USB_IDENTITIES.update(G7_HE_IDENTITIES)
USB_IDENTITIES.update(SUPER_NOVA_IDENTITIES)
NEEDS_USB = frozenset(G7_NEEDS_USB) | frozenset(KALEID_WRITABLE)

# A rule can legitimately live in EITHER directory: /etc is for rules an admin
# installed by hand, /usr/lib is where a package puts its own. Checking only /etc
# told every AUR user their rule was "NOT INSTALLED" and sent them off to copy a
# file they already had, out of a source tree the package manager had cleaned up
# (issue #10). Check both, and report which one answered.
UDEV_RULES = {
    'GameSir': (('/etc/udev/rules.d/70-gamesir.rules',
                 '/usr/lib/udev/rules.d/70-gamesir.rules'),
                os.path.join(HERE, '70-gamesir.rules')),
    'Logitech (G502 X)': (('/etc/udev/rules.d/70-deadband-g502x.rules',
                           '/usr/lib/udev/rules.d/70-deadband-g502x.rules'),
                          os.path.join(HERE, 'packaging', 'udev',
                                       '70-deadband-g502x.rules')),
}


def _find_rule(paths):
    """The first of `paths` that exists, or None. /etc wins so a hand-installed
    override is what gets reported when both are present."""
    for path in paths:
        if os.path.exists(path):
            return path
    return None


# --------------------------------------------------------------------- helpers
def _os_release(field='PRETTY_NAME'):
    try:
        with open('/etc/os-release') as f:
            for line in f:
                if line.startswith(field + '='):
                    return line.split('=', 1)[1].strip().strip('"')
    except OSError:
        pass
    return 'unknown'


def is_nixos():
    """NixOS needs different advice everywhere: /etc is generated (a `sudo cp`
    into /etc/udev/rules.d is wrong/ephemeral) and Python packages are immutable
    (a `pip install` fix doesn't apply). Point at the declarative config — the
    community flake wires up both."""
    return _os_release('ID').lower() == 'nixos'


# Community NixOS flake (Epaphroditus): NixOS module w/ udev wiring + a
# hidraw-backend hidapi override — the NixOS-native fix for both problem classes.
NIX_FLAKE_URL = 'https://codeberg.org/Epaphroditus/gamesir-linux-tools-nix'


def _hidapi_backend():
    """'hidraw' / 'libusb' / 'unknown' — from the path format hid.enumerate()
    returns. The pip 'hidapi' package can be built against either; the libusb
    backend CANNOT open /dev/hidraw paths, which breaks the whole app while
    enumeration (sysfs) still looks fine."""
    try:
        import hidcompat as hid
        for d in hid.enumerate():
            p = d.get('path') or b''
            if isinstance(p, bytes):
                p = p.decode(errors='replace')
            if p.startswith('/dev/hidraw'):
                return 'hidraw'
            if p:
                return f'libusb (paths like {p!r})'
        return 'unknown (no HID devices visible to hidapi)'
    except Exception as e:
        return f'unknown (hid.enumerate failed: {e})'


def _vendor_channel(hidraw_sysfs):
    """What vendor channel a HID node DECLARES, from its report descriptor in
    sysfs (no permissions needed, nothing sent to the device).

    -> 'pages 0xfff0/0xff00, report ids 0x0f 0x10 0x12', 'none declared', or
    '' if unreadable. Report ids are those declared while a vendor usage page
    (0xff00 and up) is current. This is what tells a new pad's protocol apart:
    the Cyclone family declares 0xfff0 with 0x0f/0x10/0x12, the Tarantula 8K
    0xa2/0x43 -- and it used to need a shell one-liner from the user to see."""
    try:
        with open(os.path.join(hidraw_sysfs, 'device', 'report_descriptor'), 'rb') as f:
            desc = f.read()
    except OSError:
        return ''
    pages, ids, vendor, i = [], [], False, 0
    while i < len(desc):
        b = desc[i]
        if b == 0xFE:                          # long item: skip it whole
            i += 3 + (desc[i + 1] if i + 1 < len(desc) else 0)
            continue
        size = (b & 0x03) if (b & 0x03) != 3 else 4
        val = int.from_bytes(desc[i + 1:i + 1 + size], 'little')
        if (b & 0xFC) == 0x04:                 # Usage Page (global)
            vendor = val >= 0xFF00
            if vendor and val not in pages:
                pages.append(val)
        elif (b & 0xFC) == 0x84 and vendor:    # Report ID (global)
            if val not in ids:
                ids.append(val)
        i += 1 + size
    if not pages:
        return 'none declared'
    return ('pages ' + '/'.join(f'{p:#06x}' for p in pages)
            + (', report ids ' + ' '.join(f'{r:#04x}' for r in ids) if ids else ''))


def _media_keys_dropped(desc):
    """Does this report descriptor carry the consumer range Linux can't read? A
    1-byte Usage Minimum with a 4-byte Usage Maximum puts the range on usage page
    0, so media keys never arrive (#47). The hid-bpf fixup rewrites these bytes,
    so a fixed pad no longer matches."""
    return len(desc) == 214 and desc[76:83] == bytes.fromhex('19002bffff0000')


def _g7_candidate(dev):
    """An unreported G7 Pro edition Deadband tries by name (#72)."""
    try:
        return _g7.is_candidate(dev.get('pid'), dev.get('product'))
    except NameError:                  # partial install, no protocol module
        return False


def _sysfs_nodes():
    """Every /dev/hidrawN owned by a vendor we care about, from sysfs (needs no
    permissions — the same enumeration the app's detection uses).
    -> [{node, vid, pid, product, usb_path}]"""
    out = []
    for path in sorted(glob.glob('/sys/class/hidraw/hidraw*'),
                       key=lambda p: int(os.path.basename(p)[6:])):
        try:
            with open(os.path.join(path, 'device', 'uevent')) as f:
                uevent = f.read()
        except OSError:
            continue
        vid = pid = None
        product = ''
        for line in uevent.splitlines():
            if line.startswith('HID_ID='):
                try:
                    _, v, p = line.split('=', 1)[1].split(':')
                    vid, pid = int(v, 16), int(p, 16)
                except ValueError:
                    pass
            elif line.startswith('HID_NAME='):
                product = line.split('=', 1)[1]
        if vid not in VENDOR_NAMES:
            continue
        node = '/dev/' + os.path.basename(path)
        # USB topology (port path) — helps tell two units apart
        try:
            usb = os.path.realpath(path)
            usb_path = usb.split('/usb')[1].split('/')[2] if '/usb' in usb else ''
        except Exception:
            usb_path = ''
        out.append({'node': node, 'vid': vid, 'pid': pid,
                    'product': product, 'usb_path': usb_path,
                    'vendor_channel': _vendor_channel(path) if vid == 0x3537 else ''})
    return out


def _perm_string(node):
    try:
        st = os.stat(node)
        import pwd, grp
        try:
            owner = pwd.getpwuid(st.st_uid).pw_name
        except KeyError:
            owner = str(st.st_uid)
        try:
            group = grp.getgrgid(st.st_gid).gr_name
        except KeyError:
            group = str(st.st_gid)
        return f'{stat.filemode(st.st_mode)} {owner}:{group}'
    except OSError as e:
        return f'stat failed: {e.strerror}'


def open_ladder(node):
    """The diagnostic ladder for one /dev node. Returns a dict:
       {perms, os_open: 'ok'|errno-name, hid_open: 'ok'|error, verdict}
    verdict ∈ ok | no-access | backend | busy | error"""
    r = {'perms': _perm_string(node), 'os_open': None, 'hid_open': None,
         'verdict': 'error'}
    # rung 1: plain os.open — the ground truth for filesystem/ACL access
    try:
        fd = os.open(node, os.O_RDWR)
        os.close(fd)
        r['os_open'] = 'ok'
    except OSError as e:
        import errno as E
        r['os_open'] = E.errorcode.get(e.errno, str(e.errno))
        r['verdict'] = ('no-access' if e.errno in (E.EACCES, E.EPERM)
                        else 'busy' if e.errno == E.EBUSY else 'error')
        return r
    # rung 2: hidapi open — catches a libusb-backend build that can't take
    # hidraw paths even though the node itself is openable
    try:
        import hidcompat as hid
        d = hid.device()
        d.open_path(node.encode())
        d.close()
        r['hid_open'] = 'ok'
        r['verdict'] = 'ok'
    except Exception as e:
        r['hid_open'] = str(e) or type(e).__name__
        r['verdict'] = 'backend'
    return r


def classify_open_failure(node):
    """Cheap classifier for the reader: after hidapi failed to open `node`,
    say WHY — 'no-access' (fs permission) or 'backend' (hidapi build can't
    open an openable node). Never raises.

    Without Linux's device files (macOS) there's no permission to fix: a raw
    USB path fails for want of PyUSB/libusb-package ('needs-usb-lib'), anything
    else because another app has the controller ('mac-open')."""
    if not sys.platform.startswith('linux'):
        try:
            import rawhid
            if str(node).startswith(rawhid.PREFIX) and not rawhid.available():
                return 'needs-usb-lib'
        except Exception:
            pass
        return 'mac-open'
    try:
        return open_ladder(node)['verdict']
    except Exception:
        return 'error'


# --------------------------------------------------------------------- report
PLATFORM_VENDORS = {0x057E: 'Nintendo', 0x054C: 'Sony', 0x045E: 'Microsoft'}


def _usb_links():
    """Link speed and fastest input rate of every GameSir/Logitech USB device.

    A pad's poll rate is only real if the link can carry it. At USB Full Speed
    (12 Mb/s) an interrupt endpoint is polled at most once per millisecond, so
    1000 reports/s is a hard ceiling; GameSir's "8K" pads re-enumerate as High
    Speed (480 Mb/s) with a 125 us input endpoint when set above 1000 Hz. A pad
    stuck at Full Speed while set higher produces reports faster than the host
    can collect them (issue #21) -- this line is what tells those apart.
    -> [{port, vid, pid, product, speed_mbps, in_interval_us, max_rate}]"""
    out = []
    for d in sorted(glob.glob('/sys/bus/usb/devices/*/')):
        try:
            vid = int(open(d + 'idVendor').read(), 16)
            if vid not in VENDOR_NAMES:
                continue
            pid = int(open(d + 'idProduct').read(), 16)
            speed = float(open(d + 'speed').read())
        except (OSError, ValueError):
            continue
        # Logitech makes webcams and headsets too; only its HID devices (mice,
        # receivers) belong in a controller report.
        if vid == 0x046D:
            classes = set()
            for ifc in glob.glob(d + '*:*/bInterfaceClass'):
                try:
                    classes.add(open(ifc).read().strip())
                except OSError:
                    pass
            if '03' not in classes or '0e' in classes or '01' in classes:
                continue
        try:
            product = open(d + 'product').read().strip()
        except OSError:
            product = ''
        fastest = None
        for ep in glob.glob(d + '*:*/ep_*'):
            try:
                if open(ep + '/type').read().strip() != 'Interrupt':
                    continue
                if not int(open(ep + '/bEndpointAddress').read(), 16) & 0x80:
                    continue                                  # IN endpoints only
                iv = open(ep + '/interval').read().strip()    # e.g. "125us", "1ms"
                us = float(iv[:-2]) * (1000 if iv.endswith('ms') else 1)
            except (OSError, ValueError):
                continue
            if us > 0 and (fastest is None or us < fastest):
                fastest = us
        out.append({'port': os.path.basename(d.rstrip('/')), 'vid': vid, 'pid': pid,
                    'product': product, 'speed_mbps': speed, 'in_interval_us': fastest,
                    'max_rate': round(1e6 / fastest) if fastest else None})
    return out


def _platform_mode_devices():
    """USB devices presenting as another platform's controller.

    A GameSir pad's platform-mode combo changes its USB VENDOR id, not just its
    product id -- in Switch mode it enumerates as Nintendo. Everything else here
    scans vendor 0x3537 only, so a pad that got mode-switched vanishes from the
    report entirely and the verdict blames the kernel. This finds it. Best
    effort: a failure here must never cost someone their report."""
    out = []
    try:
        for d in glob.glob('/sys/bus/usb/devices/*/'):
            try:
                vid = int(open(d + 'idVendor').read().strip(), 16)
            except (OSError, ValueError):
                continue
            if vid in PLATFORM_VENDORS:
                try:
                    pid = int(open(d + 'idProduct').read().strip(), 16)
                except (OSError, ValueError):
                    continue
                name = ''
                try:
                    name = open(d + 'product').read().strip()
                except OSError:
                    pass
                out.append({'vendor': PLATFORM_VENDORS[vid], 'vid': vid,
                            'pid': pid, 'product': name})
    except Exception:
        pass
    return out


def _interfaces(sysfs):
    """Interface class/subclass/protocol + bound driver for a USB device.

    Distinguishes a vendor CONFIG interface from an Xbox INPUT one. Both are
    vendor-class with no hidraw node, so from the device line alone they look
    identical -- which is exactly the ambiguity that makes it hard to say whether
    a new edition's identity is configurable or just XInput. `ff/5d/01` is Xbox
    360 XInput; `ff/47/d0` is Xbox GIP.

    Do NOT read "xpad-bound GIP" as "input only". The G7 Pro's verified config
    identity (10ba) has two ff/47/d0 interfaces, and its config channel IS the
    xpad-bound interface 0 -- Deadband detaches xpad to use it. An earlier
    version of this docstring said the opposite, and that reasoning briefly got
    a configurable-looking identity (1003) filed as evidence against itself."""
    out = []
    if not sysfs:
        return out
    try:
        for iface in sorted(glob.glob(os.path.join(sysfs, '*:*'))):
            def rd(name, default='?'):
                try:
                    return open(os.path.join(iface, name)).read().strip()
                except OSError:
                    return default
            link = os.path.join(iface, 'driver')
            drv = os.path.basename(os.path.realpath(link)) if os.path.islink(link) else '-'
            eps = []
            for ep in sorted(glob.glob(os.path.join(iface, 'ep_*'))):
                try:
                    addr = open(os.path.join(ep, 'bEndpointAddress')).read().strip()
                    kind = open(os.path.join(ep, 'type')).read().strip()
                    eps.append(f'0x{int(addr, 16):02x} {kind.lower()}')
                except (OSError, ValueError):
                    continue
            out.append({
                'name': os.path.basename(iface),
                'cls': rd('bInterfaceClass'), 'sub': rd('bInterfaceSubClass'),
                'proto': rd('bInterfaceProtocol'), 'driver': drv, 'eps': eps,
            })
    except Exception:
        pass
    return out


def _version():
    """App version (plus the git commit when running from a checkout). Never
    raises -- a missing version must not cost someone their whole report."""
    try:
        from version import build_id
        return build_id()
    except Exception:
        return '?'


def _rule_lines(path):
    """The rules in a udev file, one per line, ignoring comments, blank lines
    and spacing -- what udev acts on, not how the file happens to be laid out."""
    lines = []
    with open(path, encoding='utf-8', errors='replace') as f:
        for line in f:
            line = ' '.join(line.split())
            if line and not line.startswith('#') and line not in lines:
                lines.append(line)
    return lines


def _rule_label(line):
    """A short name for one rule: the USB id or product name it matches."""
    m = re.search(r'ATTRS?\{idProduct\}=="([0-9a-fA-F]{4})"', line)
    if m:
        v = re.search(r'ATTRS?\{idVendor\}=="([0-9a-fA-F]{4})"', line)
        return f'{v.group(1) if v else "?"}:{m.group(1)}'.lower()
    m = re.search(r'ATTRS?\{product\}=="([^"]*)"', line)
    if m:
        return f'"{m.group(1)}"'
    return line if len(line) <= 40 else line[:37] + '...'


def _compare_rules(installed, source):
    """Which rules the shipped copy has that the installed one lacks, and the
    reverse. A byte compare called a rule 'outdated' over a comment or a line
    ending (#74); only the rules themselves decide whether it matters."""
    try:
        have, want = _rule_lines(installed), _rule_lines(source)
    except OSError:
        return None
    return {'missing': [_rule_label(l) for l in want if l not in have],
            'extra': [_rule_label(l) for l in have if l not in want]}


def _rule_status(r):
    """The one-line udev rule status for the report."""
    if not r['installed']:
        return 'NOT INSTALLED'
    status = 'installed' + (' (packaged)' if r.get('packaged') else '')
    missing, extra = r.get('missing') or [], r.get('extra') or []
    if r.get('current') is None:
        # no source tree to compare against (an installed app): installed is
        # all we can honestly claim
        return status

    def some(labels):
        shown = ', '.join(labels[:3])
        return shown + (f', +{len(labels) - 3} more' if len(labels) > 3 else '')

    if missing:
        status += (f', missing {len(missing)} rule{"s" if len(missing) != 1 else ""} '
                   f'from this version ({some(missing)})')
    else:
        status += ', matches this version'
    if extra:
        status += (f'; has {len(extra)} rule{"s" if len(extra) != 1 else ""} this '
                   f'version doesn\'t ({some(extra)})')
    return status


# ------------------------------------------------------------ not Linux (macOS)
# Everything above reads Linux's sysfs, device files and udev rules. Elsewhere
# there are no permissions to fix, so the report is what still matters: versions,
# whether the raw-USB packages are there, and which controllers were found and
# how Deadband reaches each one.

def _os_portable():
    mac = platform.mac_ver()[0]
    return f'macOS {mac}' if mac else f'{platform.system()} {platform.release()}'


def _collect_portable():
    rep = {'portable': True, 'app': 'Deadband', 'version': _version(),
           'os': _os_portable(), 'machine': platform.machine(),
           'python': sys.version.split()[0], 'controllers': [], 'logitech': [],
           'verdict': []}
    try:
        import hidcompat as hid
        rep['hidapi'] = f'{getattr(hid, "IMPL", "hidapi")} {getattr(hid, "__version__", "?")}'
    except Exception as e:
        rep['hidapi'] = f'IMPORT FAILED ({e})'
        rep['verdict'].append('hidapi is missing: python3 -m pip install hidapi')
        return rep
    try:
        import rawhid
        rep['raw_usb'] = rawhid.available()
    except Exception:
        rep['raw_usb'] = False
    import controller_profile as profiles
    from gs_common import find_controllers
    try:
        ctrls = find_controllers()
    except Exception as e:
        ctrls = []
        rep['verdict'].append(f'Listing controllers failed: {e!r}')
    for c in ctrls:
        prof = profiles.detect_one(c['pid'], c.get('product'))
        raw = any(n.startswith('usb:') for n in c['nodes'])
        rep['controllers'].append({
            'id': c['id'], 'pid': c['pid'], 'product': c.get('product') or '',
            'model': prof.short if prof else (_known.describe(c['pid']) or 'not recognised'),
            'bcd': c.get('bcd'),
            'via': 'raw USB' if raw else 'HID', 'nodes': list(c['nodes'])})
        if raw and not rep['raw_usb']:
            rep['verdict'].append(
                f'GameSir {c["pid"]:04x} is only reachable over raw USB, and PyUSB / '
                'libusb-package aren\'t installed. Fix:\n'
                '    python3 -m pip install pyusb libusb-package')
    logi = {}
    for d in hid.enumerate():
        if d.get('vendor_id') == 0x046D:
            e = logi.setdefault(d.get('product_id'), {'pid': d.get('product_id'),
                                                      'product': d.get('product_string') or '',
                                                      'pages': []})
            if (d.get('usage_page') or 0) not in e['pages']:
                e['pages'].append(d.get('usage_page') or 0)
    rep['logitech'] = list(logi.values())
    if not ctrls and not rep['logitech']:
        rep['verdict'].append('No GameSir or Logitech devices found. Check the cable or '
                              'dongle, and that a wireless controller is switched on.')
    elif not rep['verdict']:
        rep['verdict'].append('Devices found. If one of them doesn\'t show up in Deadband, '
                              'close Deadband and run `deadband --doctor --probe`, which '
                              'asks each one a few read-only questions.')
    return rep


def _format_portable(rep):
    L = ['## Deadband diagnostic report',
         f'- Deadband {rep.get("version", "?")}',
         f'- OS: {rep["os"]} ({rep.get("machine", "?")})',
         f'- Python {rep["python"]}, {rep.get("hidapi", "?")}',
         '- Raw USB (PyUSB + libusb-package): '
         + ('installed' if rep.get('raw_usb') else 'not installed'), '',
         '### Devices']
    if not rep['controllers'] and not rep['logitech']:
        L.append('(no GameSir/Logitech devices found)')
    for c in rep['controllers']:
        fw = f'  firmware {c["bcd"] >> 8:x}.{c["bcd"] & 0xff:02x}' if c.get('bcd') else ''
        L.append(f'- GameSir {c["pid"]:04x} "{c["product"]}" -> {c["model"]}, '
                 f'via {c["via"]}{fw}  [{c["id"]}]')
    for d in rep['logitech']:
        pages = ' '.join(f'0x{p:04x}' for p in d['pages'])
        L.append(f'- Logitech {d["pid"]:04x} "{d["product"]}" (usage pages {pages})')
    L += ['', '### Verdict'] + rep['verdict']
    return '\n'.join(L)


def _probe_gamesir_portable():
    """The family's three read questions to every GameSir controller found,
    over whichever path Deadband itself would use (HID, or raw USB)."""
    import hidcompat as hid
    from gs_common import find_controllers, pad
    out = ['### Probe: GameSir controllers']
    ctrls = find_controllers()
    if not ctrls:
        return out + ['- none found']
    for c in ctrls:
        out.append(f'- {c["pid"]:04x} "{c.get("product") or ""}" [{c["id"]}]')
        for node in c['nodes']:
            dev = hid.device()
            try:
                dev.open_path(node.encode())
                dev.set_nonblocking(True)
            except Exception as e:
                out.append(f'    {node}: could not open ({e})')
                continue
            try:
                for _ in range(3):                  # spaced: a question sent right
                    dev.write(pad(0x0F, 0xF2))      # after a heartbeat is dropped
                    time.sleep(0.3)
                    while dev.read(64):
                        pass
                for label, cmd, kind in (('firmware', (0x0F, 0x09), 0x0A),
                                         ('active profile', (0x0F, 0x0B), 0x0C),
                                         ('bank 1 @0 x16', (0x0F, 0x04, 0x01, 0, 0, 0x10), 0x05)):
                    dev.write(pad(*cmd))
                    got, end = None, time.time() + 1.0
                    while got is None and time.time() < end:
                        r = dev.read(64)
                        if r and r[0] == 0x10 and len(r) > 1 and r[1] == kind:
                            got = bytes(r[:24]).hex(' ')
                        time.sleep(0.003)
                    out.append(f'    {node} {label}: {got or "no reply"}')
            except Exception as e:
                out.append(f'    {node}: failed ({e!r})')
            finally:
                try:
                    dev.close()
                except Exception:
                    pass
    return out


def collect():
    """Gather the full diagnostic picture (structured)."""
    if not sys.platform.startswith('linux'):
        return _collect_portable()
    rep = {
        'app': 'Deadband',
        'version': _version(),
        'os': _os_release(),
        'nixos': is_nixos(),
        'kernel': platform.release(),
        'python': sys.version.split()[0],
        'session': os.environ.get('XDG_SESSION_TYPE', '?'),
        'desktop': os.environ.get('XDG_CURRENT_DESKTOP', '?'),
        'hidapi_backend': _hidapi_backend(),
        'rules': {},
        'nodes': [],
        'usb_devices': [],
        'g7se_devices': [],
        'usb_links': [],
        'evdev': [],
        'verdict': [],
    }
    try:
        import hidcompat as hid
        rep['hidapi_version'] = getattr(hid, '__version__', '?')
        rep['hidapi_impl'] = getattr(hid, 'IMPL', 'hidapi (cython)')
    except Exception:
        rep['hidapi_version'] = 'IMPORT FAILED'
    try:
        from vendors.gamesir.usb_transport import BACKEND, library_version
        version = library_version()
        rep['raw_usb_backend'] = BACKEND + (f' — {version}' if version else ' — unavailable')
    except Exception:
        rep['raw_usb_backend'] = 'native libusb-1.0 — unavailable'

    for label, (paths, source) in UDEV_RULES.items():
        found = _find_rule(paths)
        # with no source tree (an installed app) we can't compare, so don't
        # claim the rule is stale -- that reads as a problem when it isn't
        diff = (_compare_rules(found, source)
                if (found and os.path.exists(source)) else None)
        rep['rules'][label] = {
            'installed': found is not None,
            'path': found,
            'packaged': bool(found and found.startswith('/usr/lib/')),
            'source_present': os.path.exists(source),
            # current = every rule this version ships is installed; extra
            # local rules don't make it stale
            'current': None if diff is None else not diff['missing'],
            'missing': diff['missing'] if diff else [],
            'extra': diff['extra'] if diff else [],
        }

    for n in _sysfs_nodes():
        entry = dict(n)
        entry.update(open_ladder(n['node']))
        rep['nodes'].append(entry)

    # Which button-code convention each gamepad node uses. Read passively from
    # the node's advertised EV_KEY bitmap -- nothing has to be pressed. This is
    # here because "X and Y are swapped" was open across two issues (#10, #17)
    # with no way to tell from a report which of the two layouts the reporter's
    # pad used. A bitmap is only a hint: the G7 native identity advertises extra
    # codes while physically following the standard mapping, verified in #17.
    try:
        import reader
        from gs_common import parse_devices, VENDOR_VID
        for d in parse_devices():
            if d['vendor'] != VENDOR_VID:
                continue
            for ev in d.get('events', []):
                try:
                    fd = os.open(ev, os.O_RDONLY | os.O_NONBLOCK)
                except OSError as e:
                    rep['evdev'].append({'node': ev, 'name': d.get('name', ''),
                                         'pid': d.get('product'), 'error': e.strerror})
                    continue
                try:
                    keys = reader.keybits(fd)
                finally:
                    os.close(fd)
                pad = sorted(c for c in keys if 0x130 <= c <= 0x13e)
                if not pad:
                    continue          # keyboard/mouse/consumer node, not a pad
                rep['evdev'].append({
                    'node': ev, 'name': d.get('name', ''), 'pid': d.get('product'),
                    'count': len(pad), 'btn_c': reader.BTN_C in keys,
                    'layout': reader._key_map(keys, d.get('product'))[1],
                })
    except Exception:
        pass

    try:
        import controller_profile as profiles
        from gs_common import find_controllers
        for dev in find_controllers():
            if _se and dev.get('pid') in _se.LAYOUT_PIDS:
                meta = dev.get('usb') or {}
                node = '/dev/bus/usb/%03d/%03d' % (meta.get('bus', 0), meta.get('address', 0))
                tested = _se.LAYOUT_PIDS[dev['pid']]
                full = bool(_se.LAYOUTS[tested].get('FULL_VIEW'))
                rep['g7se_devices'].append({
                    'pid': dev['pid'],
                    'identity': 'G7 SE (' + ('full configuration' if full
                                             else 'rear remaps and report rate') + ')',
                    'product': dev.get('product', ''), 'port': dev['port'],
                    'bcd': dev.get('bcd'), 'node': node,
                    'access': os.access(node, os.R_OK | os.W_OK),
                    'interfaces': _interfaces(meta.get('sysfs')),
                })
                supported = dev.get('bcd') == tested
                features = ('Button remaps (including LT/RT), sticks, triggers, grip and '
                            'trigger vibration, report rate and Backup & Restore are'
                            if full else
                            'L4/R4 remapping and 250/500/1000 Hz rate settings are')
                rep['verdict'].append(
                    f'G7 SE (3537:{dev["pid"]:04x}) found. ' + (
                    f'{features} verified on descriptor {_se.descriptor_name(tested)}. '
                    'Configuration uses native USB with a fresh Xbox authentication '
                    'exchange when needed (requires OpenSSL). Release to games afterward.'
                    if supported else 'This firmware is input-only; configuration on this '
                    f'identity was verified only on descriptor {_se.descriptor_name(tested)}.')
                    + ('' if os.access(node, os.R_OK | os.W_OK)
                        else ' USB access is missing; install the G7 SE udev rule and reconnect.'))
                continue
            if (dev.get('pid') not in USB_IDENTITIES and _g7_candidate(dev)):
                meta = dev.get('usb') or {}
                node = '/dev/bus/usb/%03d/%03d' % (meta.get('bus', 0), meta.get('address', 0))
                rep['usb_devices'].append({
                    'pid': dev['pid'], 'identity': 'G7 Pro, untested edition (tried by name)',
                    'g7se': False, 'candidate': True,
                    'product': dev.get('product', ''), 'port': dev['port'],
                    'node': node, 'access': os.access(node, os.R_OK | os.W_OK),
                    'interfaces': _interfaces(meta.get('sysfs')),
                })
                continue
            if dev.get('pid') not in USB_IDENTITIES:
                # An identity Deadband doesn't know and that has no hidraw node
                # (so the HID section can't show it): list it with its interfaces,
                # which is what a report about a new mode needs (#41, 108f).
                if not dev.get('nodes') and profiles.detect_one(
                        dev.get('pid'), dev.get('product')) is None:
                    meta = dev.get('usb') or {}
                    node = '/dev/bus/usb/%03d/%03d' % (meta.get('bus', 0), meta.get('address', 0))
                    rep['usb_devices'].append({
                        'pid': dev['pid'], 'g7se': False,
                        'identity': _known.describe(dev['pid']) or 'not recognised',
                        'product': dev.get('product', ''), 'port': dev['port'],
                        'node': node, 'access': os.access(node, os.R_OK | os.W_OK),
                        'interfaces': _interfaces(meta.get('sysfs')),
                    })
                continue
            # 3537:1004 is shared with the T4 Kaleid (mainline xpad); only report
            # it as a G7 Pro identity when the device names itself one.
            try:
                if not _g7.is_g7_device(dev.get('pid'), dev.get('product')):
                    continue
            except NameError:
                pass
            meta = dev.get('usb') or {}
            node = '/dev/bus/usb/%03d/%03d' % (meta.get('bus', 0), meta.get('address', 0))
            identity = USB_IDENTITIES[dev['pid']]
            se_fallback = bool(_se and dev['pid'] == _se.PID_HID_664
                               and _se.is_g7se_product(dev.get('product')))
            if se_fallback:
                identity = 'G7 SE 6.64 DirectInput fallback (not configurable)'
            rep['usb_devices'].append({
                'pid': dev['pid'], 'identity': identity, 'g7se': se_fallback,
                'product': dev.get('product', ''), 'port': dev['port'],
                'node': node, 'access': os.access(node, os.R_OK | os.W_OK),
                'interfaces': _interfaces(meta.get('sysfs') or dev.get('sysfs')),
            })
    except Exception:
        pass

    # ---- overall verdicts, most-specific first ----
    gsnodes = [n for n in rep['nodes'] if n['vid'] == 0x3537]
    # Tarantula Pro 8K in its non-PC mode. It auto-detects its host; config only
    # works in PC/XBOX mode (3537:103d). As 103c its vendor channel is declared
    # but never answers, so say what that means rather than list an unknown pad.
    if any(n['pid'] == 0x103C for n in gsnodes):
        rep['verdict'].append(
            'GameSir Tarantula (3537:103c) found in its non-PC mode, where it can\'t be '
            'configured. Configuration needs its PC/XBOX mode (3537:103d). GameSir\'s '
            'manual: hold Home + X for 2 seconds (the light turns green); holding Home '
            'for 10 seconds restores automatic mode detection.')
    for n in rep['usb_devices']:
        if n['pid'] in G7_HE_IDENTITIES:
            rep['verdict'].append(
                'G7 HE (3537:1065) found. Input works through the kernel\'s xpad '
                'driver, and on firmware 6.64 Deadband can configure it over the '
                'G7 SE family channel: rear-button remaps, poll rate, and the '
                'full trigger/stick/vibration pages. Choose Configure to claim '
                'the pad for editing; input returns on Save and Release.')
        elif _se and n['pid'] == _se.PID_GIP_ALT_664:
            rep['verdict'].append(
                'G7 SE (3537:108f) found in an Xbox mode Deadband hasn\'t been tested with '
                'yet. Input works through the kernel\'s xpad driver; configuration is '
                'tested on 3537:1069 only.')
        elif n.get('candidate'):
            rep['verdict'].append(
                f'G7 Pro 3537:{n["pid"]:04x} found: an edition Deadband hasn\'t seen before. It '
                'is tried as an untested edition: settings are only offered once the '
                'controller answers, and every save is read back. Please share this report '
                'in an issue so it can be added properly.')
        elif n['identity'] == 'not recognised':
            rep['verdict'].append(
                f'GameSir 3537:{n["pid"]:04x} found, an identity Deadband doesn\'t recognise '
                'yet. Its interfaces are listed under Devices; please share this report '
                'in an issue so it can be added.')
    # Models Deadband can name but not configure yet (vendors/gamesir/known_ids).
    seen = set()
    for c in gsnodes + rep['usb_devices']:
        name = _known.model(c['pid'])
        if name and c['pid'] not in seen:
            seen.add(c['pid'])
            rep['verdict'].append(
                f'GameSir {name} (3537:{c["pid"]:04x}) found. Deadband recognises this '
                'model but can\'t configure it yet, so it only shows its input and never '
                'sends it settings. Please share this report in an issue so support can '
                'be added.')
    if not gsnodes and not rep['usb_devices'] and not rep['g7se_devices']:
        others = _platform_mode_devices()
        if others:
            found = ', '.join(f'{o["vendor"]} {o["vid"]:04x}:{o["pid"]:04x}'
                              + (f' "{o["product"]}"' if o['product'] else '')
                              for o in others)
            rep['verdict'].append(
                'No GameSir device is enumerated, but a controller from another '
                f'platform is: {found}. A GameSir pad changes its USB VENDOR id '
                'when you switch platform mode, so if you just used a button '
                'combo it may have moved to Switch/PS mode rather than into '
                'configuration mode. Put it back in Xbox/XInput mode and re-check.')
            if any((o['vid'], o['pid']) == _SN_WIRED_DS4 for o in others):
                rep['verdict'].append(
                    'A 054c:09cc "Wireless Controller" may be a GameSir Super '
                    'Nova on its USB-C cable: plugged in from off, it always '
                    'comes up as a DualShock 4, and the mode combo does not '
                    'change it once plugged in. Input works. To configure it, '
                    'use its 2.4 GHz dongle in PC mode.')
        else:
            rep['verdict'].append(
                'No GameSir device is enumerated. If one is plugged in, check '
                '`lsusb` — a platform-mode combo changes the USB vendor id, so a '
                'mode-switched pad will appear under another vendor entirely. If '
                'it is absent from `lsusb` too, that is a kernel/USB-level '
                'problem (check `dmesg`), not an app problem.')
    elif gsnodes and all(n['verdict'] == 'no-access' for n in gsnodes):
        rule = rep['rules'].get('GameSir', {})
        if rep.get('nixos'):
            rep['verdict'].append(
                'GameSir device found but NOT openable (permission denied). On '
                'NixOS the udev rule must come from your configuration (files '
                'copied into /etc/udev/rules.d are generated over). Easiest: use '
                f'the community flake — {NIX_FLAKE_URL} — whose NixOS module '
                'wires the rule up. Or add it declaratively:\n'
                '    services.udev.extraRules = builtins.readFile '
                f'"{UDEV_RULES["GameSir"][1]}";\n'
                'then `sudo nixos-rebuild switch` and UNPLUG AND REPLUG the '
                'controller.')
        elif not rule.get('installed') or rule.get('current') is False:
            if rule.get('source_present'):
                fix = (f'    sudo cp "{UDEV_RULES["GameSir"][1]}" /etc/udev/rules.d/\n'
                       '    sudo udevadm control --reload-rules && sudo udevadm trigger')
            else:
                # installed app, no source tree: reinstalling the package is the
                # route, not copying a file they don't have
                fix = ('    reinstall/update the package (it ships the rule), then\n'
                       '    sudo udevadm control --reload-rules && sudo udevadm trigger')
            why = ('the udev rule is NOT installed' if not rule.get('installed')
                   else 'the installed udev rule is missing rules this version '
                        'has')
            rep['verdict'].append(
                f'GameSir device found but NOT openable (permission denied), and '
                f'{why}. Fix:\n'
                + fix + '\nthen UNPLUG AND REPLUG the controller.')
        else:
            rep['verdict'].append(
                'GameSir device found but NOT openable (permission denied) even '
                'though the udev rule IS installed. Unplug and replug the device '
                '(udevadm trigger does not always re-apply the access tag), and '
                'make sure you are on a local (not SSH/remote) login.')
    elif any(n['verdict'] == 'backend' for n in gsnodes):
        msg = ('The device node is openable, but the Python hidapi library cannot '
               'open it — your hidapi is built with the libusb backend '
               f'({rep["hidapi_backend"]}), which cannot open /dev/hidraw devices. ')
        if rep.get('nixos'):
            msg += ('On NixOS, override the package to build with the hidraw '
                    'backend — the community flake already does this:\n'
                    f'    {NIX_FLAKE_URL}\n'
                    'or in your own config:\n'
                    '    python3Packages.hidapi.overrideAttrs (o: { env = '
                    '(o.env or {}) // { HIDAPI_WITH_HIDRAW = "1"; }; })')
        else:
            msg += ('The pip package DEFAULTS to libusb when built from source; '
                    'rebuild it with the hidraw backend (HIDAPI_WITH_HIDRAW is '
                    'the selector, and --no-cache-dir is required or pip '
                    'silently reuses the previously built libusb wheel from its '
                    'cache):\n'
                    '    HIDAPI_WITH_HIDRAW=1 pip install --user --force-reinstall '
                    '--no-cache-dir --no-binary :all: hidapi\n'
                    'Build prerequisites: gcc, python3-devel, and libudev headers '
                    '— on Fedora/Bazzite: rpm-ostree install systemd-devel (then '
                    'reboot); on Debian/Ubuntu: sudo apt install build-essential '
                    'python3-dev libudev-dev.')
        rep['verdict'].append(msg)
    elif any(n['verdict'] == 'ok' for n in gsnodes):
        rep['verdict'].append('GameSir device access: OK.')
    for n in gsnodes:
        try:
            with open(f'/sys/class/hidraw/{os.path.basename(n["node"])}/device/'
                      'report_descriptor', 'rb') as f:
                dropped = _media_keys_dropped(f.read())
        except OSError:
            continue
        if dropped:
            rep['verdict'].append(
                'Linux drops media keys (volume, play/pause) from this controller. '
                'A small system fix corrects that; see Manual → Troubleshooting.')
            break
    if rep['usb_devices']:
        # Sourced from protocol.CONFIG_PIDS, never hand-listed: this line used to
        # read (0x109B, 0x109C) and so told Amazon-edition owners their working
        # configuration identity was unrecognised.
        ready = [n for n in rep['usb_devices'] if n['pid'] in G7_WRITABLE]
        transition = [n for n in rep['usb_devices'] if n['pid'] == 0x100A]
        native = [n for n in rep['usb_devices'] if n['pid'] == 0x1022]
        nova = [n for n in rep['usb_devices'] if n['pid'] in SUPER_NOVA_IDENTITIES]
        if any(n['pid'] in _sn.CONFIG_PIDS for n in nova):
            rep['verdict'].append(
                'GameSir Super Nova dongle found (3537:103e). Remaps, vibration '
                'and stick/trigger deadzones are configurable through its HID '
                'configuration channel, which needs the dongle in PC mode and '
                'hidraw access (the GameSir udev rule). The id is shared with the '
                'T3 Pro; the app checks the pad\'s device type before writing.')
        if any(n['pid'] not in _sn.CONFIG_PIDS for n in nova):
            rep['verdict'].append(
                'GameSir Super Nova (wired, 3537:100e) found. Input works; the '
                'app does not configure it over the cable (it only comes up as '
                '100e when plugged in while already on in Xbox mode, and that '
                'channel was never verified). Use the 2.4 GHz dongle to configure it.')
        other_ed = [n for n in rep['usb_devices'] if n['pid'] in G7_UNCONFIRMED]
        if other_ed:
            names = ', '.join(sorted({G7_UNCONFIRMED[n['pid']] for n in other_ed}))
            pids = ', '.join(sorted({f'3537:{n["pid"]:04x}' for n in other_ed}))
            rep['verdict'].append(
                f'G7 Pro {names} found ({pids}). Input works. Deadband '
                'recognises this edition but does not configure it: no config '
                'write has ever been confirmed on this USB id. The editions '
                'differ only by that id, so it may well work — it has just never '
                'been proven, and guessing is how a different controller '
                'entirely ended up on this list once (issue #14). If you are '
                'willing to try it, say so on an issue; that is exactly what '
                'would unblock it.')
        if ready:
            if any(n['access'] for n in ready):
                kinds = ', '.join(sorted({n['identity'].split()[0] for n in ready}))
                rep['verdict'].append(
                    f'G7 Pro {kinds} configuration access: OK.')
            else:
                rep['verdict'].append(
                    'G7 Pro configuration identity found, but raw USB access is '
                    'denied; install the current 70-gamesir.rules and replug it.')
        elif transition:
            if any(n['access'] for n in transition):
                rep['verdict'].append(
                    'G7 Pro 100a HID identity found; Deadband can transition it '
                    'automatically to 109b/109c for configuration.')
            else:
                rep['verdict'].append(
                    'G7 Pro 100a HID identity found, but the automatic transition '
                    'is blocked by raw USB permissions; install the current '
                    '70-gamesir.rules and replug it.')
        elif native:
            rep['verdict'].append(
                'G7 Pro 1022 native/GIP identity found. Input is available, but '
                'configuration requires holding SHARE + MENU together. Be aware '
                'that combo also resets the active profile\'s remaps and the '
                'Shift layer, so back them up first if you care about them.')

        kal_ready = [n for n in rep['usb_devices'] if n['pid'] in KALEID_WRITABLE]
        kal_other = [n for n in rep['usb_devices']
                     if n['pid'] in KALEID_IDENTITIES and n['pid'] not in KALEID_WRITABLE
                     and not n.get('g7se')]
        if any(n.get('g7se') for n in rep['usb_devices']):
            rep['verdict'].append(
                'G7 SE (firmware 6.64) is in its DirectInput fallback, 3537:1082. '
                'Hot-plugged on Linux its host auto-detect gives up on Xbox mode; '
                'plug it in before booting and it comes up as 3537:1069 (Xbox/GIP), '
                'which xpad drives and Deadband configures.')
        if kal_ready:
            if any(n['access'] for n in kal_ready):
                rep['verdict'].append('Kaleid lighting configuration access: OK.')
            else:
                rep['verdict'].append(
                    'Kaleid found in Xbox mode, but raw USB access is denied; '
                    'install the current 70-gamesir.rules and replug it.')
        elif kal_other:
            rep['verdict'].append(
                'Kaleid found, but not in Xbox mode. Press M + Xbox to cycle it '
                'until it comes up as 3537:1012; its lighting is editable only '
                'there. Input works in every mode.')

    logi_nodes = [n for n in rep['nodes'] if n['vid'] == 0x046D]
    monodes = [n for n in logi_nodes if n['pid'] in LOGI_SUPPORTED]
    if monodes and all(n['verdict'] == 'no-access' for n in monodes):
        rep['verdict'].append(
            'Logitech mouse found but not openable — install its udev rule '
            '(Settings shows the commands on the mouse page) and replug.')
    elif logi_nodes and not monodes:
        # Another Logitech mouse (#86: a G203): the rule is deliberately
        # G502 X-only, so "install the rule" would be wrong advice.
        names = sorted({n['product'] or f'046d:{n["pid"]:04x}' for n in logi_nodes})
        rep['verdict'].append(
            f'{", ".join(names)} found. Deadband only configures the Logitech '
            'G502 X LIGHTSYNC, so it leaves this mouse alone; nothing to fix.')
    try:
        rep['usb_links'] = _usb_links()
    except Exception:
        pass                      # best effort: never cost someone their report
    return rep


def format_report(rep):
    """The structured report as paste-into-an-issue text."""
    if rep.get('portable'):
        return _format_portable(rep)
    L = []
    L.append('## Deadband diagnostic report')
    L.append(f'- Deadband {rep.get("version", "?")}')
    L.append(f'- OS: {rep["os"]}  (kernel {rep["kernel"]})')
    L.append(f'- Session: {rep["session"]} / {rep["desktop"]}')
    L.append(f'- Python {rep["python"]}, {rep.get("hidapi_impl", "hidapi")} {rep.get("hidapi_version", "?")} '
             f'— backend: {rep["hidapi_backend"]}')
    L.append(f'- Raw USB: {rep.get("raw_usb_backend", "?")}')
    for label, r in rep['rules'].items():
        L.append(f'- udev rule ({label}): {_rule_status(r)}')
    L.append('')
    L.append('### Devices')
    # Link speed per physical device: decides what poll rate is actually deliverable.
    for u in rep.get('usb_links', []):
        sp = u['speed_mbps']
        kind = ('High Speed' if sp >= 480 else 'Full Speed' if sp >= 12 else 'Low Speed')
        rate = (f', input every {u["in_interval_us"]:g} us (up to {u["max_rate"]} reports/s)'
                if u.get('max_rate') else '')
        L.append(f'- USB {u["port"]}  {VENDOR_NAMES.get(u["vid"], hex(u["vid"]))} '
                 f'{u["pid"]:04x}  "{u["product"]}"  link: {sp:g}M ({kind}){rate}')
    if not rep['nodes']:
        L.append('(no GameSir/Logitech HID devices enumerated)')
    for n in rep['nodes']:
        vend = VENDOR_NAMES.get(n['vid'], hex(n['vid']))
        L.append(f'- {n["node"]}  {vend} {n["pid"]:04x}  "{n["product"]}"'
                 + (f'  port {n["usb_path"]}' if n['usb_path'] else ''))
        L.append(f'    perms: {n["perms"]}')
        L.append(f'    os.open: {n["os_open"]}   hidapi: {n["hid_open"]}'
                 f'   → {n["verdict"].upper()}')
        if n.get('vendor_channel'):
            L.append(f'    vendor channel: {n["vendor_channel"]}')
    for n in rep.get('evdev', []):
        if n.get('error'):
            L.append(f'- {n["node"]}  "{n["name"]}"  cannot open: {n["error"]}')
            continue
        L.append(f'- {n["node"]}  "{n["name"]}"  {n["count"]}/15 gamepad buttons'
                 f'  layout: {n["layout"].upper()}')
        if n['layout'] == 'sequential':
            L.append('    advertises BTN_C, which may indicate sequential button '
                     'numbering; capabilities alone do not confirm physical order. '
                     'Deadband\'s button names may be wrong '
                     'for this pad. Please mention this on an issue.')

    for n in rep.get('usb_devices', []) + rep.get('g7se_devices', []):
        L.append(f'- {n["node"]}  GameSir {n["pid"]:04x} '
                 f'({n.get("identity", "unknown")})  "{n["product"]}" port {n["port"]}')
        if _se and (n['pid'] in _se.LAYOUT_PIDS or n['pid'] in _se.HE_PIDS):
            L.append('    diagnostic USB access: ' + ('OK' if n['access'] else 'PERMISSION DENIED'))
        elif n['pid'] not in NEEDS_USB and not n.get('candidate'):
            # Deadband only opens the identities it can configure, plus the one
            # it transitions through. Everything else -- a detect-only edition,
            # or 1022, which is transitioned by holding SHARE + MENU on the pad
            # rather than over USB -- is never opened, so a denial here is the
            # intended state and not a fault. Printing PERMISSION DENIED sent a
            # reporter chasing a udev rule that is absent on purpose (#17).
            L.append('    raw USB access: not required (Deadband never opens this identity)')
        else:
            L.append('    raw USB access: ' + ('OK' if n['access'] else 'PERMISSION DENIED'))
        for i in n.get('interfaces', []):
            cls, sub, proto = i['cls'], i['sub'], i['proto']
            # ff/47/d0 = Xbox GIP, ff/5d/01 = Xbox 360 XInput. A higher unclaimed
            # GIP interface is usually audio. Interface 0 carries input -- AND, on
            # a G7 Pro config identity like 10ba, the config channel itself.
            if (cls, sub, proto) == ('ff', '47', 'd0'):
                kind = ('   <- Xbox GIP (input; on a G7 Pro config identity, also config)'
                        if i['name'].endswith(':1.0') else '   <- Xbox GIP (usually audio)')
            elif (cls, sub, proto) == ('ff', '5d', '01'):
                kind = '   <- Xbox 360 XInput (input)'
            elif cls == 'ff' and i['driver'] == '-':
                kind = '   <- vendor, unclaimed (config candidate)'
            else:
                kind = ''
            L.append(f"    iface {i['name']}: class {cls}/{sub}/{proto}"
                     f"  driver {i['driver']}{kind}")
            if i.get('eps'):
                # our transport hardcodes EP_OUT 0x02 / EP_IN 0x82; a mismatch
                # means the claim succeeds and every transfer then times out
                L.append(f"      endpoints: {', '.join(i['eps'])}")
    L.append('')
    L.append('### Verdict')
    for v in rep['verdict'] or ['Nothing conclusive — attach this report to the issue.']:
        L.append(v)
    return '\n'.join(L)


# --------------------------------------------------------------- --probe
# Opt-in, READ-ONLY device questions for a bug report: things the plain report
# can't know without talking to the device. Nothing here writes a setting.

def _probe_mouse():
    """G502 X: firmware, onboard-profile layout and every profile's checksum --
    and, where a checksum doesn't match, where in the sector one DOES (that
    would point at a different profile size/format, issue #28)."""
    out = ['### Probe: Logitech G502 X']
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.join(here, 'vendors', 'logitech'))
    try:
        import hidpp
        import onboard
    except Exception as e:
        return out + [f'- could not load the mouse code: {e}']
    try:
        dev = hidpp.find_device()
    except Exception as e:
        return out + [f'- lookup failed: {e!r}']
    if dev is None:
        return out + ['- no G502 X answered (off, asleep, or not connected)']
    with dev:
        path = dev.path.decode() if isinstance(dev.path, bytes) else dev.path
        out.append(f'- answered on {path} as device 0x{dev.device_index:02x}')
        try:
            fi = dev.get_feature_index(0x0003)            # DEVICE_FW_VERSION
            if fi:
                for e in range(dev.request(fi, 0)[0]):
                    d = dev.request(fi, 1, bytes([e]))
                    name = bytes(d[1:4]).decode('ascii', 'replace').strip('\x00 ')
                    if not name and not any(d[4:8]):
                        continue                          # an unused slot
                    out.append(f'- firmware entity {e}: type {d[0]} {name} '
                               f'{d[4]:02x}.{d[5]:02x} build {int.from_bytes(d[6:8], "big"):04x}')
        except Exception as e:
            out.append(f'- firmware version: unavailable ({e!r})')
        try:
            info = dev.onboard_info()
        except Exception as e:
            return out + [f'- onboard profiles: unavailable ({e!r})']
        try:                       # blank, or listing sectors? (#28: both mean factory)
            head = dev._mem_read16(info['feature_index'], 0x0000, 0)
            out.append(f'- profile list (RAM sector 0) starts: {bytes(head[:12]).hex(" ")}')
        except Exception as e:
            out.append(f'- profile list: unreadable ({e!r})')
        out.append('- onboard: ' + ', '.join(f'{k} {info[k]}' for k in (
            'memory_model_id', 'profile_format', 'macro_format', 'profile_count',
            'oob_count', 'button_count', 'sector_count', 'sector_size')))
        try:
            mode = dev.request(info['feature_index'], 0x02)[0]
            out.append(f'- mode: {"onboard" if mode == 1 else "host" if mode == 2 else mode}, '
                       f'active profile sector {dev.current_profile()}')
        except Exception as e:
            out.append(f'- mode: unavailable ({e!r})')
        size = info['sector_size']
        try:
            headers = dev.profile_headers()
        except Exception as e:
            return out + [f'- profile directory: unreadable ({e!r})']
        for sector, enabled in headers:
            try:
                raw = dev.read_sector(sector, size)
            except Exception as e:
                out.append(f'- sector {sector}: unreadable ({e!r})')
                continue
            stored = int.from_bytes(raw[-2:], 'big')
            computed = onboard.crc16_ccitt(raw[:-2])
            line = (f'- sector {sector} (enabled {enabled}): read {len(raw)} bytes, '
                    f'CRC stored {stored:04x} computed {computed:04x} '
                    f'{"OK" if stored == computed else "MISMATCH"}')
            if stored != computed:
                blank = 'all 0xFF' if set(raw) == {0xFF} else 'all 0x00' if set(raw) == {0} else ''
                found = [k for k in range(16, len(raw) - 1)
                         if onboard.crc16_ccitt(raw[:k]) == int.from_bytes(raw[k:k + 2], 'big')]
                line += (f'; {blank}' if blank else '') + (
                    f'; a matching CRC sits after byte {found}' if found
                    else '; no matching CRC anywhere in the sector')
                line += f'; head {raw[:8].hex(" ")} tail {raw[-6:].hex(" ")}'
                # a profile one byte longer/shorter than reported would put the
                # real CRC partly outside what we read: try those sizes too
                for alt in (size + 1, size - 1):
                    try:
                        r2 = dev.read_sector(sector, alt)
                        ok2 = onboard.crc16_ccitt(r2[:-2]) == int.from_bytes(r2[-2:], 'big')
                        line += f'; read as {alt} bytes: CRC {"OK" if ok2 else "mismatch"}'
                    except Exception as e:
                        line += f'; read as {alt} bytes: refused ({type(e).__name__})'
            out.append(line)
    return out


def _probe_gamesir():
    """GameSir pads Deadband can't configure -- unrecognised ones, and input-only
    modes of known ones (G7 SE 10a0, #41) -- that declare the family's 0x0f/0x10
    vendor reports: ask the family's three READ questions (firmware version,
    active profile, one 16-byte register read) and print the raw replies. That
    says whether the pad speaks the protocol the supported ones do (#11)."""
    import controller_profile as profiles
    from gs_common import pad
    try:
        import hidcompat as hid
    except Exception as e:
        return ['### Probe: GameSir', f'- HID library unavailable: {e}']
    out = ['### Probe: GameSir controllers Deadband can\'t configure yet']
    asked, seen = 0, set()
    for d in hid.enumerate():
        if d.get('vendor_id') != 0x3537 or d.get('path') in seen:
            continue        # hidapi lists a node once per collection: ask it once
        seen.add(d.get('path'))
        pid, product = d.get('product_id'), d.get('product_string') or ''
        known = profiles.detect_one(pid, product)
        if known is not None and known.write_style != 'none':
            continue                             # configurable: nothing to learn
        path = d.get('path')
        node = os.path.basename(path.decode() if isinstance(path, bytes) else path)
        channel = _vendor_channel(os.path.join('/sys/class/hidraw', node))
        if '0x0f' not in channel or '0x10' not in channel:
            continue
        asked += 1
        out.append(f'- 3537:{pid:04x} "{product}" on /dev/{node} ({channel})')
        dev = hid.device()
        try:
            dev.open_path(path)
            dev.set_nonblocking(True)
            out += _family_questions(dev)
        except Exception as e:
            out.append(f'    could not ask it: {e!r}')
        finally:
            try:
                dev.close()
            except Exception:
                pass
    if not asked:
        out.append('- none to ask (no GameSir HID config channel that Deadband '
                   'can\'t already use)')
    return out


# The family's read-only questions, each with the reply that answers it. Pads
# like the Tarantula 8K answer LATE while streaming input -- up to 8000 reports a
# second -- so a reply is matched to its question (a late one used to land in the
# next question's window and read as 'no reply', #73), the stream is drained as
# fast as it comes, and each question is asked up to three times, as the app does.
FAMILY_QUESTIONS = (
    ('firmware (0f 09)', (0x0F, 0x09), (0x10, 0x0A)),
    ('active profile (0f 0b)', (0x0F, 0x0B), (0x10, 0x0C)),
    ('read bank 1 @0x0000 x16 (0f 04)', (0x0F, 0x04, 0x01, 0x00, 0x00, 0x10),
     (0x10, 0x05, 0x01, 0x00, 0x00)),
)


def _family_questions(dev, tries=3, wait=0.8):
    """Ask a family-protocol pad the read-only questions; one line each."""
    from gs_common import pad
    lines = []
    for label, cmd, want in FAMILY_QUESTIONS:
        answer, streamed = None, 0
        for _attempt in range(tries):
            dev.write(pad(*cmd))
            end = time.time() + wait
            while time.time() < end and answer is None:
                r = dev.read(64)
                if not r:
                    time.sleep(0.0005)
                elif bytes(r[:len(want)]) == bytes(want):
                    answer = bytes(r[:24]).hex(' ')
                else:
                    streamed += 1
            if answer is not None:
                break
        note = f'  ({streamed} input reports streamed meanwhile)' if streamed else ''
        lines.append(f'    {label}: {answer or "no reply"}{note}')
    return lines


def _ask(dev, cmd, want, wait=0.6):
    """Send one family command; return the first reply starting with `want`."""
    from gs_common import pad
    dev.write(pad(*cmd))
    end = time.time() + wait
    while time.time() < end:
        r = dev.read(64)
        if not r:
            time.sleep(0.001)
            continue
        if bytes(r[:len(want)]) == bytes(want):
            return bytes(r)
    return None


def _probe_buttons():
    """Supported Cyclone-family pads: the first 7 bytes of every button record in
    the ACTIVE profile. Deadband reads only [enable, target]; what a key
    combination set in GameSir's app stores after those is what this shows
    (issue #30). Read-only."""
    import controller_profile as profiles
    try:
        import hidcompat as hid
    except Exception as e:
        return ['### Probe: button records', f'- HID library unavailable: {e}']
    out = ['### Probe: button records (active profile, first 7 bytes each)']
    seen = set()
    for d in hid.enumerate():
        if d.get('vendor_id') != 0x3537 or d.get('path') in seen:
            continue
        seen.add(d.get('path'))
        prof = profiles.detect_one(d.get('product_id'), d.get('product_string') or '')
        if prof is None or prof.write_style != 'cyclone':
            continue
        path = d.get('path')
        node = os.path.basename(path.decode() if isinstance(path, bytes) else path)
        if '0x0f' not in _vendor_channel(os.path.join('/sys/class/hidraw', node)):
            continue
        dev = hid.device()
        try:
            dev.open_path(path)
            dev.set_nonblocking(True)
            r = _ask(dev, (0x0F, 0x0B), (0x10, 0x0C))
            if r is None:
                out.append(f'- {prof.short} on /dev/{node}: no profile answer (asleep, or not in Xbox mode?)')
                continue
            bank = r[2]
            out.append(f'- {prof.short} on /dev/{node}, profile {bank}:')
            for name, addr in prof.REMAP_SLOTS:
                rep = _ask(dev, (0x0F, 0x04, bank, addr >> 8, addr & 0xFF, 7),
                           (0x10, 0x05, bank, addr >> 8, addr & 0xFF))
                rec = rep[6:6 + rep[5]].hex(' ') if rep else 'no reply'
                out.append(f'    {name:<10} 0x{addr:04x}: {rec}')
                time.sleep(0.03)            # these pads drop back-to-back commands
        except Exception as e:
            out.append(f'- {prof.short} on /dev/{node}: could not ask it ({e!r})')
        finally:
            try:
                dev.close()
            except Exception:
                pass
    if len(out) == 1:
        out.append('- no Cyclone 2 / G7 Pro 8K / Tarantula 8K connected')
    return out


def _probe_motion():
    """Supported Cyclone-family pads: the whole gyro block of the ACTIVE profile,
    raw, including the bytes Deadband has no name for. Pads whose block was never
    set up can behave differently for the same setting (issue #78). Read-only."""
    import controller_profile as profiles
    try:
        import hidcompat as hid
    except Exception as e:
        return ['### Probe: motion settings', f'- HID library unavailable: {e}']
    out = ['### Probe: motion settings (active profile, raw)']
    seen = set()
    for d in hid.enumerate():
        if d.get('vendor_id') != 0x3537 or d.get('path') in seen:
            continue
        seen.add(d.get('path'))
        prof = profiles.detect_one(d.get('product_id'), d.get('product_string') or '')
        if (prof is None or prof.write_style != 'cyclone' or not prof.motion
                or prof.motion.get('tilt_offset') is None):
            continue
        path = d.get('path')
        node = os.path.basename(path.decode() if isinstance(path, bytes) else path)
        if '0x0f' not in _vendor_channel(os.path.join('/sys/class/hidraw', node)):
            continue
        dev = hid.device()
        try:
            dev.open_path(path)
            dev.set_nonblocking(True)
            out += _motion_block(dev, prof, node)
        except Exception as e:
            out.append(f'- {prof.short} on /dev/{node}: {e}')
        finally:
            dev.close()
    if len(out) == 1:
        out.append('- no controller with this layout connected')
    return out


def _motion_block(dev, prof, node):
    def ask(cmd, want):
        for _ in range(3):                       # pads drop back-to-back commands
            r = _ask(dev, cmd, want)
            if r is not None:
                return r
            time.sleep(0.05)
    r = ask((0x0F, 0x0B), (0x10, 0x0C))
    if r is None:
        return [f'- {prof.short} on /dev/{node}: no profile answer (asleep, or not in Xbox mode?)']
    bank = r[2]
    out = [f'- {prof.short} on /dev/{node}, profile {bank}']
    step = prof.motion['tilt_offset']
    for name, base in (('Aim', prof.motion['act_method']), ('Tilt', prof.motion['act_method'] + step)):
        r = ask((0x0F, 0x04, bank, base >> 8, base & 0xFF, step),
                (0x10, 0x05, bank, base >> 8, base & 0xFF, step))
        out.append(f'    {name:<4} @0x{base:04x}: '
                   + (r[6:6 + step].hex(' ') if r is not None else 'no reply'))
    return out


def _probe_g7_unconfirmed():
    """G7 Pro editions Deadband recognises but doesn't configure yet (any in
    UNCONFIRMED_EDITIONS): does the config channel answer at all? Claims
    interface 0 for a moment (so the pad leaves games for ~2 s), sends only
    heartbeats, the firmware and active-profile queries and one 16-byte read,
    prints the raw replies, and hands the interface back to xpad (issue #17)."""
    from vendors.gamesir.models.g7pro import protocol as g7
    from vendors.gamesir.usb_transport import InterruptHandle
    from gs_common import pad
    out = ['### Probe: G7 Pro editions not configured yet']
    for sysfs in sorted(glob.glob('/sys/bus/usb/devices/*')):
        try:
            vid = int(open(os.path.join(sysfs, 'idVendor')).read(), 16)
            pid = int(open(os.path.join(sysfs, 'idProduct')).read(), 16)
            bus = int(open(os.path.join(sysfs, 'busnum')).read())
            addr = int(open(os.path.join(sysfs, 'devnum')).read())
        except (OSError, ValueError):
            continue
        if vid != g7.VID or pid not in g7.UNCONFIRMED_PIDS:
            continue
        out.append(f'- 3537:{pid:04x} ({g7.edition_name(pid)}) at {bus}-{addr}')
        try:
            h = InterruptHandle.open(g7.VID, (pid,), bus, addr, sysfs,
                                     g7.IFACE, g7.EP_OUT, g7.EP_IN)
        except Exception as e:
            out.append(f'    could not open it: {e}  (the udev rule needs a replug to apply)')
            continue
        seq = [0]
        def send(command, *payload):
            seq[0] = seq[0] % 255 + 1
            h.write(bytes(pad(0x0F, 0x00, seq[0], command, *payload)))
        def collect(wait=0.7):
            got, end = [], time.time() + wait
            while time.time() < end:
                r = h.read(64, timeout_ms=60)
                if r and len(r) > 4 and r[3] == g7.RESPONSE_MARKER and r[4] != g7.INPUT_MARKER:
                    got.append(bytes(r[:20]).hex(' '))
            return sorted(set(got))[:3]
        try:
            for _ in range(3):
                send(0x02, 0xF2, 0x00)               # heartbeat
                time.sleep(0.05)
            collect(0.3)
            for label, cmd in (('firmware (01 09)', (0x01, 0x09)),
                               ('active profile (01 0b)', (0x01, 0x0B)),
                               ('read bank 1 @0x0000 x16 (05 04)', (0x05, 0x04, 0x01, 0x00, 0x00, 0x10))):
                send(*cmd)
                out.append(f'    {label}: ' + ('; '.join(collect()) or 'no reply'))
                send(0x02, 0xF2, 0x00)
        except Exception as e:
            out.append(f'    could not ask it: {e!r}')
        finally:
            h.close()                                # back to xpad
    if len(out) == 1:
        out.append('- none connected')
    return out


def probe():
    """The --probe sections, as report lines. Close Deadband first: it holds
    the same devices."""
    lines = ['', '## Probe (read-only device questions; close Deadband first)']
    parts = ((_probe_gamesir, _probe_buttons, _probe_motion, _probe_g7_unconfirmed, _probe_mouse)
             if sys.platform.startswith('linux') else (_probe_gamesir_portable, _probe_mouse))
    for part in parts:
        try:
            lines += [''] + part()
        except Exception as e:
            lines += ['', f'- probe step failed: {e!r}']
    return '\n'.join(lines)


def run_cli():
    print(format_report(collect()))
    if '--probe' in sys.argv:
        print(probe())
    return 0


if __name__ == '__main__':
    raise SystemExit(run_cli())
