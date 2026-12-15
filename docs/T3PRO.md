# GameSir Tarantula Pro (original, "T3Pro") on Linux

The original Tarantula Pro (2024, firmware 2.06) is not the Tarantula Pro 8K. It
speaks a different wire format from the Cyclone/8K register protocol: short
request/reply commands on a vendor HID collection, the same framing as the Super
Nova's.

This page describes what goes over the wire between the dongle and the PC. Every
write below was replayed from Linux and read back on a real pad.

## Identities

| USB id | What | Notes |
|---|---|---|
| `3537:103e` | "GameSir-Dongle", pad in XInput mode | iface 0 XInput (xpad), iface 1 HID kbd/mouse/consumer **+ vendor page `0xFFA0`** |
| `054c:09cc` | DS4 mode (dongle or cable) | hid-playstation; gyro works natively, no config channel |
| `057e:2009` | Switch mode, probed first on plug | often fails enumeration and moves on |
| `3537:1050` | over the cable in its Xbox 360 mode (an owner's report) | XInput only, no config channel: input-only |

### Telling it apart from a Super Nova
`3537:103e` is also the Super Nova's dongle, and the dongle names itself only
"GameSir-Dongle". The pad answers `0a 01` with its device type in the first data
byte: `00` on a Tarantula Pro, `03` on a Super Nova. That read is the only thing sent
until the byte matches, on every opened connection; any other pad gets nothing else.
Zero is also what an empty reply would hold, so the firmware and address fields must
be filled in as well.

## Framing (vendor collection, page 0xFFA0)

```
OUT report 0x07 (32 bytes): 07 LEN GRP OP payload...   LEN = 3 + len(payload)
IN  report 0x06 (64 bytes): 06 LEN GRP OP payload...   replies echo GRP/OP
```
OP is `01` set, `02` get, `03` set (indexed) and `04` get (indexed).
`08 03` saves the active profile to flash. Most sets return `06 04 GRP OP 00`.

## Commands (the only ones sent)

| GRP OP | Name | Payload |
|---|---|---|
| 0a 01 | get_device_info | → `device_type, fw_hi, fw_lo, mac[6], battery` |
| 0a 02 | set_gamepad_state_report | `mode` (0 off, 1 original, 2 mapped) |
| 0a 04 | set_vibrate_test | `left, right, 0, 0`. Motors take **0-255** |
| 06 01 / 06 02 | set/get_vibrate_level | `left%, right%, 0, 0, 0, 0` (0-100) |
| 05 01 / 05 02 | set/get_key_mapping | get: `page, key`; body below |
| 01 01 / 01 02 | set/get_macro_step | get: `key, index`; body below |
| 07 01 / 07 02 | set/get_light_param | `brightness, speed, mode` |
| 07 03 / 07 04 | set/get_light_color | `zone, (h,s,v) x4`: h 0-255, s/v 0-100 |
| 09 01 / 09 02 | set/get_dpad_param | byte 2 = face-button layout, byte 5 = on-pad macro record mode; the rest is written back as read |
| 04 01 / 04 02 | set/get_motion_curve | |
| 04 03 / 04 04 | set/get_motion_mapping | 11 bytes, see Motion |
| 02 02 / 02 04 | get_stick_curve / get_stick_mapping | |
| 03 02 | get_trigger_param | |
| 08 03 | save_config_page | |

Anything not in this table is refused.

### Lights
- Modes: 0 off, 1 solid, 2 breathing, 3 phantom, 4 streamer, 5 radar.
- Zones: `00` = Home, `04` = bar/panel (visible in solid mode; the animated
  modes draw their own colours there), `05` = A/B/X/Y (one segment each),
  `06` = presumably the swapped-layout (BAYX) set.

### Key mapping body (16 bytes)
`page, trigger, colour[4], key, toggle, turbo mode, turbo rate, output type, count, codes[4]`.
Output type 0 = vacant, 1 = gamepad. Key ids:
B 0, A 1, Y 2, X 3, LB 4, LT 5, L3 6, RB 7, RT 8, R3 9, View 10, Menu 11, D-pad 12-15,
stick directions 16-31, gyro 32-35, L4 36, R4 37, T1-T3 38-40, C1-C4 41-44, Camera 45.

### Remap outputs (key mapping and macro steps)
Output type 1 = pad buttons (codes = up to 4 key ids), 2 = keyboard
(`[modifier bits, usage1, usage2, usage3]`, HID usage ids; bits LCtrl LShift
LAlt LWin RCtrl RShift RAlt RWin), 3 = mouse (`[0, 0, wheel 1/255/128, button
bits L R M Back Fwd]`), 4 = media (`[0, 0, 0, bits Mute VolDn VolUp MicMute
Play Prev Stop Next]`); count = number of code bytes. Keyboard output was
checked on hardware (L4 -> KEY_A on the dongle's keyboard interface).
Turbo: mode 0 off (rate 1), else rate = Hz with mode 1 below 12, 2 for 12-19,
3 from 20 (the pad's 8/12/20 Hz). `toggle` 1 = press-to-latch.

### Motion (gyro handled by the pad)
Mapping (`04 03`/`04 04`, 11 bytes): `angle, range, output (0 off, 1 left
stick, 2 right stick, 3 keys, 4 mouse), kind (0 aim, 1 tilt), axes (0 yaw,
1 roll, 2 combined), activation key, activation (0 off, 1 toggle, 2 while held,
3 always), sensitivity x, sensitivity y, invert x, invert y`. Activation 1 and 2
were checked on the pad.
Curve (`04 01`/`04 02`, 19 bytes): `page, key, trigger, h, s, v, ratio,
deadzone, anti-deadzone, x1, y1, x2, y2, x3, y3, end-deadzone,
end-anti-deadzone, curve type, curvature`.

### Layout
D-pad param byte 2 is the face-button layout: 1 Xbox (ABXY zone colours),
2 Switch (BAYX zone). The vibration level has 5 steps (0/25/50/75/100).

### Macros
- Only L4/R4/T1-T3/C1-C4 take a macro, up to 12 steps.
- A key plays its macro only when its mapping is **Vacant**.
- To write one: set the mapping Vacant, send a Clear step (`key, 0xff, 0...`),
  then steps `0..n`. Each step is
  `key, index, trigger (1 once per press / 2 while held), loop, cycle_hi, cycle_lo, 1, 1, button, 0, 0, 0, start_hi, start_lo, end_hi, end_lo`.
- Times are **milliseconds**. Checked on hardware: 0-300 / 900-1200 played
  A 300 ms, a 600 ms gap, then B 300 ms.
- Byte 5 of the D-pad param is the **on-pad macro record mode**. Leave it 0.

### Live state (after `0a 02 01|02`)
`06 1a 0a 03` arrives at about 76 Hz. Offsets count from byte 4 of the report:

| Offset | Content |
|---|---|
| 0-3 | sticks |
| 4-5 | analog triggers |
| 6 | B A Y X LB LT L3 RB |
| 7 | RT R3 View Menu Left Right Up Down |
| 8 | Home Camera M |
| 9 | L4 R4 T1 T2 T3 C1 C2 C3 |
| 10 | bit 0 = C4 |
| 11-16 | accel, big-endian int16 x3, about 4096/g |
| 17-22 | gyro, big-endian int16 x3, about 13.4 LSB per deg/s |
| 23 on | live LED colours |

Pad frame: x right, y toward the player, z up.

## Tools
- `t3pro_gui.py` + `qml/App/T3*.qml`: the Deadband device tab (lights with
  a live drawing, remaps, macros with recording, gyro, vibration, device info).
- `tools/t3pro.py`: `info`, `backup`, `light`, `color`, `macro`, `vibration`,
  `rumble`. Every stored write is read back and compared. `info` is read-only and
  prints the device type of whatever pad is behind the dongle.
