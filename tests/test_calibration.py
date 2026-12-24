"""Tests of the calibration of the cameras, with the simulated mount and cameras, whose true rotation is known."""
import time
import unittest
from unittest import mock

import numpy as np

from openpogs import calibration
from openpogs.calibration import CameraCalibration, find_spot
from openpogs.hardware.simulated import attach, default_stars
from openpogs.sim.sky import Observer
from tests.test_gui import LOCATION, PASS_TIME, SystemTestCase, wait_until


class TestFindSpot(unittest.TestCase):
    def setUp(self):
        self.image = np.random.default_rng(1).normal(100, 5, (200, 300))

    def add_star(self, x, y, peak):
        rows, columns = np.mgrid[:200, :300] + .5
        self.image += peak * np.exp(-((columns - 150 - x) ** 2 + (100 - rows - y) ** 2) / (2 * 1.5 ** 2))

    def test_brightest(self):
        self.assertIsNone(find_spot(self.image))
        self.add_star(-40.3, 25.6, 1000)
        self.add_star(60, -20, 300)
        self.image[150:152, 40] = 60000  # Hot pixels
        np.testing.assert_allclose(find_spot(self.image), (-40.3, 25.6), atol=.15)

    def test_flat_images(self):
        for value in (0, 4095):
            self.assertIsNone(find_spot(np.full((50, 50), value, dtype=np.uint16)))


class TestFit(unittest.TestCase):
    def measure(self, rotation=30, scale=2, mirrored=False, stretch=1, noise=.2):
        rng = np.random.default_rng(2)
        offsets = np.repeat(-130 * calibration._PLACES[1:], 4, axis=0) + (300, -100)
        c, s = np.cos(np.radians(rotation)), np.sin(np.radians(rotation))
        spots = offsets @ np.array([[c, -s], [s, c]]).T / scale * (-1 if mirrored else 1, stretch) + (5, 7)
        spots += rng.normal(0, noise, spots.shape)
        spots[3] += 50  # E.g. an aeroplane
        return CameraCalibration(offsets, spots)

    def test_rotation_and_scale(self):
        for rotation in (0, 30, -73.6, 118.8, 179.5):
            for mirrored in (False, True):
                with self.subTest(rotation=rotation, mirrored=mirrored):
                    result = self.measure(rotation, mirrored=mirrored)
                    result.check()
                    self.assertAlmostEqual((result.rotation - rotation + 180) % 360 - 180, 0, delta=.5)
                    self.assertAlmostEqual(result.plate_scale, 2, delta=.02)
                    self.assertEqual(result.is_mirrored, mirrored)
                    np.testing.assert_allclose(result.get_spot(result.get_offset((3, 4))), (3, 4))

    def test_bad_measurements(self):
        for values, message in (({'scale': 20}, 'hardly moved'), ({'stretch': .5}, 'did not move as the mount'),
                                ({'noise': 10}, 'did not move as the mount')):
            with self.subTest(values), self.assertRaisesRegex(AssertionError, message):
                self.measure(**values).check()


@mock.patch.multiple(calibration.Calibration, settle_time=.1, images_per_place=2, speed=1500)
class TestCalibration(SystemTestCase):
    def setUp(self):
        super().setUp()
        self.system.alignment.set_location_lat_lon(*LOCATION)
        self.system.alignment.set_alignment_enu()

    def add_devices(self, fine=True):
        self.system.add_mount(model='sim', identity='mount')
        coarse = self.system.add_coarse_camera(model='sim', identity='coarse')
        coarse.size_readout = 320, 240  # Small images are drawn faster
        coarse.true_pixel_scale, coarse.true_rotation = 4.81, 9.4
        coarse.boresight_offset = 120, -60
        if fine:
            fine = self.system.add_fine_camera(model='sim', identity='fine')
            fine.size_readout = 640, 400
            fine.true_pixel_scale, fine.true_rotation = .941, -73.6
        attach(self.system)
        for camera in (coarse, fine):
            if camera: camera.seed = 1

    def point_at_star(self, away=(.01, -.01)):
        """Make the brightest star between 35 and 65 degrees the target, and point near it."""
        stars = default_stars()
        alt = np.asarray(stars.alt_az(Observer(*LOCATION), PASS_TIME.timestamp())).reshape(-1, 2)[:, 0]
        high = np.flatnonzero((alt > 35) & (alt < 65))
        star = high[np.argmin(stars.magnitude[high])]
        self.system.target.set_target_from_ra_dec(float(stars.ra[star]), float(stars.dec[star]))
        position = self.system.get_alt_az_of_target()[0]
        self.system.mount.set_position(*(position + away))
        return position

    def assertStill(self):
        self.assertEqual(tuple(self.system.mount._segments[-1, 3:]), (0, 0))

    def test_both_cameras(self):
        self.add_devices()
        coarse, fine = self.system.coarse_camera, self.system.fine_camera
        fine.flip_x = True  # Then the image is mirrored
        self.point_at_star()
        self.system.fine_track_thread.goal_x_y = 0, 0
        result = self.system.calibrate_cameras()
        self.assertTrue(self.system.is_calibrating and self.system.is_busy)
        result.wait()
        self.assertFalse(self.system.is_busy)
        self.assertStill()
        self.assertFalse(coarse.is_running or fine.is_running)
        self.assertEqual((coarse.rotation, fine.flip_x), (0, True))  # Nothing is changed yet
        result.apply()
        self.assertAlmostEqual(coarse.rotation, 9.4, delta=.3)
        self.assertAlmostEqual(coarse.plate_scale, 4.81, delta=.03)
        self.assertAlmostEqual(fine.rotation, -73.6, delta=.1)
        self.assertAlmostEqual(fine.plate_scale, .941, delta=.003)
        self.assertEqual((coarse.flip_x, fine.flip_x), (False, False))
        c, s = np.cos(np.radians(9.4)), np.sin(np.radians(9.4))
        # The coarse camera points up and left of the fine one
        np.testing.assert_allclose(self.system.coarse_track_thread.goal_x_y,
                                   (c * 60 + s * 120, s * 60 - c * 120), atol=2)
        with self.assertRaisesRegex(AssertionError, 'have changed'):  # It would be flipped again
            result.apply()

    def test_wide_camera_needs_larger_moves(self):
        self.add_devices(fine=False)
        self.system.coarse_camera.true_pixel_scale = 20
        self.system.coarse_camera.rotate_90 = 1
        self.system.coarse_camera.flip_y = True
        self.point_at_star()
        result = self.system.calibrate_cameras()
        result.wait()
        measured = result.cameras['coarse_camera']
        self.assertGreater(measured.movement, 45)
        self.assertAlmostEqual(measured.plate_scale, 20, delta=.2)
        self.assertIsNone(result.coarse_goal)
        self.system.coarse_track_thread.goal_x_y = 10, 20
        result.apply()
        self.assertEqual((self.system.coarse_camera.flip_x, self.system.coarse_camera.flip_y), (False, False))
        self.assertAlmostEqual(self.system.coarse_camera.rotation, 99.4, delta=.5)

    def test_equatorial_mount(self):
        """The rotation is that to the axes of the mount, also in hour angle and declination."""
        self.add_devices(fine=False)
        enu = self.point_at_star()
        self.system.alignment.set_alignment_equatorial()
        axes = self.system.get_alt_az_of_target()[0]
        mount, alignment = self.system.mount, self.system.alignment
        mount.set_position(*axes)
        real = type(mount).sky_alt_az_at

        def sky(self, posix):  # The simulated camera needs altitude and azimuth
            return np.array([alignment.get_enu_altaz_from_mnt_altaz(p) for p in real(self, posix)])
        with mock.patch.object(type(mount), 'sky_alt_az_at', sky):
            self.assertAlmostEqual(mount.sky_alt_az_at([PASS_TIME.timestamp() + 60])[0, 0], enu[0], delta=1)
            result = self.system.calibrate_cameras()
            result.wait()
        # Direction of the declination axis on the sky, from the same conversion
        up = np.array([alignment.get_enu_altaz_from_mnt_altaz(axes + (d, 0)) for d in (0, .01)])
        change = (up[1] - up[0] + 180) % 360 - 180
        tilt = np.degrees(np.arctan2(change[1] * np.cos(np.radians(up[0, 0])), change[0]))
        rotation = result.cameras['coarse_camera'].rotation
        self.assertAlmostEqual((rotation - 9.4 + tilt + 180) % 360 - 180, 0, delta=.7)
        self.assertAlmostEqual(result.cameras['coarse_camera'].plate_scale, 4.81, delta=.05)

    def test_star_only_in_one_camera(self):
        self.add_devices()
        self.system.fine_camera.boresight_offset = 3000, 0
        self.system.fine_camera.stars = default_stars().__class__(np.array([0.]), np.array([-89.]), np.array([1.]))
        self.point_at_star()
        result = self.system.calibrate_cameras()
        result.wait()
        self.assertEqual(list(result.cameras), ['coarse_camera'])
        self.assertIn('no star', result.problems['fine_camera'])
        self.assertIsNone(result.coarse_goal)

    def test_no_star(self):
        self.add_devices(fine=False)
        self.system.coarse_camera.sky_brightness = 2
        self.point_at_star()
        result = self.system.calibrate_cameras()
        with self.assertRaisesRegex(AssertionError, 'Coarse camera: no star'):
            result.wait()
        self.assertStill()
        with self.assertRaisesRegex(AssertionError, 'no result'):
            result.apply()

    def test_star_is_lost(self):
        self.add_devices(fine=False)
        self.point_at_star()
        result = self.system.calibrate_cameras()
        self.assertTrue(wait_until(lambda: 'place 2' in result.progress, 20))
        self.system.coarse_camera.sky_brightness = 2  # Clouds
        with self.assertRaisesRegex(AssertionError, 'star was lost'):
            result.wait()
        self.assertStill()

    def test_stop(self):
        self.add_devices(fine=False)
        for stop in (self.system.stop, self.system.deinitialize):
            self.point_at_star()
            result = self.system.calibrate_cameras()
            self.assertTrue(wait_until(lambda: 'place' in result.progress, 20))
            t0 = time.monotonic()
            stop()
            self.assertLess(time.monotonic() - t0, 3)
            self.assertEqual((str(result.error), result.is_running), ('Stopped', False))
            self.assertStill()

    def test_target_is_changed(self):
        self.add_devices(fine=False)
        self.point_at_star()
        result = self.system.calibrate_cameras()
        self.assertTrue(wait_until(lambda: 'place' in result.progress, 20))
        before = np.array(self.system.mount.get_alt_az())
        self.system.target.set_target_from_ra_dec(0, 0)
        with self.assertRaisesRegex(AssertionError, 'target was changed'):
            result.wait()
        self.assertStill()
        np.testing.assert_allclose(self.system.mount.get_alt_az(), before, atol=.2)

    def test_mount_fails(self):
        self.add_devices(fine=False)
        self.point_at_star()
        result = self.system.calibrate_cameras()
        self.assertTrue(wait_until(lambda: 'place' in result.progress, 20))
        with mock.patch.object(self.system.mount, '_get_alt_az', side_effect=AssertionError('No answer')):
            with self.assertRaisesRegex(AssertionError, 'No answer'):
                result.wait()
        self.assertStill()

    def test_limits(self):
        self.add_devices(fine=False)
        alt, azi = self.point_at_star()
        for name, limit in (('alt_limit', (None, alt + .012)), ('azi_limit', (azi - .012, None))):
            with self.subTest(name), mock.patch.object(self.system.mount, '_' + name, limit):
                with self.assertRaisesRegex(AssertionError, 'limit of the mount'):
                    self.system.calibrate_cameras().wait()
        self.system.mount.max_rate = .001
        with self.assertRaisesRegex(AssertionError, 'maximum rate'):
            self.system.calibrate_cameras().wait()
        self.assertStill()

    def test_what_is_needed(self):
        def check(message):
            with self.assertRaisesRegex(AssertionError, message):
                self.system.calibrate_cameras()
        check('Connect the mount')
        self.system.add_mount(model='sim', identity='mount')
        check('Connect a camera')
        self.system.add_coarse_camera(model='sim', identity='coarse')
        check('Set the star')
        self.set_target()
        check('can not be a satellite')
        self.point_at_star((8, 0))
        check('does not point at the target')
        self.system.alignment.clear_alignment()
        check('Align the mount')


if __name__ == '__main__':
    unittest.main()
