"""Tests of the camera simulator (openpogs.sim) and the simulated mount and camera drivers."""

import logging
import time
import unittest
from datetime import datetime, timezone
from threading import Event

import numpy as np
from astropy.time import Time

import openpogs
from openpogs.hardware.simulated import SimMount, SimCamera
from openpogs.sim import render
from openpogs.sim.clock import SimClock
from openpogs.sim.sky import Observer, Satellite, StarCatalog, skyfield_time, flux_from_magnitude
from openpogs.tracking import TrackingThread
from tetra3 import get_centroids_from_image

logging.disable(logging.INFO)  # Keep test output readable

# A made-up ISS-like orbit (epoch 2026-10-17 12:00 UTC), and an observer in Athens
TLE = ('1 25544U 98067A   26290.50000000  .00010000  00000+0  18000-3 0  9990',
       '2 25544  51.6400 120.0000 0004000  90.0000 270.0000 15.50000000400000')
LOCATION = (37.98, 23.73, 100)
PASS_TIME = datetime(2026, 10, 17, 7, 35, 0, tzinfo=timezone.utc)  # 30 s before a 58 degree culmination


def still(lat, lon):
    """pointing/sources function for a fixed direction."""
    return lambda t: np.tile([lat, lon], (len(t), 1))


def centroids(image, plate_scale=1.0):
    """Spots found by tetra3 as pypogs does: (y, x), sum, area, moments, axis ratio."""
    return get_centroids_from_image(image.astype(float), sigma=3, return_moments=True, max_axis_ratio=None,
                                    min_area=3, bg_sub_mode='global_median', sigma_mode='global_root_square')


class FixedTarget:
    """Stand-in for a Satellite that stays at an offset (arcsec on the sky) from a direction."""
    def __init__(self, alt, az, d_alt, d_az, magnitude=3.0):
        self.position = np.array([alt + d_alt / 3600, az + d_az / 3600 / np.cos(np.deg2rad(alt))])
        self.magnitude, self.time_offset = magnitude, 0.0

    def alt_az(self, observer, posix):
        return np.tile(self.position, (np.atleast_1d(posix).size, 1))


class TestRender(unittest.TestCase):
    def test_position_and_flux(self):
        sensor = render.Sensor(width=200, height=100, pixel_scale=10, psf_fwhm=2.5)
        # 100" higher and 200" (on the sky) further in azimuth: 10 px up and 20 px right of the centre
        source = lambda t: still(45 + 100 / 3600, 100 + 200 / 3600 / np.cos(np.deg2rad(45)))(t)[None]
        signal, steps = render.render_signal(sensor, 0.1, still(45, 100), source, [1e5])
        rows, cols = np.mgrid[:100, :200] + 0.5
        self.assertAlmostEqual(signal.sum(), 1e4, delta=1)
        self.assertAlmostEqual((signal * cols).sum() / signal.sum(), 120, delta=0.02)
        self.assertAlmostEqual((signal * rows).sum() / signal.sum(), 40, delta=0.02)
        self.assertEqual(steps, 1)

    def test_rotation(self):
        sensor = render.Sensor(width=200, height=200, pixel_scale=10, rotation=90)
        source = lambda t: still(0, 300 / 3600)(t)[None]  # 30 px towards higher azimuth
        signal, _ = render.render_signal(sensor, 0.1, still(0, 0), source, [1e5])
        rows, cols = np.mgrid[:200, :200] + 0.5
        centroid = ((signal * cols).sum() / signal.sum(), (signal * rows).sum() / signal.sum())
        np.testing.assert_allclose(centroid, (100, 70), atol=0.02)  # Rotated 90 degrees: now 30 px up

    def test_sources_outside_or_behind(self):
        sensor = render.Sensor(width=100, height=100, pixel_scale=10)
        far = lambda t: np.stack([still(0, 2)(t), still(0, 180)(t)])  # 2 degrees away, and behind the camera
        signal, steps = render.render_signal(sensor, 0.1, still(0, 0), far, [1e5, 1e5])
        self.assertEqual(signal.sum(), 0)
        self.assertEqual(steps, 0)

    def test_streak_length(self):
        sensor = render.Sensor(width=200, height=100, pixel_scale=10, psf_fwhm=2.5)
        moving = lambda t: np.stack([np.zeros_like(t), -0.05 + 1.0 * t], axis=-1)[None]  # 1 deg/s in azimuth
        signal, steps = render.render_signal(sensor, 0.1, still(0, 0), moving, [1e5])
        profile = signal.sum(axis=0)
        above_half = np.nonzero(profile > profile.max() / 2)[0]
        self.assertEqual(above_half.size, 36)  # 360" / 10"/px
        self.assertGreaterEqual(steps, 36 / 0.25)
        self.assertAlmostEqual(signal.sum(), 1e4, delta=1)

    def test_noise_statistics(self):
        sensor = render.Sensor(width=500, height=400, read_noise=3.0, gain=2.0, bias=100)
        rng = np.random.default_rng(1)
        for level, exact in ((700, False), (700, True), (10, False), (1, False)):
            image = render.add_noise(sensor, np.zeros((400, 500)), 0.1, level, rng, exact=exact)
            electrons = (image.astype(float) - 100) * 2
            self.assertAlmostEqual(electrons.mean(), level * 0.1, delta=0.15)
            # Variance: shot noise + read noise + rounding to whole ADU (gain**2 / 12)
            self.assertAlmostEqual(electrons.var() / (level * 0.1 + 9 + 4 / 12), 1, delta=0.03)

    def test_saturation(self):
        sensor = render.Sensor(width=50, height=50, max_adu=4095, psf_fwhm=1.5)
        signal, _ = render.render_signal(sensor, 1, still(0, 0), lambda t: still(0, 0)(t)[None], [1e7])
        self.assertEqual(render.add_noise(sensor, signal, 1, 0).max(), 4095)


class TestMotionBlur(unittest.TestCase):
    """The cases in KAN-20: streaks are long enough for pypogs' shape filter (spot_max_axis_ratio 1.5)."""

    def axis_ratio(self, sensor, exposure, speed, flux=2e5):
        moving = lambda t: np.stack([np.zeros_like(t), speed / 3600 * (t - exposure / 2)], axis=-1)[None]
        signal, _ = render.render_signal(sensor, exposure, still(0, 0), moving, [flux / exposure])
        image = render.add_noise(sensor, signal, exposure, 100, np.random.default_rng(0))
        found = centroids(image)
        self.assertEqual(len(found[0]), 1)
        return found[-1][0], found[0][0]

    def test_coarse_camera_star_streaks(self):
        sensor = replace_sensor('coarse', width=200, height=200)
        ratio, _ = self.axis_ratio(sensor, 0.1, 3600)  # Stars while tracking at 1 deg/s: 8.9 px streak
        self.assertGreater(ratio, 1.5)
        ratio, _ = self.axis_ratio(sensor, 0.1, 0)  # The tracked satellite: a point
        self.assertLess(ratio, 1.2)

    def test_fine_camera_satellite_during_handover(self):
        sensor = replace_sensor('fine', width=400, height=200, psf_fwhm=np.hypot(3 / 0.6, 1.5))
        ratio, _ = self.axis_ratio(sensor, 0.05, 100)  # 100"/s error, 50 ms: 8.3 px streak
        self.assertGreater(ratio, 1.5)
        ratio, _ = self.axis_ratio(sensor, 0.05, 5)  # Locked: under 1 px
        self.assertLess(ratio, 1.2)


def replace_sensor(preset, **changes):
    from dataclasses import replace
    from openpogs.hardware.simulated import PRESETS
    return replace(PRESETS[preset]['sensor'], **changes)


class TestSky(unittest.TestCase):
    def test_time_conversion_over_leap_seconds(self):
        from skyfield.api import load
        t = datetime(2026, 10, 17, 7, 35, 12, 250000, tzinfo=timezone.utc)
        diff = (skyfield_time(t.timestamp()).tt - load.timescale(builtin=True).from_datetime(t).tt) * 86400
        self.assertAlmostEqual(diff, 0, delta=1e-4)

    def test_satellite_matches_pypogs_target(self):
        system = openpogs.System()
        system.alignment.set_location_lat_lon(*LOCATION)
        system.alignment.set_alignment_enu()
        system.target.set_target_from_tle(TLE)
        observer, satellite = Observer(*LOCATION), Satellite(TLE)
        for seconds in (0, 30, 60):
            t = PASS_TIME.timestamp() + seconds
            sim = satellite.alt_az(observer, t)[0]
            pypogs_alt_az = system.get_alt_az_of_target(Time(datetime.fromtimestamp(t, timezone.utc)))[0]
            d_alt = (sim[0] - pypogs_alt_az[0]) * 3600
            d_az = ((sim[1] - pypogs_alt_az[1] + 180) % 360 - 180) * 3600 * np.cos(np.deg2rad(sim[0]))
            self.assertLess(np.hypot(d_alt, d_az), 0.5)

    def test_satellite_time_offset(self):
        observer = Observer(*LOCATION)
        t = PASS_TIME.timestamp()
        late = Satellite(TLE, time_offset=-1.0).alt_az(observer, t)
        self.assertTrue(np.allclose(late, Satellite(TLE).alt_az(observer, t - 1.0)))

    def test_stars_match_astropy(self):
        from astropy.coordinates import SkyCoord, EarthLocation, AltAz
        import astropy.units as u
        ra, dec = [279.23473479, 101.28715533, 88.79293899], [38.78368896, -16.71611586, 7.40706399]
        catalog = StarCatalog(ra, dec, [0.0, -1.46, 0.5])
        sim = catalog.alt_az(Observer(*LOCATION), PASS_TIME.timestamp())[:, 0]
        location = EarthLocation(lat=LOCATION[0] * u.deg, lon=LOCATION[1] * u.deg, height=LOCATION[2] * u.m)
        reference = SkyCoord(ra * u.deg, dec * u.deg).transform_to(AltAz(obstime=Time(PASS_TIME),
                                                                          location=location))
        separation = SkyCoord(sim[:, 1] * u.deg, sim[:, 0] * u.deg).separation(
            SkyCoord(reference.az, reference.alt)).arcsec
        self.assertLess(separation.max(), 25)  # Annual aberration is not included

    def test_star_selection_and_round_trip(self):
        observer = Observer(*LOCATION)
        direction = observer.radec_of((60, 120), PASS_TIME.timestamp())
        np.testing.assert_allclose(observer.alt_az_of_icrs(direction[None], PASS_TIME.timestamp())[0], (60, 120))
        catalog = StarCatalog.from_tetra3()
        self.assertEqual(len(catalog), 8416)
        near = catalog.near(direction, 8)
        alt_az = catalog.alt_az(observer, PASS_TIME.timestamp(), near)[:, 0]
        distance = np.rad2deg(np.arccos(np.clip(render.unit_vectors(alt_az) @ render.unit_vectors(np.array([60,
                                                                                                         120])),
                                                -1, 1)))
        self.assertGreater(near.size, 10)
        self.assertLess(distance.max(), 8.01)

    def test_magnitudes(self):
        self.assertAlmostEqual(flux_from_magnitude(5, 1e6) / flux_from_magnitude(0, 1e6), 0.01)
        random = StarCatalog.random(1.0, seed=3)
        self.assertAlmostEqual(len(random), 41253, delta=4 * np.sqrt(41253))
        self.assertEqual(len(random + StarCatalog.random(1.0, seed=3)), 2 * len(random))


class TestSimClock(unittest.TestCase):
    def test_set_time_and_astropy(self):
        clock = SimClock()
        clock.set_time(PASS_TIME)
        self.assertLess(abs(clock.timestamp() - PASS_TIME.timestamp()), 0.5)
        with clock.patch_astropy():
            self.assertLess(abs((Time.now() - Time(PASS_TIME)).sec), 0.5)
        self.assertGreater(abs((Time.now() - Time(PASS_TIME)).sec), 1000)


class TestSimMount(unittest.TestCase):
    def setUp(self):
        self.clock = SimClock()
        self.mount = SimMount(model='sim', identity='mount', clock=self.clock, auto_init=False)
        self.mount.command_delay = 0
        self.mount.start_alt_az = (10, 20)
        self.mount.initialize()
        self.addCleanup(self.mount.deinitialize)

    def test_moves_at_commanded_rates(self):
        t0 = self.clock.timestamp()
        self.mount.set_rate_alt_az(1.0, -2.0)
        time.sleep(0.5)
        self.mount.set_rate_alt_az(0, 0)
        t1 = self.clock.timestamp()
        alt, az = self.mount.get_alt_az()
        self.assertAlmostEqual(alt - 10, 1.0 * (t1 - t0), delta=0.01)
        self.assertAlmostEqual(az - 20, -2.0 * (t1 - t0), delta=0.02)
        # The path is remembered: halfway through
        mid = self.mount.encoder_alt_az_at([(t0 + t1) / 2])[0]
        np.testing.assert_allclose(mid, (10 + 0.5 * (t1 - t0), 20 - (t1 - t0)), atol=0.02)

    def test_sky_offset(self):
        self.mount.sky_offset = (0.1, -0.2)
        now = self.clock.timestamp()
        np.testing.assert_allclose(self.mount.sky_alt_az_at([now])[0] - self.mount.encoder_alt_az_at([now])[0],
                                   (0.1, -0.2))

    def test_rate_limits_and_slew(self):
        self.assertEqual(self.mount.rate_limit, (6.0, 6.0))
        self.mount.max_rate = 6.0
        with self.assertRaises(ValueError):
            self.mount.max_rate = 7
        self.mount.move_to_alt_az(12, 18)
        np.testing.assert_allclose(self.mount.get_alt_az(), (12, 18), atol=0.002)

    def test_clock_set_back(self):
        self.mount.set_rate_alt_az(0, 1.0)
        time.sleep(0.1)
        self.clock.set_time(PASS_TIME)  # Hours earlier
        alt, az = self.mount.get_alt_az()
        self.assertAlmostEqual(az, 20.1, delta=0.02)  # Continues from where it was
        time.sleep(0.1)
        now = self.clock.timestamp()
        self.assertAlmostEqual(self.mount.encoder_alt_az_at([now])[0][1], 20.2, delta=0.02)

    def test_clock_set_forward(self):
        self.mount.set_rate_alt_az(0, 1.0)
        time.sleep(0.1)
        self.clock.set_time(datetime(2030, 1, 1, tzinfo=timezone.utc))  # Years later: the mount must not spin
        self.assertAlmostEqual(self.mount.get_alt_az()[1], 20.1, delta=0.02)

    def test_history_is_trimmed(self):
        self.mount.history_length = 0.2
        for _ in range(5):
            self.mount.set_rate_alt_az(0.1, 0.1)
            time.sleep(0.1)
        self.assertLessEqual(len(self.mount._segments), 4)


class TestSimCamera(unittest.TestCase):
    def setUp(self):
        self.clock = SimClock()
        self.mount = SimMount(model='sim', identity='mount', clock=self.clock)
        self.mount.command_delay = 0
        self.mount.set_position(40, 100)
        self.addCleanup(self.mount.deinitialize)

    def camera(self, preset='coarse', target=None):
        camera = SimCamera(model='sim', identity=preset, clock=self.clock)
        camera.mount, camera.observer, camera.stars = self.mount, Observer(*LOCATION), StarCatalog([], [], [])
        camera.satellite = target
        self.addCleanup(lambda: camera.is_init and camera.deinitialize())
        return camera

    def test_presets(self):
        coarse, fine = self.camera('coarse'), self.camera('fine')
        self.assertEqual(coarse.size_max, (1280, 960))
        self.assertEqual(coarse.plate_scale, 40.6)
        self.assertAlmostEqual(1280 * 40.6 / 3600, 14.4, places=1)
        self.assertEqual(fine.plate_scale, 0.6)
        with self.assertRaises(AssertionError):
            SimCamera(model='sim', identity='telephoto')

    def test_pypogs_reads_offsets_with_the_right_signs(self):
        """The closed loop depends on this: pypogs' tracker must see the target where it really is."""
        for rotation in (0, 30, -120):
            for d_alt, d_az in ((600, 0), (0, 600), (-300, 900)):
                camera = self.camera(target=FixedTarget(40, 100, d_alt, d_az))
                camera.true_rotation = camera.rotation = rotation
                tracker = TrackingThread(camera=camera)
                camera.start()
                tracker.start()
                t0 = time.time()
                while time.time() - t0 < 5 and None in tracker.track_alt_az:
                    time.sleep(0.05)
                measured = tracker.track_alt_az
                tracker.stop()
                camera.stop()
                with self.subTest(rotation=rotation, offset=(d_alt, d_az)):
                    np.testing.assert_allclose(measured, (d_alt, d_az), atol=4)  # 1/10 pixel

    def test_frames_timestamps_and_readout(self):
        camera = self.camera('fine', target=FixedTarget(40, 100, 5, -10))
        camera.size_readout = (320, 240)
        camera.exposure_time = 20
        camera.frame_rate = 20
        frames = []
        done = Event()
        def on_image(image, timestamp):
            frames.append((image, timestamp, self.clock.timestamp(), dict(camera.last_frame_info)))
            if len(frames) == 10:
                done.set()
        camera.add_event_callback(on_image)
        camera.start()
        self.assertTrue(done.wait(5))
        camera.stop()
        image, timestamp, received, info = frames[-1]
        self.assertEqual(image.shape, (240, 320))
        self.assertEqual(timestamp.tzinfo, timezone.utc)
        self.assertAlmostEqual(timestamp.timestamp(), info['t_start'] + 0.01, delta=1e-6)  # Mid-exposure
        self.assertLess(received - timestamp.timestamp(), 0.1)
        period = np.diff([f[3]['t_start'] for f in frames]).mean()
        self.assertAlmostEqual(period, 0.05, delta=0.01)
        # Target 5" up and 10" left: 8.3 px up and 16.7 px left of the centre
        np.testing.assert_allclose(info['satellite_xy'], (160 - 10 / 0.6, 120 - 5 / 0.6), atol=0.01)

    def test_motion_blur_follows_the_mount(self):
        camera = self.camera(target=FixedTarget(40, 100, 0, 0))
        camera.seed = 1
        self.mount.set_rate_alt_az(0, 1.0 / np.cos(np.deg2rad(40)))  # 1 deg/s on the sky
        t = self.clock.timestamp()
        image = camera.render_frame(t, 0.1, np.random.default_rng(0))
        found = centroids(image)
        self.assertEqual(len(found[0]), 1)
        self.assertGreater(found[-1][0], 1.5)  # Streak of about 9 px
        self.assertGreater(camera.last_frame_info['steps'], 30)

    def test_boresight_offset_and_errors(self):
        camera = self.camera('fine', target=FixedTarget(40, 100, 0, 0))
        camera.boresight_offset = (6, 0)  # Camera points 6" higher: target 10 px below the centre
        camera.render_frame(self.clock.timestamp(), 0.02)
        np.testing.assert_allclose(camera.last_frame_info['satellite_xy'], (960, 540 + 10), atol=0.01)
        self.mount.sky_offset = (0, -12 / 3600 / np.cos(np.deg2rad(40)))  # Mount 12" lower in azimuth
        camera.render_frame(self.clock.timestamp(), 0.02)
        np.testing.assert_allclose(camera.last_frame_info['satellite_xy'], (960 + 20, 540 + 10), atol=0.01)

    def test_without_scene_draws_only_noise(self):
        camera = SimCamera(model='sim', identity='coarse', clock=self.clock)
        image = camera.render_frame(self.clock.timestamp(), 0.1)
        self.assertEqual(image.shape, (960, 1280))
        self.assertEqual(camera.last_frame_info['satellite_xy'], None)

    def test_attach_to_system_and_draw_the_pass(self):
        from openpogs.hardware.simulated import attach
        self.clock.set_time(PASS_TIME)
        with self.clock.patch_astropy():
            system = openpogs.System()
            system.alignment.set_location_lat_lon(*LOCATION)
            system.alignment.set_alignment_enu()
            system.target.set_target_from_tle(TLE)
            system.mount = self.mount
            camera = system.add_coarse_camera(model='sim', identity='coarse')
            camera.clock = self.clock
            attach(system)
            t = self.clock.timestamp()
            self.mount.set_position(*system.get_alt_az_of_target(Time(datetime.fromtimestamp(t, timezone.utc)))[0])
            image = camera.render_frame(t, 0.1)
        info = camera.last_frame_info
        self.assertGreater(info['stars'], 10)  # tetra3 stars around the satellite
        # The mount stands still while the satellite moves (1.4 deg/s, 0.05 s to mid-exposure: ~6 px)
        self.assertLess(np.hypot(info['satellite_xy'][0] - 640, info['satellite_xy'][1] - 480), 10)
        self.assertGreater(len(centroids(image)[0]), 3)
        system.clear_coarse_camera()


if __name__ == '__main__':
    unittest.main()
