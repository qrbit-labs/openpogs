"""Tests of checking and correcting the alignment with stars and planets, with mounts whose tilt is known."""

import time
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

import numpy as np
from astropy.coordinates import SkyCoord

from openpogs import pointing
from openpogs.pointing import Error, Observation, get_enu_altaz, get_error, get_visible_objects, observe
from openpogs.sim.clock import clock
from openpogs.gui import ConfirmPopup
from openpogs.status import alignment_warning, format_angle, get_alignment_state
from tests.test_gui import LOCATION, SystemTestCase, WindowTestCase

NIGHT = datetime(2026, 12, 16, 17, 0, 0, tzinfo=timezone.utc)


def rotation(axis, degrees):
    """Rotation matrix around axis 0, 1 or 2."""
    c, s = np.cos(np.deg2rad(degrees)), np.sin(np.deg2rad(degrees))
    matrix = np.eye(3)
    i, j = [k for k in range(3) if k != axis]
    matrix[i, i], matrix[j, j], matrix[i, j], matrix[j, i] = c, c, -s, s
    return matrix


class NightTestCase(SystemTestCase):
    def setUp(self):
        super().setUp()
        self.system.add_mount(model='sim', identity='mount')
        self.system.alignment.set_location_lat_lon(*LOCATION)
        clock.set_time(NIGHT)

    def centre(self, name, error=(0, 0)):
        """Put the mount where it sees the object, if its angles are wrong by error (altitude, azimuth)."""
        altaz = get_enu_altaz([name], self.system.alignment)[:, 0]
        self.system.mount.set_position(*(altaz + error))
        return altaz


class TestObjects(NightTestCase):
    def test_same_direction_as_a_target(self):
        """The check must agree with where OpenPOGS points for the same star."""
        self.system.use_mount_angles()
        self.system.target.set_target_from_ra_dec(*pointing.STARS['Vega'])
        expected = self.system.get_alt_az_of_target()[0]
        altaz = get_enu_altaz(['Vega'], self.system.alignment)[:, 0]
        self.assertLess(pointing._compare(altaz, expected).total * 3600, 3)

    def test_planets_against_skyfield(self):
        """Saturn on 2026-12-16 at 17:00 UTC is in Pisces, high in the south from Athens."""
        alt, az = get_enu_altaz(['Saturn'], self.system.alignment)[:, 0]
        ra, dec = 8.0, 0.9  # Degrees, about
        self.system.target.set_target_from_ra_dec(ra, dec)
        self.system.use_mount_angles()
        self.assertLess(pointing._compare((alt, az), self.system.get_alt_az_of_target()[0]).total, 3)

    def test_star_positions(self):
        """Each star is where the star catalogue of the simulator has a bright star."""
        from openpogs.hardware.simulated import default_stars
        catalogue = default_stars()
        bright = catalogue.magnitude < 3
        sky = SkyCoord(catalogue.ra[bright], catalogue.dec[bright], unit='deg')
        for name, (ra, dec) in pointing.STARS.items():
            if name in ('Capella', 'Procyon', 'Sirius', 'Vega'):
                continue  # Not in that catalogue
            with self.subTest(name):
                self.assertLess(SkyCoord(ra, dec, unit='deg').separation(sky).min().deg, .05)

    def test_visible_objects(self):
        objects = get_visible_objects(self.system.alignment, lowest=20)
        altitudes = [alt for _, alt, _ in objects]
        self.assertEqual(altitudes, sorted(altitudes, reverse=True))
        self.assertGreaterEqual(min(altitudes), 20)
        names = [name for name, _, _ in objects]
        self.assertIn('Vega', names)
        self.assertNotIn('Canopus', names)


class TestCheck(NightTestCase):
    def test_error(self):
        self.system.use_mount_angles()
        alt = self.centre('Vega', (.2, -1))[0]
        error = self.system.alignment.check_object(observe(self.system, 'Vega'))
        self.assertAlmostEqual(error.altitude, .2, delta=.03)  # The star moves 0.004 degrees per second
        self.assertAlmostEqual(error.azimuth, -np.cos(np.deg2rad(alt)), delta=.03)
        self.assertAlmostEqual(error.total, np.hypot(error.altitude, error.azimuth), places=2)
        self.assertEqual(self.system.alignment.check, ('Vega', error))
        self.system.use_mount_angles()
        self.assertIsNone(self.system.alignment.check)

    def test_refuses(self):
        with self.assertRaisesRegex(AssertionError, 'below the horizon'):
            observe(self.system, 'Canopus')
        with self.assertRaisesRegex(AssertionError, 'Unknown'):
            observe(self.system, 'Nothing')
        with mock.patch.object(type(self.system.mount), 'is_moving', True), \
                self.assertRaisesRegex(AssertionError, 'is moving'):
            observe(self.system, 'Vega')
        self.system.clear_mount()
        with self.assertRaisesRegex(AssertionError, 'Connect the mount'):
            observe(self.system, 'Vega')

    def test_while_tracking(self):
        """The control loop has read the mount; a second reading would hold it up."""
        self.system.use_mount_angles()
        altaz = self.centre('Vega')
        mount, loop = self.system.mount, self.system.control_loop_thread
        with mock.patch.object(type(loop), 'is_running', True), mock.patch.object(type(mount), 'get_alt_az') as read:
            mount._state_cache.update(alt=altaz[0], azi=altaz[1], alt_rate=.002, azi_rate=-.003)
            self.assertLess(get_error(self.system.alignment, observe(self.system, 'Vega')).total, .01)
            mount._state_cache.update(alt_rate=.3)
            with self.assertRaisesRegex(AssertionError, 'is moving'):
                observe(self.system, 'Vega')
            read.assert_not_called()

    def test_descriptions(self):
        alignment = self.system.alignment
        self.assertEqual(get_alignment_state(self.system), ('Not aligned', 'none'))
        self.system.use_mount_angles()
        self.assertEqual(get_alignment_state(self.system), ('Not checked', 'unsure'))
        self.assertEqual(alignment_warning(self.system), 'Alignment not checked')
        alignment._check = ('Vega', Error(0, .05, .05))
        self.assertEqual(get_alignment_state(self.system), ('Checked: 3′ off at Vega', 'good'))
        self.assertIsNone(alignment_warning(self.system))
        alignment._check = ('Vega', Error(0, .4, .4))  # Inside the view, but near the edge
        self.assertEqual(get_alignment_state(self.system), ('Checked: 24′ off at Vega', 'unsure'))
        alignment._check = ('Vega', Error(0, 1.7, 1.7))
        self.assertEqual(get_alignment_state(self.system), ('1.7° off at Vega', 'bad'))
        self.assertIn('1.7° off: correct it', alignment_warning(self.system))
        self.assertEqual([format_angle(x) for x in (0, .5, .999, 2)], ['0′', '30′', '1.0°', '2.0°'])


class TestCorrection(NightTestCase):
    def measure(self, names, true_matrix, noise=0):
        """Observations with a mount whose axes are true_matrix (from ITRF)."""
        rng, observations = np.random.default_rng(1), []
        for name in names:
            direction = self.system.alignment.get_itrf_xyz_from_enu_altaz(
                get_enu_altaz([name], self.system.alignment)[:, 0])
            x, y, z = true_matrix @ direction
            com = np.rad2deg([np.arcsin(z), np.arctan2(x, y)]) + rng.normal(0, noise, 2)
            observations.append(Observation(name, direction, com))
        return observations

    def test_tilted_mounts(self):
        """As in the field: azimuth 2 degrees off, half a degree of tilt, and an equatorial mount too."""
        alignment = self.system.alignment
        for equatorial in (False, True):
            with self.subTest(equatorial=equatorial):
                alignment.set_alignment('equatorial' if equatorial else 'enu')
                truth = rotation(2, 2) @ rotation(0, .5) @ alignment._MX_itrf2mnt
                observations = self.measure(['Saturn', 'Vega'], truth)
                self.assertGreater(get_error(alignment, observations[0]).total, 1)
                left = alignment.set_alignment_from_objects(observations, equatorial)
                self.assertLess(max(error.total for error in left) * 60, .5)
                self.assertEqual(alignment.method, 'objects')
                self.assertIsNone(alignment.check)
                for item in self.measure(['Capella', 'Altair', 'Hamal', 'Deneb'], truth):  # Were not in the fit
                    self.assertLess(get_error(alignment, item).total * 60, 3, item.name)

    def test_one_object_corrects_the_azimuth(self):
        alignment = self.system.alignment
        self.system.use_mount_angles()
        truth = rotation(2, 2) @ alignment._MX_itrf2enu
        alignment.set_alignment_from_objects(self.measure(['Saturn'], truth))
        for item in self.measure(['Vega', 'Capella'], truth):
            self.assertLess(get_error(alignment, item).total * 60, .5)

    def test_wrong_star_shows(self):
        """Two objects whose distance doesn't match can't be fitted."""
        observations = self.measure(['Saturn', 'Vega'], self.system.alignment._MX_itrf2enu)
        observations[1] = observations[1]._replace(com_altaz=observations[1].com_altaz + (4, 0))
        before = self.system.alignment.method
        left = self.system.alignment.fit_objects(observations)[1]
        self.assertGreater(max(error.total for error in left), 1)
        self.assertEqual(self.system.alignment.method, before)  # Only tried

    def test_same_result_as_the_field_script(self):
        """The rotation that was used on the sky before: with the zenith weighing 0.1, which leaves some of the tilt."""
        truth = rotation(2, 1.5) @ rotation(1, .54) @ self.system.alignment._MX_itrf2enu
        observations = self.measure(['Saturn', 'Vega'], truth, noise=.03)
        def vector(alt, az):
            alt, az = np.radians(alt), np.radians(az)
            return np.array([np.cos(alt) * np.sin(az), np.cos(alt) * np.cos(az), np.sin(alt)])
        up = np.array([0, 0, 1.0])
        h = .1 * np.outer(up, up)
        for item in observations:
            h += np.outer(vector(*self.system.alignment.get_enu_altaz_from_itrf_xyz(item.direction.copy())),
                          vector(*item.com_altaz))
        u, _, vt = np.linalg.svd(h)
        expected = vt.T @ np.diag([1, 1, np.sign(np.linalg.det(vt.T @ u.T))]) @ u.T
        matrix = self.system.alignment.fit_objects(observations)[0]
        difference = matrix @ (expected @ self.system.alignment._MX_itrf2enu).T
        self.assertLess(np.rad2deg(np.arccos((np.trace(difference) - 1) / 2)) * 60, 6)

    def test_target_after_correction(self):
        """With the correction the mount is sent to where it really sees the target."""
        self.system.use_mount_angles()
        for name in ('Saturn', 'Vega'):
            self.centre(name, (0, 1.8))
            self.observations = [*getattr(self, 'observations', []), observe(self.system, name)]
        self.system.alignment.set_alignment_from_objects(self.observations)
        self.system.target.set_target_from_ra_dec(*pointing.STARS['Capella'])
        wanted = self.centre('Capella', (0, 1.8)) + (0, 1.8)
        self.assertLess(pointing._compare(wanted, self.system.get_alt_az_of_target()[0]).total * 60, 1)


class TestStop(NightTestCase):
    def test_stops_star_alignment_at_once(self):
        """The first move takes 45 seconds or more. Also if stopped just when a move starts."""
        mount = self.system.mount
        self.system.add_star_camera(model='sim', identity='star')
        for wait in (0, .5):
            with self.subTest(wait=wait):
                mount.set_position(45, 45)
                self.system.do_auto_star_alignment()
                time.sleep(wait)
                start = time.time()
                self.system.stop()
                self.assertLess(time.time() - start, 2)
                self.assertFalse(self.system.is_aligning)
                position = mount.get_alt_az()
                time.sleep(.3)
                self.assertEqual(mount.get_alt_az(), position)
                self.assertLess(abs(position[1] - 45), 20)  # On its way to -135


class TestDefault(NightTestCase):
    def test_mount_decides(self):
        self.system.use_mount_angles()
        self.assertEqual(self.system.alignment.method, 'enu')
        self.system._mount = SimpleNamespace(equatorial=True, deinitialize=lambda: None, is_init=True)
        self.system.use_mount_angles()
        self.assertEqual(self.system.alignment.method, 'equatorial')
        self.system._mount = None
        with self.assertRaisesRegex(AssertionError, 'No mount'):
            self.system.use_mount_angles()


class TestPointingWindow(WindowTestCase, NightTestCase):
    def open_check(self):
        self.setup = self.open().setup_window
        self.setup.check_callback()
        self.window = self.setup.pointing_window
        self.window.update()
        self.assertTrue(self.window.winfo_viewable())  # Also while Setup is closed

    def check(self, name, error=(0, 0)):
        self.centre(name, error)
        self.window._list_objects()
        self.window.object_box.set(next(text for text, item in self.window._names.items() if item == name))
        self.window.check_button.invoke()
        return self.window.message_label['text']

    def test_check_and_correct(self):
        self.open_check()
        self.assertEqual(self.system.alignment.method, 'enu')  # By default
        self.assertIn('Not checked', self.setup.alignment_label['text'])
        self.assertTrue(self.window.correct_button.instate(['disabled']))
        self.assertIn('One object', self.check('Saturn', (0, 1.8)))
        self.assertRegex(self.setup.alignment_label['text'], 'off at Saturn')
        self.assertEqual(get_alignment_state(self.system).level, 'bad')
        self.assertNotIn('fit together', self.check('Vega', (0, 1.8)))
        self.assertEqual(len(self.window.observations), 2)
        self.check('Vega', (0, 1.8))  # Again: replaces the first
        self.assertEqual(len(self.window.observations), 2)
        with mock.patch.object(type(self.system.mount), '_set_rate_alt_az') as move:
            self.window.correct_button.invoke()
        move.assert_not_called()
        self.assertEqual(self.system.alignment.method, 'objects')
        self.assertIn('Corrected', self.setup.alignment_label['text'])
        self.assertEqual(get_alignment_state(self.system).level, 'unsure')
        self.check('Vega', (0, 1.8))  # Was used for the correction, so it proves nothing
        self.assertEqual(get_alignment_state(self.system), ('Corrected. Check another star than Saturn or Vega', 'unsure'))
        self.check('Capella', (0, 1.8))
        self.assertLess(self.system.alignment.check[1].total * 60, 1)
        self.assertEqual(get_alignment_state(self.system).level, 'good')
        self.assertIn('off at Capella', self.setup.alignment_label['text'])
        with mock.patch.object(type(self.system.control_loop_thread), 'is_running', True):
            self.window.clear_button.invoke()
        self.assertEqual(self.window.message_label['text'], 'Stop tracking first')
        self.assertEqual((self.system.alignment.method, len(self.window.observations)), ('objects', 3))
        self.window.clear_button.invoke()  # Also undoes the correction
        self.assertEqual((self.system.alignment.method, self.window.observations), ('enu', []))
        self.assertIn('Not checked', self.setup.alignment_label['text'])
        self.assertTrue(self.window.clear_button.instate(['disabled']))

    def test_start_again_after_star_alignment(self):
        self.open_check()
        self.assertTrue(self.window.clear_button.instate(['disabled']))
        self.system.alignment._method = 'observations'
        self.setup.check_callback()
        self.window.clear_button.invoke()
        self.assertEqual(self.system.alignment.method, 'enu')

    def test_star_alignment_asks_first(self):
        self.setup = self.open().setup_window
        def get_popup():
            return next((child for child in self.setup.winfo_children() if isinstance(child, ConfirmPopup)), None)
        with mock.patch('openpogs.gui.ErrorPopup') as error, \
                mock.patch.object(type(self.system), 'do_auto_star_alignment') as align:
            self.setup.star_alignment_callback()
            self.assertIn('camera first', str(error.call_args[0][1]))
            self.assertIsNone(get_popup())
            camera = self.system.add_coarse_camera(model='sim', identity='coarse')
            camera.size_readout = (1280, 960)
            self.setup.fill()
            for scale, has_warning in ((4.95, True), (30, False)):
                camera.plate_scale = scale
                self.setup.star_alignment_callback()
                self.assertEqual('too little' in get_popup().warning_label['text'], has_warning)
                get_popup().cancel_button.invoke()
                self.assertIsNone(get_popup())
            align.assert_not_called()
            self.setup.star_alignment_callback()
            get_popup().action_button.invoke()
            align.assert_called_once_with()

    def test_coarse_view(self):
        camera = self.system.add_coarse_camera(model='sim', identity='coarse')
        camera.plate_scale = 5
        camera.size_readout = (1280, 960)
        self.open_check()
        self.assertIn('outside the view of the coarse camera (40′', self.check('Saturn', (0, 3)))
        self.assertIn('inside the view', self.check('Vega', (0, .1)))

    def test_wrong_star_and_errors(self):
        self.open_check()
        self.window.check_button.invoke()
        self.assertIn('Choose the star', self.window.message_label['text'])
        self.check('Saturn')
        self.assertIn('fit together', self.check('Vega', (3, 0)))
        self.system.alignment.set_location_lat_lon(10, 20, 0)
        self.window.correct_button.invoke()
        self.assertIn('was changed', self.window.message_label['text'])
        self.assertEqual(self.system.alignment.method, 'enu')
        self.window.open()
        self.assertEqual(self.window.observations, [])

    def test_equatorial_setting_changes_the_alignment(self):
        self.open_check()
        type(self.system.mount).equatorial = False
        self.addCleanup(delattr, type(self.system.mount), 'equatorial')
        self.setup.settings_form = SimpleNamespace(apply=lambda: setattr(self.system.mount, 'equatorial', True))
        self.setup.set_properties('mount')
        self.assertEqual(self.system.alignment.method, 'equatorial')


if __name__ == '__main__':
    unittest.main()
