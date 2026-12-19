# Deadband — Linux device configuration manual

The user guide for **[Deadband](README.md)**: how to use each feature, how to get
out of trouble, and the questions that tend to come up. It covers the supported
GameSir controllers and the Logitech G502 X mouse. For
install and a quick overview start with the [README](README.md); for the protocol,
the app's architecture, and reverse-engineering findings, see
[RESEARCH.md](docs/RESEARCH.md).

## Contents

- [Using the app](#using-the-app) — every feature, what it does and how to use it
- [The mouse (G502 X)](#the-mouse-g502-x) — profiles, buttons, DPI, and macros
- [Troubleshooting & recovery](#troubleshooting--recovery) — when something isn't working
- [FAQ](#faq) — the questions that come up

## Using the app

Launch it from your app menu as **Deadband**, or run `deadband` from a terminal.
Run `deadband --help` for terminal options or `deadband --version` to print the
installed version. Bash, Zsh, and Fish completions are included with the source
installer and Arch package.
Everything below assumes the controller is connected and in **Xbox / XInput
mode**. A G7 Pro at `3537:100a` is transitioned automatically to wired `3537:109b`
or dongle `3537:109c`. If it shows `3537:1022`, hold **SHARE + MENU (☰)** together (note this
also resets the active profile's remaps and the Shift layer); use the Start / pause mode control on the other supported GameSir
controllers. The header shows a warning until the expected identity is available.

### Live input view

The main view mirrors the controller in real time: sticks, triggers, D-pad, every
face and shoulder button, the extra **L4 / R4 / M** paddles (plus Home / Share),
battery level and charging state, and the firmware version. It's the quickest way to
confirm a control works — and to watch a config change take effect as you make it.

### Profiles

The controller stores **four profiles**. The app shows the active one and lets you
switch between them (1–4); a **rumble test** button fires both motors so you can
check your vibration settings. On the G7 Pro, the pills choose which stored bank
to edit without changing the profile currently active on the controller.

### Lighting

- **Per-light colour** — set the left grip, right grip, profile, and home lights
  individually.
- **Effect presets** — Flow, Rainbow, Pulse, Alarm, Standoff — one click each, with
  **brightness** and **speed** sliders.
- **Power settings** — audio-reactive lighting, pick-up-to-wake, and the sleep
  timeout.
- **Keyframe editor** — build your own animation: add up to **8 keyframes**, set each
  one's colours, randomize, and **play / pause** (Pause holds the frame you're
  viewing). Your exact keyframes are remembered per slot, so switching profiles and
  back restores them precisely.

Lighting edits are staged in the pending bar like every other setting, and reach the
controller when you **Save**; the render previews them in the meantime. The preset
that's on the controller is highlighted. Choosing a **lighting profile** (1–4),
Play / Pause, and the confirmed **Restore default lighting** act straight away.
Lighting is shared across the hardware profiles, so switching hardware profile keeps
staged lighting edits.

On some Cyclone 2 units the Home and Profile lights are wired the other way round, so
the Home colour lights the small Profile light and the other way about. If yours does
that, switch on **Swap** under the light names on the Lights page; Deadband remembers it.

### Config editor

Tune how the sticks and triggers behave, per profile:

- **Sticks** — deadzone min/max, anti-deadzone, trajectory, and a **response curve**
  (presets **or** a draggable custom curve), for both sticks. On the G7 Pro 8K PC,
  **Stick resolution (both sticks)** selects 8–12 bits for both sticks in the current profile.
- **Triggers** — deadzones, a **hair-trigger** point, and a response curve.
- **Vibration** — left / right motor strength (on controllers that have motors).
- **Motion** — the gyro's activation, output, deadzones and curve (on controllers
  with a gyro).
- **Poll rate** — the dropdown at the end of the tab row. It belongs to the
  profile, like everything above.

Edits read the selected profile's current values and are staged in the pending bar.
Choose **Apply** to persist the batch to the controller. (Macros are the one
exception: they're saved to the controller as you edit them.) Take a **backup** first if
you're experimenting (see below).

### Button remap

Remap any input to another: pick a source button and a target, or clear a remap to
restore the default. Remaps are part of the profile, so a backup captures them.

**Key combos** (Cyclone 2, G7 Pro 8K PC, Tarantula Pro 8K): on the Keyboard or
Numpad page of the picker, switch on up to two of **Hold with: Ctrl / Shift / Alt /
Win**, then pick the key, for example Win + Left. The button then sends the whole
combo. Combos set in GameSir's app show up the same way.

### Continuous Trigger (Cyclone 2)

Under **Rebinds**, select any remappable source, choose a controller, keyboard
or mouse output, enable **Continuous Trigger → Tap to hold / release**, then
**Save**. The setting belongs to the onboard profile: the intended behavior
is first tap to hold and second tap to release after the app closes. Turbo is
separate; disable a paddle macro before using its normal mapping.

It's been tested on a Cyclone 2. Behaviour after a reconnect or power cycle
hasn't been checked yet. Save creates a recovery snapshot and verifies the
changed registers. See [the format and verification notes](docs/CONTINUOUS-TRIGGER.md).

### Backup / Restore

**Backup / Restore → Export** snapshots **all four profiles + device settings** to a JSON
file (default name `deadband_<model>_<timestamp>.json`). To restore, pick that file — an
inline **"Write loaded backup to controller"** button appears; it writes every block
back, reads it back to confirm, re-sends anything that didn't take, and reports a
clear pass/fail. The G7 Pro backup is semantic: it contains only the settings the
app understands, including its dock settings and sleep timer, and can address all four banks
directly. Think of this as your undo button: snapshot before experimenting,
restore to return.

### Mouse-mode toggle

This is about your *controller* driving the desktop cursor; it has nothing to do
with the G502 X mouse below. On KDE Plasma the sticks can end up moving the
pointer — that's a KWin feature, not the controller. The app's **Stop mouse mode** toggle suppresses it on
demand; the cleaner permanent fix is a KDE setting. Both are in
[Troubleshooting](#troubleshooting--recovery).

### Appearance

**Settings → Look** holds the look of the app: a theme preset or your own
colours (which you can export and import as a file), a background pattern, image or
video, and a **controller picture**.

**Patterns** are drawn by Deadband itself, so you can recolour them. Pick one, then
change its four colours with the same colour pickers the theme uses, or press
**Match theme** to take them from your theme. **Shuffle** gives you another
variation of the same pattern, **Size** zooms it and **Dim** darkens it so the
pages stay easy to read. Every pattern remembers its own changes until you press
**Reset pattern**. An exported theme includes the pattern you're using. Choosing
an image or video replaces the pattern; **None** brings the image back. Patterns
need graphics acceleration, and Deadband tells you if it isn't available.

The controller picture swaps the drawn controller for an image of your own, say
your controller's actual design. Deadband stretches it over the controller's
outline and keeps drawing the buttons on top, so everything still lights up and
remaps as usual. **Save template…** gives you that outline as a large PNG, with
every button where Deadband will draw it; paint over it and choose the result.
Each controller model keeps its own picture, and it stays on your computer. If
the file is moved or deleted, Deadband goes back to its own drawing.

### Startup and tray

Two switches under **Settings → General → Startup and tray**, both off unless
you turn them on:

- **Start Deadband when I log in** adds a standard autostart entry
  (`~/.config/autostart/deadband.desktop`) that starts Deadband in the system
  tray, without opening the window. Turning it off removes the entry.
- **Keep running in the tray when I close the window** makes the close button
  hide the window instead of quitting. Click the tray icon to bring it back, or
  use its menu to quit.

While the window is hidden, a controller you were configuring (G7 Pro, G7 SE,
Kaleid) is handed back to games. Both need a desktop that shows tray icons; on
GNOME that takes the AppIndicator extension. You can also start Deadband in the
tray yourself with `deadband --tray`.

### Game profiles

The gamepad button in the top bar, next to ⚙, opens **Game profiles** (Linux).
Turn it on, press **Add a game** and pick one from your Steam library (Proton
games included) or from the programs running right now; you can also type a
program name, like `eldenring.exe`. Then choose the **Controller** and **Mouse**
profile that game should use, or **Don't change**.

While that game runs, Deadband switches each device to its profile, and switches
it back to the one it was on when the game closes. **When no game is running**,
at the top of the panel, can pick a fixed profile to go to instead (**Back to
previous** keeps the old one). If you change profiles by hand during the game,
Deadband leaves your choice alone. A device you turn on after the
game started is switched as it connects. Deadband recognises a game by its
running processes, checked every 3 seconds, so switching to another window
doesn't change anything.

- Deadband has to be running, in the window or the tray. Turn on **Keep running
  in the tray** under [Startup and tray](#startup-and-tray).
- Only the profile switch is sent; the profiles themselves aren't changed.
- The controller has to be one that can switch profiles from the computer
  (Cyclone 2, G7 Pro 8K PC, Tarantula 8K). The G7 Pro and G7 SE switch profiles
  only with their own button, so game profiles leave them alone.

## The mouse (G502 X)

Pick the **G502 X** from the device selector in the header and the app switches to
its three pages: **Buttons**, **DPI** and **Macros**. Everything on them edits the
mouse's own onboard memory, so settings live on the mouse and follow it to another
machine — nothing runs in the background to maintain them.

Edits stage into a pending bar rather than applying as you click. Nothing reaches
the mouse until you press **Apply**, which writes once and reads the result back to
confirm it. A backup of the profile being written is saved first, every time.

### First-time setup

A G502 X that has never been set up by Logitech G HUB is still running its two
**factory profiles**, which live in read-only memory and can't be edited. In that
case the mouse pages show **Set up editable profiles (one-time)** instead of their
settings. It copies the factory profiles into editable slots, the same thing G HUB
does the first time it sees the mouse, so your current settings carry over
unchanged. A backup is saved first, every copy is read back to confirm it, and the
profile list is written last, so if anything goes wrong the mouse keeps running its
factory profiles as before.

If a slot already holds data Deadband doesn't recognise, setup leaves it alone and
changes nothing.

### Mouse profiles

The mouse stores **five profiles**, shown as pills in the header. Two different
things are marked, because they're often not the same profile:

- **Filled pill** — the profile you're editing.
- **Dot** — the profile the mouse is actually running.

**Single-click** a pill to edit that profile. This costs no device write, so you can
edit a profile you aren't currently using; the app just reads it, which takes a
moment and shows a "Reading profile…" toast. **Double-click** to switch the mouse to
it. Switching is refused while you have unsaved edits staged, since those were built
against a different profile.

**✎ Rename** renames the selected profile in place — up to 24 characters, stored on
the mouse. **↺ Reset profile** restores it to the copy the mouse shipped with, kept
in the mouse's own ROM. That's a real factory restore rather than defaults invented
by the app. It's around a hundred reads and writes, so it takes a few seconds with
the controls disabled while it runs.

### Back up the whole mouse

**⚙ Settings → Devices → Mouse backup (G502 X)** saves everything to one JSON file you
choose: all five profiles with their names, buttons on both layers, DPI stages and
polling rate, every macro, the Toggle macros Deadband plays, and which profile is
active. Edits you haven't applied yet aren't part of it.

**Restore from file…** makes the mouse match that file, replacing what's on it.
The file is checked first, and one that's damaged, edited or from a mouse with a
different memory layout is refused before anything is written. The mouse's current
setup is saved to the `mouse-backups` folder, every write is read back, and if one
fails the previous settings are put back.

### Buttons

Pick a button on the left, assign it on the right. Targets are the mouse buttons
(M1–M5), a keyboard key or combination, the DPI controls (up, down, cycle, and
**Sniper**, the hold-to-drop-DPI button), **Stop macros** (ends a macro set to
play until stopped), or **Disabled**.

**G-Shift** is a second layer: hold a button assigned as the G-Shift trigger and
every other button uses its G-Shift binding instead. Switch between **Default** and
**G-Shift** above the mouse diagram to edit each layer, and assign the trigger
itself like any other target.

### DPI

Five DPI stages, each adjustable with **−** / **+**. Two of them are special:

- **Active** — the stage the mouse boots into.
- **Sniper** — the stage the Sniper button drops to while held.

**Report rate** sets the polling rate in Hz. The page's own note explains how the
DPI buttons behave.

### Macros

Assign a multi-step macro to any button. Build one with **+ Add event**, or press
**⏺ Record** and type — the recorder captures your real keystrokes and their timing.

Each step is a key, a mouse click, a scroll, a media key, or a block of text, with
its own **hold** and **delay** timings. **Speed** scales every timing on playback,
which is useful because the mouse's macro engine spends a little time per step, so a
recorded macro plays back slightly slower than you typed it.

**Playback** sets how the macro runs:

- **Once** — one run per press.
- **While held** — repeats until you let go of the button.
- **Until stopped** — repeats after one press until you press a button set to
  **Stop macros**. Pick that button under **Stop with**; it's saved together with
  the macro. Turning the mouse off stops it too.
- **Toggle** — one press starts it, the next press of the same button stops it.

The first three are stored on the mouse, so they work with Deadband closed and on
any computer. **Toggle** can't be: the mouse can't stop a repeating macro from the
button that started it (Logitech's software also runs its toggle on the PC). So
for Toggle the button sends a key nothing uses (F24, then F23, down to F13), and
Deadband watches for it and plays the macro through a virtual keyboard. That means:

- it only works while Deadband is running. Settings → General → Startup and tray can keep
  it in the tray and start it at login. With Deadband closed, the button does
  nothing.
- it doesn't use one of the mouse's 10 macro slots, and up to 12 buttons across
  all profiles can have one.
- some games' anti-cheat dislikes input generated by software, so check before
  using it in competitive games.
- it needs read access to the mouse's input and to `/dev/uinput`. Deadband's mouse
  udev rule grants both (Steam, KDE Connect and Solaar grant `/dev/uinput` too); the
  Playback card warns you if either is missing.

Macros live in the mouse's flash, which has room for **10** of them. Flash can't be
rewritten in place, so changing a button's macro writes a new slot and strands the
old one — an Apply sweeps those automatically, so editing costs no net slots.
**♻ Free unused slots** does the same sweep by hand, and only ever blanks slots that
nothing points at, so it can't remove a macro a button still uses.

## Troubleshooting & recovery

Most problems are one of three things: the controller isn't in Xbox mode, the
udev rule isn't applying, or the compositor grabbed the sticks. Start here.

### The app can't see the controller ("not connected" / empty input)

- **Is it in Xbox / XInput mode?** A G7 Pro at `3537:100a` transitions
  automatically. For `3537:1022`, hold **SHARE + MENU (☰)** together — note this also resets the active profile's remaps and the Shift layer, to expose
  wired `3537:109b` or dongle `3537:109c`. Use the Start / pause mode control for
  the other supported GameSir controllers. The header shows the appropriate warning.
- **Is the udev rule installed and applied?** From the repo directory:
  ```sh
  sudo cp 70-gamesir.rules /etc/udev/rules.d/
  sudo udevadm control --reload-rules && sudo udevadm trigger
  ```
  Unplug and replug the controller, then confirm its node has a `user:<you>:rw-`
  ACL. G7 Pro configuration uses `/dev/bus/usb/BBB/DDD`; other models use
  `/dev/hidrawN`.
- **Filename-ordering gotcha.** The rule must sort *before* `73-seat-late.rules`
  (the rule that actually applies the `uaccess` ACL). The shipped `70-` prefix is
  correct — don't renumber it to `73`+, or the ACL is silently never granted.
- **Headless / no local seat?** `uaccess` only grants to a logged-in *local*
  desktop seat. On a remote box, swap it for a group rule
  (`MODE="0660", GROUP="input"`) and add yourself to that group.
- **Using USBGuard?** Each USB identity needs its own allow rule, so a controller
  can seem to vanish when it changes mode. Allow every ID it uses.
- **Last resort:** run with `sudo` (root owns the nodes by default) — but then
  backups default to `/root/`, so prefer the udev rule.

### The "not in Xbox mode" warning won't clear

The controller is using an identity where its supported configuration protocol is
unavailable. On a G7 Pro, Deadband automatically handles `3537:100a`; for
`3537:1022`, hold **SHARE + MENU (☰)** together — note this also resets the active profile's remaps and the Shift layer, to reach wired `3537:109b` or
dongle `3537:109c`. On the other controllers, use the Start / pause mode control.

### The controller drops out of XInput mode as soon as it connects

Some controllers fail Linux's very first setup request in XInput mode and fall
back to another mode within a second. In `dmesg` it reads
`can't set config #1, error -71` (on the G7 Pro 8K receiver, `error -110`; on
the G7 Pro Shadow Ember, `can't read configurations, error -110`), then
the controller reappears under a different ID. Known so far:

| Controller | XInput ID that fails | Falls back to |
| --- | --- | --- |
| G7 Pro 8K PC, newer plain black units (wired) | `3537:1034` | `3537:10b8` |
| G7 Pro 8K PC, newer plain black units (receiver) | `3537:1035` | `3537:10b8` |
| G7 SE, firmware 6.64 | `3537:10a0` | `3537:1082` |
| G7 Pro Shadow Ember, pad firmware 2.55 (wired) | `3537:109b` | `3537:1022` |

A kernel setting fixes it by making that first request the way Windows does. To
try it until the next reboot:

```sh
echo '3537:1034:r' | sudo tee /sys/module/usbcore/parameters/quirks
```

then unplug the controller, plug it back in and switch it to XInput (on the G7 Pro
8K: hold **View + Menu**; it may need this again after each reconnect). Use the ID
from the table for your controller; for several, separate them with commas
(`3537:1034:r,3537:10a0:r`).

Writing this file **replaces** the whole list. If
`cat /sys/module/usbcore/parameters/quirks` already shows entries (for example
from `usbcore.quirks=` on your kernel command line), keep them and add yours at
the end, separated by a comma.

To keep it, add `usbcore.quirks=3537:1034:r` to your kernel command line (or
append `,3537:1034:r` to an existing `usbcore.quirks=` entry, since only one is used). Where
that lives depends on your bootloader: for GRUB it's `GRUB_CMDLINE_LINUX_DEFAULT`
in `/etc/default/grub` (then `sudo grub-mkconfig -o /boot/grub/grub.cfg`), for
systemd-boot the `options` line in your entry under `/boot/loader/entries/`. Your
distribution's documentation on kernel parameters covers the rest.

### Volume and media keys do nothing (Cyclone 2, G7 Pro)

The Cyclone 2 and the G7 Pro send media keys, but they describe them to Linux in a
way the kernel can't read, so the keys are dropped. `deadband --doctor` says so if
yours is affected. The G7 Pro 8K PC and Tarantula Pro 8K aren't affected.

A small fix corrects that description every time the controller connects. It needs
`udev-hid-bpf`, from your distro's packages:

```sh
sudo pacman -S udev-hid-bpf
sudo udev-hid-bpf install /usr/share/deadband/hid-bpf/0010-GameSir__Cyclone-2.bpf.o
```

From a git clone, the file is in `packaging/hid-bpf/` instead. With the AppImage,
download `0010-GameSir__Cyclone-2.bpf.o` from the
[release page](https://github.com/broroeror/deadband/releases/latest)
and point the install command at it. Unplug the
controller and plug it back in, and the keys work from then on, including after a
reboot. Bind them from the **Numpad** tab of the key picker. Only the description
changes: nothing is written to the controller.

The install prints the two files it added, and removing those undoes it.

### Settings don't stick, or a restore reports unconfirmed blocks

The controller **silently drops a command sent right after another**, so a naïve
write can lose a block. The app writes **write-verify-retry** — it reads every
block back and re-sends whatever didn't take, over a few passes, then reports
pass/fail. If a restore says some blocks are unconfirmed:

- Run **Restore** again; a second pass almost always lands the dropped block.
- A profile only accepts writes while it's the active one, so Restore switches to
  each profile in turn (and back to yours at the end), confirming every switch.
  If it says the controller **didn't switch to profile N**, nothing was written to
  that profile: select it on the controller yourself, then click Restore again.
- **Charging on its dock?** A G7 Pro 8K PC may refuse Apply there with "no register
  reply". Take it off the dock and try again (#57).
- Still failing on the same blocks? Unplug and replug the controller (or the
  dongle) and try once more; if it persists, open an issue with the diagnostics
  report.

### Moving the sticks drives the desktop cursor

That's not the controller emulating a mouse — on Plasma 6.7 it's **KWin's Game
Controller plugin** reading the joystick evdev node directly. Fixes, best first:

- **Disable the plugin** (permanent; games are unaffected because they read evdev
  directly):
  ```sh
  kwriteconfig6 --file kwinrc --group Plugins --key gamecontrollerEnabled false
  qdbus6 org.kde.KWin /KWin reconfigure   # or just log out/in
  ```
  There's also a **System Settings → Game Controller** toggle.
- **In-app "Stop mouse mode" toggle** — a desktop-agnostic fallback that takes an
  exclusive grab on the joystick node. While it's on, evdev games (Steam/SDL)
  won't see the pad either, so prefer the plugin toggle on KDE.

### Games lag more and more at poll rates above 1000 Hz (Proton)

Some pads can report up to 8000 times a second: the G7 Pro 8K PC and the
Tarantula Pro 8K. Native Linux games handle that fine. Games running through
**Proton or Wine** can fall further and further behind while the sticks move:
first a fraction of a second, then several seconds, as if replaying old input.

It isn't the controller or Linux. Wine's controller driver passes every report
on one at a time, through a queue with no limit, and nothing drops the old ones.
Next to a running game it can't keep up with a fast pad, so the queue grows. We
measured it in a Proton game (#21): at 8000 Hz with a stick moving, the delay
grew from 0.35 s to 12 s within 25 seconds. At 1000 Hz it stayed around 1 ms.
Sticks at rest barely add anything, because Linux only passes on changes, so
it's worst with zero deadzone or a stick that never settles.

- **For Proton and Wine games, use 1000 Hz or lower.** Set it in the **Poll
  rate** menu, then Save. Higher rates are fine for native games.
- There's no Proton setting that avoids it today: turning off Wine's SDL input
  makes the game lose the controller instead.
- Proton tracks it in
  [ValveSoftware/Proton#4571](https://github.com/ValveSoftware/Proton/issues/4571);
  follow it there for a fix.

### Backups ended up in /root

You ran the app under `sudo`, where `~` resolves to `/root`. Install the udev rule
and run without `sudo` (see [Running](README.md#running)); backups then default to
your home directory.

### Recovery — back to a known-good state

- **Restore a backup.** If you exported one before experimenting (the app makes it
  one click), **Backup / Restore → Restore** writes it back and verifies it. This
  is the fastest undo.
- **Factory defaults.** The **↺ Reset profile** button in the header (beside the
  profile pills) restores the selected profile for a recognized controller with a
  captured factory image, and the controller has its own hardware reset. The
  mouse has the same button, restoring from the copy the mouse itself shipped
  with. Config and lighting are ordinary settings — nothing the app
  changes is permanent.
- **Restart the app.** State is re-read live on connect, so a confused UI usually
  clears on relaunch or a controller replug.

## FAQ

**Will this brick my controller?**
Everyday use changes controller **settings** (config + lighting) — ordinary,
reversible register writes, not firmware. Take a backup first (**Backup / Restore →
Export**) and you can always undo. Nothing in normal use touches the bootloader.

**Does it phone home? Do I need an account?**
No. It's all local USB — no network, no telemetry, no account. Even the firmware
*version* is read straight from the USB descriptor, not fetched online.

**Will it work with my other GameSir controller?**
Only the **Cyclone 2** and **G7 Pro** have been tested; anything else is
unsupported and untested. The app **refuses state-changing writes to a device it
can't positively recognize**, so an unknown model reads but won't be written.

**Do I need `sudo`?**
No — install the udev rule once and your user gets access. `sudo` is only a
fallback, and under it backups land in `/root/`. See [Running](README.md#running).

**Does it work over the 2.4 GHz wireless dongle?**
Yes for monitoring and control — the reader survives a switch from cable to dongle
and keeps going. A direct cable is the most reliable for a long batch of writes
(a big restore).

**Wayland / KDE?**
The Qt/QML app is KDE-native and runs on Wayland. The sticks-drive-the-cursor
behaviour is a KDE feature with a KDE fix, plus a desktop-agnostic fallback — see
[Troubleshooting](#troubleshooting--recovery).

**Is this official / affiliated with GameSir?**
No. It's an independent, hobby reverse-engineering project for interoperability,
not affiliated with or endorsed by GameSir; trademarks belong to their owners.

**How do I add support for another controller, or help reverse-engineer one?**
Models are defined in `controller_profile.py`; capture the official app's USB
traffic and decode it with the diagnostic scripts — all documented in
**[RESEARCH.md](docs/RESEARCH.md)** (Architecture, Methodology & tools, and the current
per-controller findings).
