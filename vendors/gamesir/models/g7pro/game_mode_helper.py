#!/usr/bin/env python3
"""Move a GameSir G7 Pro from its configuration identity to its game mode.

Opt-in, for firmware 2.55 (#88); Settings -> Controllers installs it as
/usr/local/libexec/deadband-g7-game-mode (see handoff.py). Run by udev
(71-deadband-g7-game-mode.rules) with the device's sysfs path when a G7 Pro
appears as 3537:109b (cable) or 3537:109c (dongle). It only matters when xpad
is kept off the pad (81-deadband-g7-no-xpad.rules): xpad's GIP
start-up is what normally moves the pad into its game mode, and without it
games see no controller. This script sends that same start-up (power on,
LED on, authentication done) plus SET_INTERFACE(1, 0), which is what switches
the wired identity.

It does nothing while Deadband wants a configuration session: Deadband keeps
$XDG_RUNTIME_DIR/deadband-g7-config.lock (its pid) for that.

Standard library + libusb-1.0 only (ctypes), so no Python USB package needed.
"""
import ctypes
import ctypes.util
import glob
import os
import sys
import time

INIT = ('05 20 00 01 00', '0a 20 01 03 00 01 14', '06 20 02 02 01 00')
VID = 0x3537
EP_OUT = 0x02


def deadband_configuring():
    for lock in glob.glob('/run/user/*/deadband-g7-config.lock'):
        try:
            with open(lock) as stream:
                pid = int(stream.read().strip())
        except (OSError, ValueError):
            continue
        if os.path.exists(f'/proc/{pid}'):
            return True
    return False


def load_libusb():
    for name in (ctypes.util.find_library('usb-1.0'), 'libusb-1.0.so.0', 'libusb-1.0.so'):
        if not name:
            continue
        try:
            return ctypes.CDLL(name)
        except OSError:
            pass
    sys.exit('deadband-g7-game-mode: libusb-1.0 not found')


def main():
    if len(sys.argv) != 2:
        sys.exit('usage: deadband-g7-game-mode /sys/bus/usb/devices/<port>')
    sysdir = sys.argv[1]
    # Only the GIP identity (interface 0 = ff/47) is the configuration one; the
    # Xbox 360 mode (ff/5d) is a game mode that xpad drives: leave it alone.
    sub = os.path.join(sysdir, os.path.basename(sysdir.rstrip('/')) + ':1.0',
                       'bInterfaceSubClass')
    for _ in range(25):
        if os.path.exists(sub):
            break
        time.sleep(0.02)
    try:
        with open(sub) as stream:
            if stream.read().strip() != '47':
                return
    except OSError:
        return
    if deadband_configuring():
        return
    with open(os.path.join(sysdir, 'busnum')) as stream:
        bus = int(stream.read())
    with open(os.path.join(sysdir, 'devnum')) as stream:
        addr = int(stream.read())

    lib = load_libusb()
    vp = ctypes.c_void_p
    lib.libusb_init.argtypes = [ctypes.POINTER(vp)]
    lib.libusb_exit.argtypes = [vp]
    lib.libusb_get_device_list.argtypes = [vp, ctypes.POINTER(ctypes.POINTER(vp))]
    lib.libusb_get_device_list.restype = ctypes.c_ssize_t
    lib.libusb_free_device_list.argtypes = [ctypes.POINTER(vp), ctypes.c_int]
    lib.libusb_get_bus_number.argtypes = [vp]
    lib.libusb_get_bus_number.restype = ctypes.c_uint8
    lib.libusb_get_device_address.argtypes = [vp]
    lib.libusb_get_device_address.restype = ctypes.c_uint8
    lib.libusb_open.argtypes = [vp, ctypes.POINTER(vp)]
    lib.libusb_close.argtypes = [vp]
    for fn in ('libusb_kernel_driver_active', 'libusb_detach_kernel_driver',
               'libusb_claim_interface', 'libusb_release_interface'):
        getattr(lib, fn).argtypes = [vp, ctypes.c_int]
    lib.libusb_set_interface_alt_setting.argtypes = [vp, ctypes.c_int, ctypes.c_int]
    lib.libusb_interrupt_transfer.argtypes = [
        vp, ctypes.c_ubyte, ctypes.POINTER(ctypes.c_ubyte), ctypes.c_int,
        ctypes.POINTER(ctypes.c_int), ctypes.c_uint]

    ctx = vp()
    if lib.libusb_init(ctypes.byref(ctx)) != 0:
        return
    handle = vp()
    try:
        devs = ctypes.POINTER(vp)()
        for _ in range(20):                         # the node may lag the uevent
            count = lib.libusb_get_device_list(ctx, ctypes.byref(devs))
            match = None
            for i in range(max(count, 0)):
                if (lib.libusb_get_bus_number(devs[i]) == bus
                        and lib.libusb_get_device_address(devs[i]) == addr):
                    match = devs[i]
                    break
            opened = match is not None and lib.libusb_open(match, ctypes.byref(handle)) == 0
            lib.libusb_free_device_list(devs, 1)
            if opened:
                break
            time.sleep(0.02)
        else:
            return
        if lib.libusb_kernel_driver_active(handle, 0) == 1:
            lib.libusb_detach_kernel_driver(handle, 0)
        if lib.libusb_claim_interface(handle, 0) == 0:
            for packet in INIT:
                data = bytes.fromhex(packet)
                buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
                done = ctypes.c_int()
                if lib.libusb_interrupt_transfer(handle, EP_OUT, buf, len(data),
                                                 ctypes.byref(done), 200) != 0:
                    break
                time.sleep(0.005)
            lib.libusb_release_interface(handle, 0)
        if lib.libusb_claim_interface(handle, 1) == 0:
            lib.libusb_set_interface_alt_setting(handle, 1, 0)
            lib.libusb_release_interface(handle, 1)
    finally:
        if handle:
            lib.libusb_close(handle)
        lib.libusb_exit(ctx)


if __name__ == '__main__':
    main()
