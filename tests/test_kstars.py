"""Tests of the INDI server that takes satellites from KStars (openpogs.kstars), with OpenPOGS' own INDI client in the
place of KStars: it sends what KStars sends."""

import gc
import logging
import socket
import tempfile
import time
import tkinter as tk
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from astropy.coordinates import TETE, SkyCoord, get_sun
from astropy.time import Time
from skyfield.api import EarthSatellite, load, wgs84

import openpogs
from openpogs import kstars
from openpogs.hardware.indi_client import IndiClient, IndiError
from openpogs.kstars import DEVICE, KStarsServer, find_pass, parse_tle
from openpogs.kstars_frame import KStarsFrame, format_location, format_seconds
from openpogs.sim.clock import clock

logging.disable(logging.WARNING)  # Keep test output readable

LOCATION = (37.98, 23.73, 100)
PASS_TIME = datetime(2026, 10, 17, 7, 35, 0, tzinfo=timezone.utc)  # 30 s before a 58 degree culmination


def with_checksum(line):
    return line[:68] + str(sum(int(c) if c.isdigit() else c == '-' for c in line[:68]) % 10)


# The made-up ISS-like orbit of test_simulator, with the checksums KStars writes
TLE = tuple(map(with_checksum, (
    '1 25544U 98067A   26290.50000000  .00010000  00000+0  18000-3 0  9990',
    '2 25544  51.6400 120.0000 0004000  90.0000 270.0000 15.50000000400000')))
KSTARS_TLE = 'ISS & (ZARYA)\n' + '\n'.join(TLE)


def wait_until(condition, timeout=5):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if condition():
            return True
        time.sleep(.02)
    return False


class TestTle(unittest.TestCase):
    def test_with_and_without_name(self):
        self.assertEqual(parse_tle(KSTARS_TLE), ('ISS & (ZARYA)', TLE))
        self.assertEqual(parse_tle('\r\n'.join(TLE) + '\n'), ('', TLE))

    def test_refuses_bad_tle(self):
        other = with_checksum(TLE[1].replace('25544', '25545'))
        for text in ('', 'ISS', '\n'.join(TLE[::-1]), TLE[0] + '\n' + TLE[1][:-3], TLE[0] + '\n' + other,
                     TLE[0].replace('26290', '26291') + '\n' + TLE[1]):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_tle(text)


class TestFindPass(unittest.TestCase):
    def setUp(self):
        self.ts = load.timescale()
        self.satellite = EarthSatellite(*TLE, ts=self.ts)

    def altitude(self, when):
        site = wgs84.latlon(LOCATION[0], LOCATION[1], elevation_m=LOCATION[2])
        return (self.satellite - site).at(self.ts.from_datetime(when)).altaz()[0].degrees

    def test_now_and_next(self):
        start, end = find_pass(self.satellite, LOCATION, PASS_TIME, self.ts)
        self.assertIsNone(start)
        self.assertAlmostEqual(self.altitude(end), 10, delta=.05)
        before = PASS_TIME - timedelta(minutes=20)
        start, end_2 = find_pass(self.satellite, LOCATION, before, self.ts)
        self.assertAlmostEqual(self.altitude(start), 10, delta=.05)
        self.assertLess(abs((end_2 - end).total_seconds()), 1)

    def test_no_pass(self):
        self.assertIsNone(find_pass(self.satellite, (89, 0, 0), PASS_TIME, self.ts))


class TestServer(unittest.TestCase):
    auto_start = False

    def setUp(self):
        clock.set_time(PASS_TIME)
        patch = clock.patch_astropy()
        patch.__enter__()
        self.addCleanup(clock.reset)
        self.addCleanup(patch.__exit__, None, None, None)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.system = openpogs.System(data_folder=Path(folder.name), debug_folder=Path(folder.name))
        self.addCleanup(self.system.deinitialize)
        self.addCleanup(self.system.stop)
        self.system.control_loop_thread.data_folder = Path(folder.name)
        self.system.alignment.set_location_lat_lon(*LOCATION)
        self.system.alignment.set_alignment_enu()
        self.system.add_mount(model='sim', identity='mount')
        self.system.mount.set_position(30, 100)
        self.server = KStarsServer(self.system, port=0, auto_start=self.auto_start, update_period=.05)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.client = self.connect()

    def connect(self):
        client = IndiClient('127.0.0.1', self.server.port)
        client.connect()
        self.addCleanup(client.close)
        client.wait_for_property(DEVICE, 'TIME_UTC')  # The last one
        return client

    def track(self, tle=KSTARS_TLE):
        """What KStars does for Track satellite: each step once the one before it is answered with Ok."""
        now = clock.now()
        self.client.set_and_wait(DEVICE, 'SAT_TLE_TEXT', {'TLE': tle}, ok_states=('Ok',))
        self.client.set_and_wait(DEVICE, 'SAT_PASS_WINDOW', {
            'SAT_PASS_WINDOW_START': now.strftime('%Y-%m-%dT%H:%M:%SZ'),
            'SAT_PASS_WINDOW_END': (now + timedelta(seconds=60)).strftime('%Y-%m-%dT%H:%M:%SZ')}, ok_states=('Ok',))
        return self.client.set_and_wait(DEVICE, 'SAT_TRACKING_STAT', {'SAT_TRACK': 'On'}, ok_states=('Ok', 'Busy'))

    def goto(self, ra, dec):
        """What KStars does for Goto. ON_COORD_SET is on TRACK already, so KStars doesn't set it."""
        self.client.wait_for_property(DEVICE, 'ON_COORD_SET')
        count = self.client.message_count  # The position is sent all the time, so only a message is an answer
        self.client.send(DEVICE, 'EQUATORIAL_EOD_COORD', {'RA': ra, 'DEC': dec})
        self.assertTrue(wait_until(lambda: self.client.message_count > count, 10))
        return self.client.messages[-1][2]

    def abort(self):
        self.client.set_and_wait(DEVICE, 'TELESCOPE_ABORT_MOTION', {'ABORT': 'On'}, ok_states=('Ok',))


class TestKStarsServer(TestServer):
    def test_only_offers_what_works(self):
        self.client.wait_for_property(DEVICE, 'EQUATORIAL_EOD_COORD')
        self.assertEqual(self.client.get(DEVICE, 'DRIVER_INFO')['DRIVER_INTERFACE'], '1')
        # KStars offers Goto for TRACK, Sync for SYNC, and Park for TELESCOPE_PARK
        self.assertEqual(list(self.client.wait_for_property(DEVICE, 'ON_COORD_SET').values), ['TRACK'])
        self.assertIsNone(self.client.get(DEVICE, 'TELESCOPE_PARK'))

    def test_sets_target_without_moving(self):
        vector = self.track()
        self.assertEqual((vector.state, vector['SAT_TRACK']), ('Ok', 'Off'))
        self.assertEqual(self.system.target.get_tle_raw(), TLE)
        self.assertEqual(self.system.target.name, 'ISS & (ZARYA)')
        self.assertTrue(self.server.is_connected)
        self.assertIsNone(self.system.target.start_time)
        self.assertGreater(self.system.target.end_time.to_datetime(timezone.utc), PASS_TIME)
        self.assertFalse(self.system.is_busy)
        self.assertIn('Start tracking in OpenPOGS', self.client.messages[-1][2])

    def test_refusals(self):
        with self.assertRaisesRegex(IndiError, 'no TLE'):
            self.track('')
        self.assertFalse(self.system.target.has_target)
        self.system.alignment.set_location_lat_lon(89, 0)
        with self.assertRaisesRegex(IndiError, 'does not rise'):
            self.track()
        self.assertFalse(self.system.target.has_target)

    def test_goto_sets_a_star_without_moving(self):
        """KStars sends coordinates of date. The telescope must be sent to where KStars shows the star."""
        message = self.goto(*self.server.get_ra_dec())  # Where the mount points
        star = self.system.target.target_object
        self.assertIsInstance(star, SkyCoord)
        self.assertEqual((self.system.target.start_time, self.system.target.end_time), (None, None))
        self.assertFalse(self.system.is_busy)
        alt, az = self.system.get_alt_az_of_target()[0]
        self.assertAlmostEqual(alt, 30, delta=.01)
        self.assertAlmostEqual(az, 100, delta=.01)
        self.assertIn('fixed position', message)
        self.assertIn('Start tracking in OpenPOGS', message)
        self.assertRegex(self.system.target.name, r'^Fixed position RA \d+h \d\dm, Dec [+-]\d+\.\d$')
        vega = SkyCoord(279.2347, 38.7837, unit='deg').transform_to(TETE(obstime=Time(PASS_TIME)))
        clock.set_time(PASS_TIME + timedelta(hours=8))  # Is up then
        self.goto(vega.ra.hour, vega.dec.deg)
        star = self.system.target.target_object
        self.assertLess(star.separation(SkyCoord(279.2347, 38.7837, unit='deg')).arcsec, 1)

    def test_goto_refusals(self):
        self.client.wait_for_property(DEVICE, 'ON_COORD_SET')
        ra, dec = self.server.get_ra_dec()
        sun = get_sun(Time(PASS_TIME)).transform_to(TETE(obstime=Time(PASS_TIME)))
        for position, message in (((25, 0), 'Not a position'), (((ra + 12) % 24, -dec), 'below the horizon'),
                                  ((sun.ra.hour, sun.dec.deg + 5), 'near the Sun')):
            with self.subTest(message):
                self.assertIn(message, self.goto(*position))
        with mock.patch.object(type(self.system), 'is_busy', True):
            self.assertIn('busy', self.goto(ra, dec))
        with mock.patch.object(type(self.system), 'is_aligning', True), self.assertRaisesRegex(IndiError, 'busy'):
            self.track()
        self.assertFalse(self.system.target.has_target)
        with mock.patch('openpogs.kstars._SUN_DISTANCE', 4):
            self.assertIn('fixed position', self.goto(sun.ra.hour, sun.dec.deg + 5))

    def test_position(self):
        """The position sent to KStars, turned back into altitude and azimuth, is where the mount points."""
        vector = self.client.wait_for_property(DEVICE, 'EQUATORIAL_EOD_COORD')
        ts = load.timescale()
        hour_angle = np.deg2rad((ts.from_datetime(clock.now()).gast * 15 + LOCATION[1]) - vector['RA'] * 15)
        lat, dec = np.deg2rad(LOCATION[0]), np.deg2rad(vector['DEC'])
        alt = np.rad2deg(np.arcsin(np.sin(lat) * np.sin(dec) + np.cos(lat) * np.cos(dec) * np.cos(hour_angle)))
        az = np.rad2deg(np.arctan2(-np.cos(dec) * np.sin(hour_angle),
                                   np.sin(dec) * np.cos(lat) - np.cos(dec) * np.sin(lat) * np.cos(hour_angle))) % 360
        self.assertAlmostEqual(alt, 30, delta=.02)
        self.assertAlmostEqual(az, 100, delta=.02)

    def test_bad_client_is_disconnected(self):
        for data in (b'<a></b>', b'<newTextVector>' + b'x' * 100000):
            with socket.create_connection(('127.0.0.1', self.server.port), timeout=5) as sock:
                sock.sendall(data)
                try:
                    self.assertEqual(sock.recv(100), b'')
                except ConnectionResetError:
                    pass
        self.abort()  # The other client is still served


class TestLocationAndClock(TestServer):
    def send_location(self, lat, lon, height=50):
        self.client.set_and_wait(DEVICE, 'GEOGRAPHIC_COORD', {'LAT': lat, 'LONG': lon % 360, 'ELEV': height},
                                 ok_states=('Ok',))

    def send_time(self, seconds, offset=2):
        """KStars' clock, that many seconds ahead."""
        time = clock.now() + timedelta(seconds=seconds)
        self.client.set_and_wait(DEVICE, 'TIME_UTC', {'UTC': time.strftime('%Y-%m-%dT%H:%M:%S+00:00'),
                                                      'OFFSET': str(offset)}, ok_states=('Ok',))

    def assertLocation(self, lat, lon):
        location = self.system.alignment.get_location_lat_lon_height()
        self.assertAlmostEqual(location[0], lat, places=5)
        self.assertAlmostEqual(location[1], lon, places=5)

    def test_location_is_taken_if_there_is_none(self):
        self.system.alignment._location = None
        self.send_location(40.7, -74)
        self.assertLocation(40.7, -74)
        self.assertIsNone(self.server.location_distance)

    def test_other_location_is_not_taken_without_asking(self):
        self.send_location(LOCATION[0] + .001, LOCATION[1])
        self.assertIsNone(self.server.location_distance)  # 100 m doesn't matter
        self.send_location(LOCATION[0] + 1, LOCATION[1])
        self.assertAlmostEqual(self.server.location_distance, 111.2, delta=.1)
        self.assertLocation(*LOCATION[:2])
        self.server.use_kstars_location()
        self.assertLocation(LOCATION[0] + 1, LOCATION[1])
        self.assertIsNone(self.server.location_distance)
        # Still level and facing north, at the new location
        self.assertAlmostEqual(self.system.alignment.get_com_altaz_from_enu_altaz((50, 20))[0], 50, places=3)

    def test_location_does_not_change_while_tracking(self):
        self.send_location(10, 10)
        with mock.patch.object(type(self.system.control_loop_thread), 'is_running', True):
            with self.assertRaisesRegex(AssertionError, 'Stop tracking'):
                self.server.use_kstars_location()
        self.assertLocation(*LOCATION[:2])

    def test_read_location(self):
        answer = '(\'{{"elevation":25,"latitude":{},"longitude":286,"name":"Saint-J\u00e9r\u00f4me","tz":2}}\',)'
        with mock.patch.object(kstars, '_call_kstars', return_value=answer.format(45.8)) as call:
            self.assertEqual(kstars.read_kstars_location(), (45.8, -74, 25, 'Saint-J\u00e9r\u00f4me'))
            for bad in (answer.format(91), "('{}',)", "('',)", '()', ''):
                call.return_value = bad
                with self.subTest(bad), self.assertRaisesRegex(AssertionError, 'gave no location'):
                    kstars.read_kstars_location()

    def test_location_changed_in_kstars(self):
        self.send_location(LOCATION[0] + 1, LOCATION[1])
        self.assertIsNotNone(self.server.location_distance)
        self.server.set_kstars_location(LOCATION)
        self.assertIsNone(self.server.location_distance)

    def test_bad_location_is_refused(self):
        with self.assertRaisesRegex(IndiError, 'Not a location'):
            self.send_location(91, 0)
        self.assertIsNone(self.server.kstars_location)

    def test_clock(self):
        self.send_time(1)
        self.assertIsNone(self.server.clock_error)
        self.send_time(-7200)
        self.assertAlmostEqual(self.server.clock_error, -7200, delta=2)
        with mock.patch.object(kstars, '_call_kstars') as call:
            self.server.correct_kstars_clock()
        local = PASS_TIME + timedelta(hours=2)
        self.assertEqual(call.call_args_list[0].args[:6], ('/KStars', 'setLocalTime', *local.timetuple()[:4]))

    def test_forgotten_when_kstars_disconnects(self):
        self.send_location(10, 10)
        self.send_time(100)
        self.client.close()
        self.assertTrue(wait_until(lambda: not self.server.is_connected))
        self.assertEqual((self.server.kstars_location, self.server.location_distance, self.server.clock_error),
                         (None,) * 3)


class TestOpenKStars(TestServer):
    def setUp(self):
        super().setUp()
        self.client.close()
        self.assertTrue(wait_until(lambda: not self.server.is_connected))
        self.is_open = False
        self.popen = self.patch(kstars.subprocess, 'Popen', side_effect=self.open_program)
        self.call = self.patch(kstars, '_call_kstars', side_effect=self.answer)
        self.patch(kstars, 'which', side_effect=lambda name: '/usr/bin/' + name)

    def patch(self, *args, **kwargs):
        patch = mock.patch.object(*args, **kwargs)
        self.addCleanup(patch.stop)
        return patch.start()

    def open_program(self, command, **kwargs):
        self.is_open = True
        return SimpleNamespace(poll=lambda: None)

    def answer(self, path, method, *args):
        assert self.is_open, 'KStars does not answer'
        if method == 'connect':
            self.assertEqual(args, ('localhost', self.server.port))
            self.connect()

    def test_opens_and_connects(self):
        self.server.open_kstars()
        self.popen.assert_called_once()
        self.assertTrue(self.server.is_connected)

    def test_uses_kstars_that_is_open(self):
        self.is_open = True
        self.server.open_kstars()
        self.popen.assert_not_called()
        self.assertTrue(self.server.is_connected)

    def test_without_kstars(self):
        with mock.patch.object(kstars, 'which', side_effect=lambda name: None if name == 'kstars' else name):
            with self.assertRaisesRegex(AssertionError, 'not installed'):
                self.server.open_kstars()
        with mock.patch.object(kstars, 'which', return_value=None):  # E.g. Windows
            with self.assertRaisesRegex(AssertionError, 'Device Manager.*{}'.format(self.server.port)):
                self.server.open_kstars()


class TestKStarsFrame(unittest.TestCase):
    """The bar in the window, with a made-up server."""
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as err:
            self.skipTest('No display: {}'.format(err))
        self.addCleanup(self.close)
        self.server = SimpleNamespace(is_connected=False, kstars_location=None, location_distance=None,
                                      clock_error=None, open_kstars=mock.Mock(), use_kstars_location=mock.Mock(),
                                      correct_kstars_clock=mock.Mock())
        self.system = SimpleNamespace(alignment=SimpleNamespace(is_located=True))
        self.frame = KStarsFrame(self.root, self.system, logging.getLogger('test'), self.server)

    def close(self):
        self.root.destroy()
        self.root = self.frame = None
        gc.collect()  # Here: Tcl crashes if its objects are deleted in the thread of a later test

    def notice(self):
        self.frame.update()
        return self.frame.notice_label['text']

    def buttons(self):
        return [button['text'] for button in self.frame.action_buttons if button.winfo_manager()]

    def test_format(self):
        self.assertEqual(format_location((-33.9, 18.4, 0)), '33.90° S, 18.40° E')
        self.assertEqual([format_seconds(s) for s in (5, 130, 7200, 86400*3)],
                         ['5 seconds', '2 minutes', '2 hours', '3 days'])

    def test_open(self):
        self.server.open_kstars.side_effect = AssertionError('KStars is not installed')
        self.frame.button.invoke()
        self.assertTrue(wait_until(lambda: self.notice() == 'KStars is not installed'))
        self.frame.action_buttons[0].invoke()
        self.assertEqual(self.notice(), '')
        self.server.is_connected = True
        self.notice()
        self.assertEqual(self.frame.button['text'], 'KStars connected')
        self.assertTrue(self.frame.button.instate(['disabled']))

    def test_other_location(self):
        self.server.is_connected, self.server.kstars_location, self.server.location_distance = True, (40, -74, 0), 7900
        self.assertIn('7,900 km', self.notice())
        self.assertEqual(self.buttons(), ['Use that of KStars', 'Keep this one'])
        self.frame.action_buttons[0].invoke()
        self.server.use_kstars_location.assert_called_once()
        self.frame.action_buttons[1].invoke()
        self.assertEqual((self.notice(), self.buttons()), ('', []))
        self.server.kstars_location = (50, 0, 0)  # Another one: ask again
        self.assertIn('50.00', self.notice())

    def test_location_was_taken(self):
        self.system.alignment.is_located = False
        self.frame.update()
        self.server.is_connected, self.server.kstars_location = True, (40, -74, 0)
        self.system.alignment.is_located = True
        self.assertIn('was taken from KStars', self.notice())
        self.frame.action_buttons[0].invoke()
        self.assertEqual(self.notice(), '')

    def test_clock(self):
        self.server.is_connected, self.server.clock_error = True, -7200
        self.assertIn('2 hours behind', self.notice())
        self.frame.action_buttons[0].invoke()
        self.assertTrue(wait_until(lambda: self.server.correct_kstars_clock.called))


class TestAutoStart(TestServer):
    auto_start = True

    def point_at_start(self):
        """Point the mount where tracking starts, to not wait for a long slew."""
        self.system.target.set_target_from_tle(TLE)
        ts = load.timescale()
        start = find_pass(EarthSatellite(*TLE, ts=ts), LOCATION, clock.now(), ts)[0]
        self.system.mount.set_position(*self.system.get_alt_az_of_target(start and Time(start))[0])

    def test_tracks_and_aborts(self):
        self.point_at_start()
        self.assertEqual(self.track()['SAT_TRACK'], 'On')
        self.assertTrue(self.system.control_loop_thread.is_running)
        with self.assertRaisesRegex(IndiError, 'already tracking'):
            self.client.set_and_wait(DEVICE, 'SAT_TRACKING_STAT', {'SAT_TRACK': 'On'}, ok_states=('Busy',))
        self.assertTrue(wait_until(lambda: self.system.control_loop_thread.state_cache['mode'] is not None, 60))
        self.abort()
        self.assertFalse(self.system.is_busy)
        self.assertEqual(self.client.get(DEVICE, 'SAT_TRACKING_STAT')['SAT_HALT'], 'On')
        position = self.system.mount.get_alt_az()
        time.sleep(.5)
        self.assertEqual(self.system.mount.get_alt_az(), position)

    def test_goto_tracks_a_star_and_aborts(self):
        self.client.wait_for_property(DEVICE, 'EQUATORIAL_EOD_COORD')
        self.system.mount.set_position(40, 120)
        goal = self.server.get_ra_dec()
        self.system.mount.set_position(35, 110)
        self.goto(*goal)
        self.assertTrue(self.system.control_loop_thread.is_running)
        self.assertTrue(wait_until(lambda: self.system.control_loop_thread.state_cache['mode'] == 'OL', 20))
        self.assertTrue(wait_until(lambda: self.client.get(DEVICE, 'SAT_TRACKING_STAT')['SAT_TRACK'] == 'On'))
        time.sleep(1)
        position = self.server.get_ra_dec()
        self.assertAlmostEqual(position[0], goal[0], delta=.005)
        self.assertAlmostEqual(position[1], goal[1], delta=.05)
        self.abort()
        self.assertFalse(self.system.control_loop_thread.is_running)

    def test_reaches_a_satellite_that_is_already_up(self):
        """The mount slews to where the satellite will be, not to where it was when asked."""
        self.system.target.set_target_from_tle(TLE)
        alt, az = self.system.get_alt_az_of_target()[0]
        self.system.mount.set_position(alt, az + 25)
        self.track()
        self.assertTrue(wait_until(lambda: self.system.control_loop_thread.state_cache['mode'] is not None, 40))
        error = np.array(self.system.mount.get_alt_az()) - self.system.get_alt_az_of_target()[0]
        self.assertLess(np.abs((error + 180) % 360 - 180).max(), .5)

    def test_abort_during_slew(self):
        self.system.mount.set_position(30, -100)
        self.system.mount.max_rate = (1, 1)
        self.track()
        self.assertTrue(wait_until(lambda: self.system.control_loop_thread._slewing_to_start))
        time.sleep(.3)
        t0 = time.time()
        self.abort()
        self.assertLess(time.time() - t0, 2)
        self.assertFalse(self.system.is_busy)

    def test_abort_while_waiting_for_the_pass(self):
        clock.set_time(PASS_TIME - timedelta(minutes=10))
        self.point_at_start()
        self.track()
        self.assertIsNotNone(self.system.target.start_time)
        self.assertTrue(wait_until(lambda: not self.system.control_loop_thread._slewing_to_start
                                   and not self.system.mount.is_moving, 30))
        self.assertTrue(self.system.control_loop_thread.is_running)
        t0 = time.time()
        self.abort()
        self.assertLess(time.time() - t0, 2)
        self.assertFalse(self.system.is_busy)

    def test_does_not_start_hours_early(self):
        clock.set_time(PASS_TIME - timedelta(minutes=50))
        self.assertEqual(self.track()['SAT_TRACK'], 'Off')
        self.assertTrue(self.system.target.has_target)
        self.assertFalse(self.system.is_busy)

    def test_reports_tracking_started_and_stopped_in_openpogs(self):
        self.point_at_start()
        self.system.start_tracking()
        self.client.wait_for(DEVICE, 'SAT_TRACKING_STAT', lambda v: v['SAT_TRACK'] == 'On')
        self.system.stop()
        self.client.wait_for(DEVICE, 'SAT_TRACKING_STAT', lambda v: v['SAT_HALT'] == 'On')


del TestServer  # Only a base class

if __name__ == '__main__':
    unittest.main()
