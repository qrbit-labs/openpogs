"""Tests of the periodic error correction: the model, the fit from a control loop log, the simulated mount's
worm error, and the feedforward in ControlLoopThread (real time, about a minute)."""

import csv
import logging
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from astropy.time import Time

import openpogs
from openpogs import pec
from openpogs.hardware.simulated import SimMount
from openpogs.pec import AxisPeriodicError, PeriodicErrorModel
from openpogs.sim.clock import SimClock

logging.disable(logging.INFO)  # Keep test output readable

# A made-up ISS-like orbit (epoch 2026-10-17 12:00 UTC), and an observer in Athens
TLE = ('1 25544U 98067A   26290.50000000  .00010000  00000+0  18000-3 0  9990',
       '2 25544  51.6400 120.0000 0004000  90.0000 270.0000 15.50000000400000')
LOCATION = (37.98, 23.73, 100)
# 45 s before a 58 degree culmination: altitude 44 deg rising at 0.43 deg/s, azimuth at 0.7-1.0 deg/s, so the
# 2-degree worm period passes in 2-5 s, too fast for the loop alone
START = datetime(2026, 10, 17, 7, 34, 45, tzinfo=timezone.utc)


def worm(alt_amp=15.0, az_amp=15.0, alt_phase=30.0, az_phase=-60.0, period=2.0):
    """A worm error like the CPC's (arcsec of axis angle), with a small second harmonic."""
    return PeriodicErrorModel(alt=AxisPeriodicError(period, [alt_amp, 0.2 * alt_amp], [alt_phase, 100.0]),
                              az=AxisPeriodicError(period, [az_amp, 0.2 * az_amp], [az_phase, -40.0]))


def flipped(model):
    """The same model with the opposite sign."""
    d = model.to_dict()
    for ax in d['axes'].values():
        for h in ax['harmonics']:
            h['amplitude_arcsec'] *= -1
    return PeriodicErrorModel.from_dict(d)


class TestModel(unittest.TestCase):
    def test_error_and_slope(self):
        ax = AxisPeriodicError(2.0, [10.0, 3.0], [20.0, -50.0])
        theta = np.linspace(40, 44, 101)
        expected = (10 * np.sin(2 * np.pi * theta / 2 + np.deg2rad(20))
                    + 3 * np.sin(4 * np.pi * theta / 2 + np.deg2rad(-50)))
        np.testing.assert_allclose(ax.error(theta), expected, atol=1e-9)
        h = 1e-6
        np.testing.assert_allclose(ax.slope(theta), (ax.error(theta + h) - ax.error(theta - h)) / 2 / h, rtol=1e-5)
        self.assertAlmostEqual(ax.rms, np.sqrt((100 + 9) / 2))

    def test_model_units_and_shapes(self):
        model = worm()
        e = model.error((44.0, 120.0))
        self.assertEqual(e.shape, (2,))
        self.assertAlmostEqual(e[0], model.alt.error(44.0) / 3600)  # degrees
        many = model.error(np.array([[44.0, 120.0], [45.0, 121.0], [46.0, 122.0]]))
        self.assertEqual(many.shape, (3, 2))
        np.testing.assert_allclose(many[0], e)
        only_alt = PeriodicErrorModel(alt=model.alt)
        self.assertEqual(only_alt.error((44.0, 120.0))[1], 0.0)
        self.assertEqual(only_alt.feedforward_rate((44.0, 120.0), (0.3, 1.0))[1], 0.0)

    def test_azimuth_is_taken_modulo_360(self):
        model = PeriodicErrorModel(az=AxisPeriodicError(1.97, [10.0], [0.0]))
        self.assertAlmostEqual(model.error((0, -160.0))[1], model.error((0, 200.0))[1])

    def test_json_round_trip(self):
        model = worm()
        model.fit = {'source': 'test'}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'pec.json'
            model.save(path)
            loaded = PeriodicErrorModel.load(path)
            raw = path.read_text()
        theta = np.column_stack([np.linspace(30, 60, 50), np.linspace(-170, 170, 50)])
        np.testing.assert_allclose(loaded.error(theta), model.error(theta))
        self.assertEqual(loaded.fit, {'source': 'test'})
        self.assertIn('"amplitude_arcsec"', raw)
        self.assertIn('encoder minus true pointing', raw)
        with self.assertRaises(AssertionError):
            PeriodicErrorModel.from_dict({'format': 'something else'})
        self.assertIsNone(PeriodicErrorModel.from_dict({'format': 'openpogs-pec', 'axes': {'alt': None}}).alt)

    def test_feedforward_keeps_the_true_pointing_on_its_path(self):
        """The sign: integrate the encoder at the commanded rate and look at where the axis really points
        (encoder minus E). With the feedforward it moves at the wanted rate; without, it is off by E; with the
        opposite sign, by 2E."""
        model, dt, v = worm(), 0.2, np.array([0.4, 1.0])  # 5 Hz loop, deg/s

        def run(sign):
            enc = np.array([44.0, 100.0])
            true0 = enc - model.error(enc)
            worst = 0.0
            for n in range(1, 100):
                enc = enc + (v + sign * model.feedforward_rate(enc, v, dt=dt)) * dt
                off = (enc - model.error(enc)) - (true0 + v * n * dt)
                worst = max(worst, np.max(np.abs(off)) * 3600)
            return worst
        self.assertLess(run(+1), 0.05)  # arcsec
        self.assertGreater(run(0), 15)
        self.assertGreater(run(-1), 1.8 * run(0))
        # The instantaneous form agrees with the average over a short time
        np.testing.assert_allclose(model.feedforward_rate((44.0, 100.0), v),
                                   model.feedforward_rate((44.0, 100.0), v, dt=1e-4), rtol=1e-3)


def write_synthetic_run(folder, prefix, truth, alt0=30.0, az0=100.0, duration=120.0, seed=0, corrected=False):
    """Write a ControlLoopThread CSV and a FineTracker CSV of a fine-closed-loop run on a mount with the worm error
    `truth`. The camera measures images taken 0.3-0.5 s before each loop step, the loop leaves a 4" wobble and the
    mount an alignment error that drifts by an arcminute. The loop doesn't follow the worm error, or, if
    `corrected`, follows it exactly (as with PEC on): then the camera doesn't see it."""
    rng = np.random.default_rng(seed)
    t0 = datetime(2026, 12, 16, 16, 35, 36, tzinfo=timezone.utc).timestamp()
    fine_t = np.arange(-2, duration + 2, 0.01)
    targ = np.column_stack([alt0 + 0.25 * fine_t, az0 + 0.2 * fine_t + 0.5 * fine_t ** 2 / duration])
    targ_rate = np.column_stack([np.full_like(fine_t, 0.25), 0.2 + fine_t / duration])
    wobble = 4 / 3600 * np.column_stack([np.sin(2 * np.pi * fine_t / 9), np.cos(2 * np.pi * fine_t / 7)])
    align = np.column_stack([60 / 3600 * fine_t / duration, -30 / 3600 * (fine_t / duration) ** 2])
    # The loop keeps the encoder, or the true pointing (encoder minus E, plus alignment error), near the target
    enc = targ + wobble - align
    for _ in range(5 if corrected else 0):  # enc = targ + E(enc) + ...
        enc = targ + wobble - align + truth.error(enc)
    true = enc - truth.error(enc) + align

    def at(t, series):
        return np.array([np.interp(t, fine_t, series[:, i]) for i in range(2)])

    frames = np.arange(0, duration, 1 / 3.5)
    with open(Path(folder) / (prefix + '_FineTracker_TrackingThread.csv'), 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['T_UTC_ISO', 'X_TRACK', 'Y_TRACK'])
        meas = []
        for tf in frames:
            err = at(tf, targ) - at(tf, true) + rng.normal(0, 0.5 / 3600, 2)  # deg, axis
            sky = np.array([err[0], err[1] * np.cos(np.deg2rad(at(tf, true)[0]))]) * 3600  # arcsec on the sky
            meas.append(sky)
            iso = datetime.fromtimestamp(t0 + tf, timezone.utc).isoformat()
            w.writerow([iso, sky[1], sky[0]])  # x = azimuth, y = altitude (rotation 0)
    with open(Path(folder) / (prefix + '_ControlLoopThread.csv'), 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['T_UTC_ISO', 'MODE', 'TARG_MNT_ALT', 'TARG_MNT_AZ', 'TARG_MNT_RATE_ALT', 'TARG_MNT_RATE_AZ',
                    'MOUNT_MNT_ALT', 'MOUNT_MNT_AZ', 'FINE_ALT_TRACK', 'FINE_AZ_TRACK', 'FB_ERR_ALT', 'FB_ERR_AZ'])
        for t in np.arange(0, duration, 0.2):
            ready = np.nonzero(frames + 0.3 + 0.2 * rng.random(frames.size) <= t)[0]
            iso = datetime.fromtimestamp(t0 + t, timezone.utc).isoformat()
            tg, mt = at(t, targ), at(t, enc)
            row = [iso, 'FCL', tg[0], (tg[1] + 180) % 360 - 180, *at(t, targ_rate), mt[0], (mt[1] + 180) % 360 - 180]
            if ready.size == 0:
                w.writerow(row + ['', '', 0, 0])
                continue
            sky = meas[ready[-1]]
            w.writerow(row + [sky[0], sky[1], sky[0] / 3600, sky[1] / 3600 / np.cos(np.deg2rad(mt[0]))])
    return Path(folder) / (prefix + '_ControlLoopThread.csv')


class TestFit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.truth = worm(alt_amp=12.0, az_amp=5.0, alt_phase=-120.0, az_phase=30.0)

    def test_fit_recovers_the_worm_error(self):
        # Also from a run with the correction on, where the encoders carry the error and the camera doesn't see it
        for corrected in (True, False):
            path = write_synthetic_run(self.tmp.name, '2026-12-16T163536', self.truth, corrected=corrected)
            model, stats = pec.fit_from_csv(path)
            self.assertIn('FineTracker', stats['timing'])
            for name in ('alt', 'az'):
                fitted, true = getattr(model, name), getattr(self.truth, name)
                self.assertEqual(fitted.period, 2.0)
                np.testing.assert_allclose(fitted.amplitudes, true.amplitudes, atol=0.6, err_msg=name)
                self.assertLess(abs((fitted.phases[0] - true.phases[0] + 180) % 360 - 180), 5, name)
                self.assertLess(stats[name]['rms_residual'], 0.4 * stats[name]['rms_gap'], name)
        # Fitting the period finds 2 degrees
        free, _ = pec.fit_from_csv(path, period=None)
        self.assertAlmostEqual(free.alt.period, 2.0, delta=0.005)
        # The model predicts a run at other angles
        other = write_synthetic_run(self.tmp.name, '2026-12-16T170000', self.truth, alt0=50, az0=-150, seed=1)
        check = pec.evaluate_on_csv(model, other)
        for name in ('alt', 'az'):
            self.assertLess(check[name]['rms_with'], 0.4 * check[name]['rms_without'], name)
        # A model with the opposite sign makes it worse
        worse = pec.evaluate_on_csv(flipped(model), other)
        self.assertGreater(worse['alt']['rms_with'], 1.5 * worse['alt']['rms_without'])

    def test_without_the_tracker_log_the_azimuth_phase_is_off(self):
        """Why the image times matter: without them the azimuth (fast) phase is shifted by rate * latency (when the
        loop doesn't follow the worm error, as without PEC)."""
        path = write_synthetic_run(self.tmp.name, '2026-12-16T163536', self.truth)
        model, stats = pec.fit_from_csv(path, tracker=None)
        self.assertIn('no tracker log', stats['timing'])
        self.assertGreater(abs((model.az.phases[0] - self.truth.az.phases[0] + 180) % 360 - 180), 20)

    def test_command_line(self):
        path = write_synthetic_run(self.tmp.name, '2026-12-16T163536', self.truth)
        out = Path(self.tmp.name) / 'pec.json'
        from contextlib import redirect_stdout
        from io import StringIO
        with redirect_stdout(StringIO()) as text:
            pec.main([str(path), '-o', str(out), '--check', str(path)])
        self.assertIn('alt period 2.0000 deg', text.getvalue())
        self.assertAlmostEqual(PeriodicErrorModel.load(out).alt.amplitudes[0], 12.0, delta=0.6)

    def test_no_fine_closed_loop(self):
        path = Path(self.tmp.name) / 'x_ControlLoopThread.csv'
        path.write_text('T_UTC_ISO,MODE\n2026-12-16T16:35:36,OL\n')
        with self.assertRaises(ValueError):
            pec.read_control_loop_csv(path)


class TestSimMountWorm(unittest.TestCase):
    def test_sky_is_encoder_minus_the_error(self):
        clock = SimClock()
        mount = SimMount(model='sim', identity='mount', clock=clock)
        self.addCleanup(mount.deinitialize)
        mount.command_delay = 0
        mount.set_position(44, 100)
        now = clock.timestamp()
        np.testing.assert_allclose(mount.sky_alt_az_at([now]), mount.encoder_alt_az_at([now]))
        mount.periodic_error = worm()
        mount.sky_offset = (0.01, 0.02)
        enc = mount.encoder_alt_az_at([now])
        np.testing.assert_allclose(mount.sky_alt_az_at([now]), enc + (0.01, 0.02) - worm().error(enc))
        np.testing.assert_allclose(mount.get_alt_az(), enc[0], atol=1e-6)  # The encoders don't see it


class FakeTracker:
    """Stands in for a TrackingThread: reports the true pointing error (target minus where the simulated mount
    really points, arcsec, azimuth on the sky) of `latency` seconds ago, as a camera would."""
    class Camera:
        rotation = 0.0
        is_init = True

    def __init__(self, error_at, clock, latency=0.3):
        self.error_at, self.clock, self.latency = error_at, clock, latency
        self.camera = self.Camera()
        self.is_running = False
        self.feedforward_rate = (0, 0)
        self.goal_offset_x_y = (0, 0)
        self.track_sd = 1.0
        self.rms_error = 1.0
        self.pos_search_rad = None
        self.pos_search_x_y = (None, None)
        self.mean_x_y_absolute = (None, None)
        self.mean_alt_az = (None, None)

    def start(self):
        self.is_running = True

    def stop(self):
        self.is_running = False

    @property
    def has_track(self):
        return self.is_running

    @property
    def track_alt_az(self):
        return tuple(self.error_at(self.clock.timestamp() - self.latency))


class TestControlLoopPEC(unittest.TestCase):
    """The feedforward in ControlLoopThread, on a simulated mount with a worm error, in real time."""

    def fly(self, periodic_error=None, model=None, enable=False, closed_loop=True, duration=9.0, pullin=3.0):
        """Track the pass from START for `duration` s; returns the true pointing error on the sky (arcsec) after
        `pullin` s, the control loop log rows, and the log's path. The error is the RMS about its mean: the worm error
        has zero mean, while the constant lag of the loop depends on timing (e.g. how long the loop takes between computing the
        target and reading the mount)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        clock = SimClock()
        clock.set_time(START)
        with clock.patch_astropy():
            system = openpogs.System(data_folder=folder, debug_folder=folder)
            system.control_loop_thread.data_folder = folder
            mount = SimMount(model='sim', identity='mount', clock=clock)
            # The System's destructor may deinitialise the mount first, whenever it is garbage collected
            self.addCleanup(lambda: mount.deinitialize() if mount.is_init else None)
            mount.command_delay = 0
            mount.periodic_error = periodic_error
            system.mount = mount
            system.alignment.set_location_lat_lon(*LOCATION)
            system.alignment.set_alignment_enu()
            system.target.set_target_from_tle(TLE)
            # The target's path, to interpolate
            t0 = clock.timestamp()
            grid = t0 + np.arange(-2, duration + 5, 0.05)
            times = Time([datetime.fromtimestamp(t, timezone.utc) for t in grid])
            path = np.asarray(system.alignment.get_com_altaz_from_itrf_xyz(
                system.target.get_target_itrf_xyz(times), position=True)).T

            def target_at(t):
                t = np.atleast_1d(t)
                return np.column_stack([np.interp(t, grid, path[:, 0]), np.interp(t, grid, path[:, 1])])

            def error_at(t):
                d = (target_at(t) - mount.sky_alt_az_at(np.atleast_1d(t)))[0]
                return d[0] * 3600, ((d[1] + 180) % 360 - 180) * np.cos(np.deg2rad(target_at(t)[0, 0])) * 3600

            mount.set_position(*target_at(t0)[0])
            if closed_loop:
                system._coarse_track_thread = FakeTracker(error_at, clock)
                system._fine_track_thread = FakeTracker(error_at, clock)
            loop = system.control_loop_thread
            loop.PEC_model = model
            loop.PEC_enable = enable
            loop.start()
            start = clock.timestamp()
            time.sleep(duration)
            loop.stop()
            end = clock.timestamp()
            system._coarse_track_thread = system._fine_track_thread = None
        t = np.arange(start + pullin, end, 0.02)
        d = target_at(t) - mount.sky_alt_az_at(t)
        err = np.column_stack([d[:, 0], ((d[:, 1] + 180) % 360 - 180) * np.cos(np.deg2rad(target_at(t)[:, 0]))])
        log = sorted(folder.glob('*_ControlLoopThread.csv'))[-1]
        with open(log, newline='') as f:
            rows = list(csv.DictReader(f))
        return float(np.sqrt(np.sum(np.var(err * 3600, axis=0)))), rows, log

    def test_fine_closed_loop(self):
        truth = worm()
        baseline, *_ = self.fly()  # No worm error: what the loop leaves anyway
        off, rows_off, log_off = self.fly(truth, duration=15.0)
        on, rows_on, _ = self.fly(truth, model=truth, enable=True)
        wrong, *_ = self.fly(truth, model=flipped(truth), enable=True)
        self.assertEqual(rows_on[-1]['MODE'], 'FCL')
        self.assertEqual(rows_off[-1]['MODE'], 'FCL')
        # Seen: baseline 0.9", off 16.8", on 1.0", wrong sign 33.0"
        self.assertGreater(off, baseline + 8)  # The loop alone doesn't remove the worm error (0.3 s camera latency)
        self.assertLess(on, baseline + 2)  # PEC does
        self.assertGreater(wrong, 1.3 * off)
        # Without PEC the command is the target rate plus the feedback, as before; with PEC plus the PEC rate
        for row in rows_off[1:]:
            self.assertEqual(float(row['PEC_RATE_ALT']), 0)
            self.assertAlmostEqual(float(row['FB_COMMAND_AZ']),
                                   float(row['TARG_MNT_RATE_AZ']) + float(row['FB_ANGVEL_AZ']), places=12)
        pec_rates = [float(r['PEC_RATE_AZ']) for r in rows_on[1:]]
        self.assertGreater(max(np.abs(pec_rates)) * 3600, 5)  # arcsec/s
        for row in rows_on[1:]:
            self.assertAlmostEqual(float(row['FB_COMMAND_AZ']), float(row['TARG_MNT_RATE_AZ'])
                                   + float(row['FB_ANGVEL_AZ']) + float(row['PEC_RATE_AZ']), places=12)
        # The whole chain has one sign convention: a model fitted from the log of the uncorrected run is the
        # injected error, not its opposite (180 deg off). The fake camera's latency is 0.3 s; it writes no tracker
        # log. Only 12 s of data, and the loop's timing jitter (worse under CPU load) adds noise in proportion to
        # the rates, so the tolerances are loose. Seen: alt 15.0" at 30 deg, az 17-20" at -50 deg (injected 15" at
        # 30 and -60 deg).
        fitted, _ = pec.fit_from_csv(log_off, pullin=2.0, tracker=None, latency=0.3)
        for name in ('alt', 'az'):
            got, true = getattr(fitted, name), getattr(truth, name)
            self.assertAlmostEqual(got.amplitudes[0], true.amplitudes[0], delta=0.5 * true.amplitudes[0], msg=name)
            self.assertLess(abs((got.phases[0] - true.phases[0] + 180) % 360 - 180), 45, name)

    def test_open_loop(self):
        truth = worm()
        off, *_ = self.fly(truth, closed_loop=False, duration=6.0, pullin=2.0)
        on, rows, _ = self.fly(truth, model=truth, enable=True, closed_loop=False, duration=6.0, pullin=2.0)
        self.assertEqual(rows[-1]['MODE'], 'OL')
        # Seen: off 13.5", on 0.7"
        self.assertGreater(off, 8)  # Open loop follows the encoders, so the full worm error
        self.assertLess(on, 0.25 * off)

    def test_properties(self):
        with tempfile.TemporaryDirectory() as tmp:
            system = openpogs.System(data_folder=Path(tmp), debug_folder=Path(tmp))
            loop = system.control_loop_thread
            for name in ('PEC_enable', 'PEC_file', 'PEC_gain'):
                self.assertIn(name, loop.available_properties)
            self.assertFalse(loop.PEC_enable)
            self.assertEqual(loop.PEC_gain, 1.0)
            with self.assertRaises(AssertionError):
                loop.PEC_enable = True  # No model
            path = Path(tmp) / 'pec.json'
            worm().save(path)
            loop.PEC_file = str(path)
            self.assertEqual(loop.PEC_file, str(path))
            self.assertIsInstance(loop.PEC_model, PeriodicErrorModel)
            loop.PEC_enable = True
            loop.PEC_file = None
            self.assertIsNone(loop.PEC_model)
            self.assertFalse(loop.PEC_enable)
            with self.assertRaises(AssertionError):
                loop.PEC_model = 'not a model'


if __name__ == '__main__':
    unittest.main()
