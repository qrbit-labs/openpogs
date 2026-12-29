"""Tests of the common Mount and Camera interfaces (openpogs.hardware.base) using in-memory drivers."""

import unittest
from datetime import timezone
from threading import Thread, Event
from time import sleep, monotonic
import logging
from unittest import mock

import numpy as np

from openpogs import Mount, Camera

logging.disable(logging.INFO)  # Keep test output readable


class MemoryMount(Mount, model='test_memory_mount'):
    """Mount whose axes integrate the commanded rates in (sped up) time."""
    _rate_limit = (6.0, 3.0)
    time_scale = 20.0

    def _check_identity(self, identity):
        assert identity == 'ok', 'Device not found'
        return identity

    def _connect(self):
        self.pos = np.array([0.0, 0.0])
        self.rate = np.array([0.0, 0.0])
        self.rate_log = []
        self._t = monotonic()

    def _disconnect(self):
        pass

    def _advance(self):
        t = monotonic()
        self.pos += self.rate * (t - self._t) * self.time_scale
        self._t = t

    def _get_alt_az(self):
        self._advance()
        return tuple(self.pos)

    def _set_rate_alt_az(self, alt, azi):
        self._advance()
        self.rate = np.array([alt, azi])
        self.rate_log.append((alt, azi))


class MemoryCamera(Camera, model='test_memory_camera'):
    """Camera producing numbered 4x6 frames from a thread."""
    _driver_properties = ('exposure_time',)

    def _check_identity(self, identity):
        return str(identity)

    def _connect(self):
        self._running = False
        self._exposure = 10.0
        self._thread = None

    def _disconnect(self):
        pass

    @property
    def exposure_time(self):
        return self._exposure
    @exposure_time.setter
    def exposure_time(self, ms):
        self._exposure = float(ms)

    @property
    def frame_rate(self):
        return 1000 / self._exposure

    @property
    def size_max(self):
        return (6, 4)

    @property
    def size_readout(self):
        return (6, 4)

    @property
    def binning(self):
        return 2

    @property
    def is_running(self):
        return self.is_init and self._running

    def _start(self):
        from datetime import datetime
        self._running = True
        def produce():
            n = 0
            while self._running:
                img = np.arange(24, dtype=np.uint16).reshape(4, 6) + 100 * n
                self._new_image(img, datetime.now(timezone.utc))
                n += 1
                sleep(self._exposure / 1000)
        self._thread = Thread(target=produce, daemon=True)
        self._thread.start()

    def _stop(self):
        self._running = False
        self._thread.join()


class TestDriverRegistry(unittest.TestCase):
    def test_model_selects_driver(self):
        m = Mount(model='TEST_MEMORY_MOUNT', identity='ok')
        self.assertIsInstance(m, MemoryMount)
        self.assertIsInstance(m, Mount)
        self.assertEqual(m.model, 'test_memory_mount')
        self.assertTrue(m.is_init)
        m.deinitialize()

    def test_positional_model(self):
        m = Mount('test_memory_mount', auto_init=False)
        self.assertIsInstance(m, MemoryMount)

    def test_unknown_or_missing_model(self):
        with self.assertRaisesRegex(ValueError, 'not recognised'):
            Mount(model='nope')
        with self.assertRaisesRegex(ValueError, 'must be given'):
            Camera()

    def test_supported_models(self):
        self.assertIn('celestron', Mount.supported_models())
        self.assertIn('ptgrey', Camera.supported_models())
        self.assertNotIn('ptgrey', Mount.supported_models())

    def test_incomplete_driver_can_not_be_created(self):
        class Incomplete(Mount, model='test_incomplete'):
            pass
        with self.assertRaises(TypeError):
            Mount(model='test_incomplete', auto_init=False)

    def test_bad_identity(self):
        with self.assertRaises(AssertionError):
            Mount(model='test_memory_mount', identity='missing')

    def test_auto_init_false(self):
        m = Mount(model='test_memory_mount', identity='ok', auto_init=False)
        self.assertFalse(m.is_init)
        m.initialize()
        self.assertTrue(m.is_init)
        m.deinitialize()
        self.assertFalse(m.is_init)


class TestMount(unittest.TestCase):
    def setUp(self):
        self.m = Mount(model='test_memory_mount', identity='ok')

    def tearDown(self):
        if self.m.is_init:
            self.m.deinitialize()

    def test_default_max_rate_respects_rate_limit(self):
        self.assertEqual(self.m.rate_limit, (6.0, 3.0))
        self.assertEqual(self.m.max_rate, (4.0, 3.0))

    def test_max_rate_above_rate_limit_rejected(self):
        self.m.max_rate = (5.0, 2.0)
        with self.assertRaises(ValueError):
            self.m.max_rate = 3.5
        self.assertEqual(self.m.max_rate, (5.0, 2.0))

    def test_each_axis_checked_against_its_own_max_rate(self):
        self.m.max_rate = (1.0, 3.0)
        self.m.set_rate_alt_az(0.5, 2.5)  # pypogs checked azimuth against the altitude limit
        with self.assertRaises(ValueError):
            self.m.set_rate_alt_az(1.5, 0)
        with self.assertRaises(ValueError):
            self.m.set_rate_alt_az(0, -3.5)
        self.assertEqual(self.m.state_cache['azi_rate'], 2.5)

    def test_rate_controlled_move(self):
        self.m.move_to_alt_az(10, -20)
        alt, azi = self.m.get_alt_az()
        self.assertAlmostEqual(alt, 10, places=2)
        self.assertAlmostEqual(azi, -20, places=2)
        self.assertEqual(self.m.rate_log[-1], (0.0, 0.0))
        self.assertLessEqual(max(abs(r[1]) for r in self.m.rate_log), 3.0)

    def test_non_blocking_move_and_stop(self):
        self.m.move_to_alt_az(60, 0, block=False)
        self.assertTrue(self.m.is_moving)
        self.m.stop()
        self.assertFalse(self.m.is_moving)
        self.assertEqual(self.m.rate_log[-1], (0.0, 0.0))

    def test_move_outside_limits(self):
        with self.assertRaises(AssertionError):
            self.m.move_to_alt_az(96, 0)
        self.m.alt_limit = None
        self.assertEqual(self.m.alt_limit, (None, None))

    def test_own_goto_not_supported(self):
        with self.assertRaises(NotImplementedError):
            self.m.move_to_alt_az(1, 1, rate_control=False)

    def test_angles_wrapped(self):
        self.m.pos[:] = (-5.0, 350.0)
        self.assertEqual(self.m.get_alt_az(), (-5.0, -10.0))

    def test_available_properties(self):
        self.assertEqual(self.m.available_properties, ('home_alt_az', 'max_rate', 'alt_limit', 'azi_limit'))


class TestCamera(unittest.TestCase):
    def setUp(self):
        self.c = Camera(model='test_memory_camera', identity='cam1', name='TestCam')

    def tearDown(self):
        if self.c.is_init:
            self.c.deinitialize()

    def test_callbacks_get_image_and_utc_timestamp(self):
        got = []
        done = Event()
        def callback(image, timestamp, *args, **kwargs):
            got.append((image, timestamp))
            if len(got) >= 3:
                done.set()
        self.c.add_event_callback(callback)
        self.c.start()
        self.assertTrue(done.wait(2))
        self.c.stop()
        self.c.remove_event_callback(callback)
        image, timestamp = got[0]
        self.assertEqual(image.shape, (4, 6))
        self.assertIs(timestamp.tzinfo, timezone.utc)
        self.assertLess(got[0][1], got[2][1])

    def test_failing_callback_does_not_stop_others(self):
        got = Event()
        self.c.add_event_callback(lambda image, timestamp: 1 / 0)
        self.c.add_event_callback(lambda image, timestamp: got.set())
        with self.assertLogs('openpogs.hardware.Camera', 'WARNING') as logs:
            self.c.start()
            self.assertTrue(got.wait(2))
            self.c.stop()
        self.assertIn('Failed image callback', logs.output[0])

    def test_flips_and_rotation(self):
        raw = np.arange(24, dtype=np.uint16).reshape(4, 6)
        self.c.flip_x = True
        self.c.flip_y = True
        self.c.rotate_90 = 1
        img = self.c.get_next_image()
        np.testing.assert_array_equal(img % 100, np.rot90(np.flipud(np.fliplr(raw)), 1))
        self.assertFalse(self.c.is_running)

    def test_get_new_image_while_running(self):
        self.c.start()
        img = self.c.get_new_image(timeout=2)
        self.assertEqual(img.shape, (4, 6))
        self.assertIsNotNone(self.c.get_latest_image())
        self.c.stop()
        with self.assertRaises(AssertionError):
            self.c.get_latest_image()

    def test_deinitialize_stops_acquisition(self):
        self.c.start()
        self.c.deinitialize()
        self.assertFalse(self.c.is_running)

    def test_plate_scale_includes_binning(self):
        self.c.plate_scale = 1.5
        self.assertEqual(self.c.plate_scale, 3.0)

    def test_available_properties(self):
        self.assertEqual(self.c.available_properties,
                         ('flip_x', 'flip_y', 'rotate_90', 'plate_scale', 'rotation', 'exposure_time'))


class TestFindDevices(unittest.TestCase):
    def test_can_be_connected(self):
        for base in (Mount, Camera):
            for identity in base.get_driver('sim').find_devices():
                device = base(model='sim', identity=identity)
                self.assertTrue(device.is_init)
                device.deinitialize()

    def test_serial_ports_are_not_opened(self):
        driver = Mount.get_driver('celestron')
        with mock.patch.object(driver, 'list_available_ports', 
                               return_value=[('COM4', 'b'), ('COM3', 'a'), ('/dev/ttyS0', 'n/a')]), \
                mock.patch('serial.Serial') as serial:
            self.assertEqual(driver.find_devices(), ['COM3', 'COM4'])
        serial.assert_not_called()

    def test_driver_that_can_not_search(self):
        self.assertEqual(Camera.get_driver('ptgrey').find_devices(), [])


if __name__ == '__main__':
    unittest.main()
