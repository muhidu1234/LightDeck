"""Keeping the lights in sync: noticing that the PC slept, and asking OpenRGB to detect the lights again.

After sleep a device often falls back to its own built-in lighting, or OpenRGB's connection to it is dead,
while OpenRGB still says everything is fine (it only remembers what it sent: LEDs can't be read back).
So after every wake-up LightDeck puts everything back by itself (see Engine._do_resync)."""
import ctypes
import socket
import struct
import time


def slept_seconds():
    """How long this PC has been asleep in total since Windows started (time with minus time without sleep)."""
    try:
        k32 = ctypes.windll.kernel32
        k32.GetTickCount64.restype = ctypes.c_ulonglong
        awake = ctypes.c_ulonglong()
        if not k32.QueryUnbiasedInterruptTime(ctypes.byref(awake)):      # doesn't count sleep (100 ns steps)
            return 0.0
        return k32.GetTickCount64() / 1000.0 - awake.value / 1e7         # GetTickCount64 does count it
    except (AttributeError, OSError):
        return 0.0


# OpenRGB network messages the openrgb library doesn't know
_SET_PROTOCOL, _SET_NAME, _LIST_UPDATED = 40, 50, 100
_DETECT_STARTED, _DETECT_PROGRESS, _DETECT_DONE, _RESCAN = 101, 102, 103, 140


def rescan_openrgb(host, port, timeout=25.0, stop=None):
    """Ask OpenRGB to detect its devices again: it closes and reopens every one of them, which brings back
    devices that stopped listening after sleep (no restart, no admin prompt). Own short connection, so nothing
    else is disturbed. Returns True when detection finished, False if OpenRGB doesn't react to it."""
    try:
        with socket.create_connection((host, port), timeout=3) as s:
            def send(kind, data=b""):
                s.sendall(b"ORGB" + struct.pack("<III", 0, kind, len(data)) + data)

            buf = b""
            send(_SET_PROTOCOL, struct.pack("<I", 6))
            send(_SET_NAME, b"LightDeck re-sync\0")
            send(_RESCAN)
            s.settimeout(0.5)
            begin = last = time.monotonic()
            started = False
            while time.monotonic() - begin < timeout and not (stop is not None and stop.is_set()):
                try:
                    data = s.recv(65536)
                    if not data:
                        return False
                    buf += data
                except socket.timeout:
                    quiet = time.monotonic() - last
                    if (not started and quiet > 3) or (started and quiet > 12):
                        return started             # no reaction at all / finished without saying so
                    continue
                while len(buf) >= 16:
                    kind, size = struct.unpack("<II", buf[8:16])
                    if buf[:4] != b"ORGB":
                        return started
                    if len(buf) < 16 + size:
                        break
                    buf = buf[16 + size:]
                    if kind in (_DETECT_STARTED, _DETECT_PROGRESS, _LIST_UPDATED):
                        started, last = True, time.monotonic()
                    elif kind == _DETECT_DONE:
                        return True
            return started
    except OSError:
        return False
