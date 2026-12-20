"""Tests of the Celestron NexStar driver against a simulated hand controller (tests/fake_nexstar.py)."""

import unittest
from unittest import mock
import logging

from openpogs import Mount
from openpogs.hardware.celestron import CelestronMount
from .fake_nexstar import FakeNexStar, fake_comports

logging.disable(logging.INFO)  # Keep test output readable


class TestCelestron(unittest.TestCase):
    def setUp(self):
        FakeNexStar.reset(alt=10.0, azi=20.0)
        patches = [mock.patch('serial.Serial', FakeNexStar),
                   mock.patch('serial.tools.list_ports.comports', fake_comports)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.m = Mount(model='celestron', identity=0)
        self.addCleanup(lambda: self.m.is_init and self.m.deinitialize())

    def test_connect(self):
        self.assertIsInstance(self.m, CelestronMount)
        self.assertEqual(self.m.identity, '/dev/ttyFAKE0')
        self.assertEqual(FakeNexStar.tracking, 0)  # Sidereal tracking switched off
        alt, azi = self.m.state_cache['alt'], self.m.state_cache['azi']
        self.assertAlmostEqual(alt, 10.0, places=5)
        self.assertAlmostEqual(azi, 20.0, places=5)

    def test_unknown_port(self):
        with self.assertRaises(AssertionError):
            Mount(model='celestron', identity='/dev/ttyNONE')
        with self.assertRaises(AssertionError):
            Mount(model='celestron', identity=3)

    def test_rate_command_bytes(self):
        FakeNexStar.written = bytearray()
        self.m.set_rate_alt_az(1.25, -2.5)
        # 1.25 deg/s = 18000 quarter-arcsec/s = 0x4650 positive (6) on device 17 (altitude)
        # 2.5 deg/s = 36000 = 0x8CA0 negative (7) on device 16 (azimuth)
        self.assertEqual(bytes(FakeNexStar.written),
                         bytes([80, 3, 17, 6, 0x46, 0x50, 0, 0, 80, 3, 16, 7, 0x8C, 0xA0, 0, 0]))

    def test_rate_limit_is_16_bit_protocol_limit(self):
        self.assertAlmostEqual(self.m.rate_limit[0], 65535 / 14400)
        self.m.max_rate = self.m.rate_limit
        FakeNexStar.written = bytearray()
        self.m.set_rate_alt_az(self.m.rate_limit[0], 0)
        self.assertEqual(bytes(FakeNexStar.written[:8]), bytes([80, 3, 17, 6, 0xFF, 0xFF, 0, 0]))

    def test_rate_controlled_move(self):
        self.m.move_to_alt_az(15, -5)
        alt, azi = self.m.get_alt_az()
        self.assertAlmostEqual(alt, 15, places=2)
        self.assertAlmostEqual(azi, -5, places=2)
        self.assertEqual(FakeNexStar.rate, {17: 0.0, 16: 0.0})

    def test_goto_with_mount_controller(self):
        self.m.zero_altitude = 5
        self.m.move_to_alt_az(30, -40, rate_control=False)
        self.assertIn(b'bE38E3800,11C71C00', FakeNexStar.written)
        alt, azi = self.m.get_alt_az()
        self.assertAlmostEqual(alt, 30, places=4)
        self.assertAlmostEqual(azi, -40, places=4)

    def test_communication_failure(self):
        self.m._cel_serial_port.read = lambda size=1: b''
        with self.assertRaisesRegex(AssertionError, 'Failed communicating'):
            self.m.get_alt_az()


if __name__ == '__main__':
    unittest.main()
