"""A software stand-in for a Celestron NexStar hand controller on a serial port, for tests.

FakeNexStar replaces serial.Serial. It answers the commands the celestron driver uses, records every byte written,
and moves its axes at the commanded rates (with time sped up by `time_scale`).
"""

from time import monotonic
from threading import Lock


class FakeNexStar:
    """Drop-in for serial.Serial(port, ...). All instances share the class-level state, like one physical mount."""
    ports = ('/dev/ttyFAKE0',)
    time_scale = 20.0  # Simulated seconds per real second
    written = bytearray()
    _lock = Lock()

    @classmethod
    def reset(cls, alt=0.0, azi=0.0):
        cls.written = bytearray()
        cls.alt = alt  # degrees
        cls.azi = azi
        cls.rate = {17: 0.0, 16: 0.0}  # degrees/s, device 17 altitude, 16 azimuth
        cls.goto = None
        cls.tracking = None
        cls._last = monotonic()

    def __init__(self, port, *args, **kwargs):
        if port not in self.ports:
            import serial
            raise serial.SerialException('could not open port ' + str(port))
        self._out = bytearray()
        self._pending = bytearray()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        pass

    def flush(self):
        pass

    @classmethod
    def _advance(cls):
        now = monotonic()
        dt = (now - cls._last) * cls.time_scale
        cls._last = now
        cls.alt += cls.rate[17] * dt
        cls.azi += cls.rate[16] * dt

    def write(self, data):
        with self._lock:
            type(self).written += bytes(data)
            self._pending += bytes(data)
            self._process()
        return len(data)

    def _process(self):
        cls = type(self)
        cls._advance()
        p = self._pending
        while p:
            c = chr(p[0])
            if c == 'm':  # Model: one byte + '#'
                self._out += bytes([16]) + b'#'
                del p[:1]
            elif c == 'T' and len(p) >= 2:  # Tracking mode
                cls.tracking = p[1]
                self._out += b'#'
                del p[:2]
            elif c == 'P' and len(p) >= 8:  # Passthrough: variable rate on device 16/17
                device, direction, hi, lo = p[2], p[3], p[4], p[5]
                assert p[1] == 3 and direction in (6, 7) and device in (16, 17), bytes(p[:8])
                rate = ((hi << 8) | lo) / 3600 / 4
                cls.rate[device] = rate if direction == 6 else -rate
                self._out += b'#'
                del p[:8]
            elif c == 'z':  # Precise AZM,ALT as 32-bit hex fractions of a turn
                azi = int((cls.azi % 360) / 360 * 2**32) & 0xFFFFFFFF
                alt = int((cls.alt % 360) / 360 * 2**32) & 0xFFFFFFFF
                self._out += '{:08X},{:08X}#'.format(azi, alt).encode('ascii')
                del p[:1]
            elif c == 'L':  # Goto in progress?
                self._out += b'0#'
                del p[:1]
            elif c == 'b' and len(p) >= 18:  # Precise goto AZM,ALT
                azi_hex, alt_hex = p[1:18].decode('ascii').split(',')
                cls.goto = (int(alt_hex, 16) / 2**32 * 360, int(azi_hex, 16) / 2**32 * 360)
                cls.alt, cls.azi = cls.goto
                self._out += b'#'
                del p[:18]
            elif c in 'TPb':
                break  # Wait for the rest of the command
            else:
                raise AssertionError('Unexpected command byte: ' + repr(c))

    def read(self, size=1):
        with self._lock:
            data = bytes(self._out[:size])
            del self._out[:size]
        return data


def fake_comports():
    """Stand-in for serial.tools.list_ports.comports()."""
    class Port:
        def __init__(self, device):
            self.device = device
            self.description = 'Fake NexStar'
    return [Port(p) for p in FakeNexStar.ports]
