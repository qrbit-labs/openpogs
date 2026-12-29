"""Tests of the INDI client and the INDI camera and mount drivers.

Most tests use the fake INDI server in tests/fake_indi.py, so they run without INDI installed. TestRealIndi runs
against INDI's own simulators (indiserver, indi_simulator_ccd, indi_simulator_telescope) and is skipped if they are
not installed. TestSatTrackSimulator runs against the SatTrack Mount Simulator, a separately built INDI
driver ($INDI_SATTRACK_SIM, see tests/sattrack_sim.py), and is skipped without it.
"""

import logging
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import zlib
from threading import Event
from unittest import mock

import numpy as np

import openpogs
from openpogs.hardware import indi
from openpogs.hardware.indi import IndiCamera, IndiMount, parse_identity, equatorial_to_horizontal, hour_angle
from openpogs.profiles import apply_settings
from openpogs.sim.sky import skyfield_time
from openpogs.hardware.indi_client import IndiClient, IndiError, parse_number
from .fake_indi import FakeIndiServer, FakeCamera, FakeMount, FakeDevice, Prop
from . import sattrack_sim

logging.disable(logging.INFO)  # Keep test output readable


def wait_until(condition, timeout=5.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if condition():
            return True
        time.sleep(0.01)
    return False


class TestParsing(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual(parse_number('12.5'), 12.5)
        self.assertAlmostEqual(parse_number('12:30:00'), 12.5)
        self.assertAlmostEqual(parse_number('-0:30:00'), -0.5)
        self.assertAlmostEqual(parse_number('-12 30 36'), -12.51)
        self.assertEqual(parse_number(' 1e-3 '), 0.001)

    def test_identity(self):
        self.assertEqual(parse_identity('CCD Simulator'), ('CCD Simulator', 'localhost', 7624))
        self.assertEqual(parse_identity('ZWO CCD ASI662MC@192.168.1.5:7625'), ('ZWO CCD ASI662MC', '192.168.1.5', 7625))
        self.assertEqual(parse_identity('Cam@laptop2'), ('Cam', 'laptop2', 7624))
        with self.assertRaises(ValueError):
            parse_identity('@localhost:7624')

    def test_equatorial_to_horizontal_matches_fake_mount(self):
        mount = FakeMount(position='equatorial')
        try:
            for alt, az in ((45, 120), (10, 350), (80, 200)):
                mount.axes[:] = (alt, az)
                ra, dec = mount.radec()
                result = equatorial_to_horizontal(ra, dec, mount.lat, mount.lon, time.time())
                self.assertAlmostEqual(result[0], alt, delta=1e-3)
                self.assertAlmostEqual((result[1] - az + 180) % 360 - 180, 0, delta=1e-3)
        finally:
            mount._stop.set()


class TestClient(unittest.TestCase):
    def setUp(self):
        self.device = FakeDevice('Gadget')
        self.device.add(Prop('Number', 'POSITION', {'X': 1.0, 'Y': 2.0}, limits={'X': (0, 10, 1)}))
        self.device.add(Prop('Switch', 'MODE', {'A': 'On', 'B': 'Off', 'C': 'Off'}))
        self.device.add(Prop('Text', 'NAME', {'VALUE': 'hello'}))
        self.device.add(Prop('BLOB', 'DATA', {'DATA': b''}, perm='ro'))
        self.server = FakeIndiServer(self.device)
        self.addCleanup(self.server.close)
        self.client = IndiClient('127.0.0.1', self.server.port, timeout=2)
        self.client.connect()
        self.addCleanup(self.client.close)
        self.client.wait_for_property('Gadget', 'DATA')

    def test_definitions(self):
        self.assertEqual(self.client.devices(), ['Gadget'])
        self.assertEqual(self.client.properties('Gadget'), ['DATA', 'MODE', 'NAME', 'POSITION'])
        position = self.client.get('Gadget', 'POSITION')
        self.assertEqual((position.type, position.perm, position['X'], position.limits['X']), ('Number', 'rw', 1.0,
                                                                                               (0, 10, 1)))
        self.assertEqual(self.client.get('Gadget', 'NAME')['VALUE'], 'hello')

    def test_set_and_wait(self):
        vector = self.client.set_and_wait('Gadget', 'POSITION', {'X': 5})
        self.assertEqual((vector.state, vector['X'], vector['Y']), ('Ok', 5.0, 2.0))
        self.assertEqual(self.device.received if hasattr(self.device, 'received') else None, [])  # base class
        self.assertEqual(self.device.props['POSITION'].values['X'], 5.0)
        self.assertIsNotNone(vector.received)

    def test_one_of_many_switch_sends_all_elements(self):
        self.client.set_and_wait('Gadget', 'MODE', {'C': 'On'})
        self.assertEqual(self.device.props['MODE'].values, {'A': 'Off', 'B': 'Off', 'C': 'On'})

    def test_unknown_property_and_element(self):
        with self.assertRaises(IndiError):
            self.client.send('Gadget', 'NOPE', {'X': 1})
        with self.assertRaises(IndiError):
            self.client.send('Gadget', 'POSITION', {'Z': 1})

    def test_alert_raises_with_message(self):
        def refuse(name, values):
            self.device.message('[ERROR] Not allowed')
            self.device.set(name, state='Alert')
        self.device.handle_new = refuse
        with self.assertRaisesRegex(IndiError, 'Alert.*Not allowed'):
            self.client.set_and_wait('Gadget', 'POSITION', {'X': 3})

    def test_settle_waits_for_late_updates(self):
        def answer_twice(name, values):
            self.device.set(name, {'X': 0.0}, 'Alert')  # A stale echo first...
            time.sleep(0.05)
            self.device.props[name].values.update(values)
            self.device.set(name, state='Ok')  # ...then the real answer
        self.device.handle_new = answer_twice
        vector = self.client.set_and_wait('Gadget', 'POSITION', {'X': 7}, settle=0.2)
        self.assertEqual((vector.state, vector['X']), ('Ok', 7.0))

    def test_answer_by_message_only(self):
        self.device.handle_new = lambda name, values: self.device.message('[ERROR] Cannot do that')
        vector, messages = self.client.send_and_answer('Gadget', 'POSITION', {'X': 3}, timeout=2)
        self.assertEqual(messages, ['[ERROR] Cannot do that'])
        self.device.handle_new = lambda name, values: None
        with self.assertRaises(IndiError):
            self.client.send_and_answer('Gadget', 'POSITION', {'X': 3}, timeout=0.3)

    def test_blobs_plain_and_compressed(self):
        got = []
        self.client.add_callback('Gadget', 'DATA', lambda v: got.append((v['DATA'], v.formats['DATA'])))
        self.client.enable_blob('Gadget', mode='Also')
        time.sleep(0.1)
        payload = bytes(range(256)) * 100
        self.device.props['DATA'].values['DATA'] = payload
        self.device.props['DATA'].formats['DATA'] = '.bin'
        self.device.set('DATA', state='Ok')
        self.device.props['DATA'].values['DATA'] = zlib.compress(payload)
        self.device.props['DATA'].formats['DATA'] = '.bin.z'
        self.device.set('DATA', state='Ok')
        self.assertTrue(wait_until(lambda: len(got) == 2))
        self.assertEqual(got, [(payload, '.bin'), (payload, '.bin')])

    def test_blobs_only_when_enabled(self):
        got = []
        self.client.add_callback('Gadget', 'DATA', lambda v: got.append(1))
        self.device.props['DATA'].values['DATA'] = b'x'
        self.device.set('DATA', state='Ok')
        time.sleep(0.2)
        self.assertEqual(got, [])

    def test_messages_and_delete(self):
        self.device.message('hello there')
        self.assertTrue(wait_until(lambda: any(m[2] == 'hello there' for m in self.client.messages)))
        self.server.broadcast('<delProperty device="Gadget" name="NAME"/>')
        self.assertTrue(wait_until(lambda: self.client.get('Gadget', 'NAME') is None))

    def test_no_server(self):
        port = self.server.port
        self.client.close()
        self.server.close()
        with self.assertRaises(IndiError):
            IndiClient('127.0.0.1', port, timeout=1).connect()

    def test_wait_for_missing_property_times_out(self):
        with self.assertRaisesRegex(IndiError, 'Timed out'):
            self.client.wait_for_property('Gadget', 'MISSING', timeout=0.2)


class TestFindDevices(unittest.TestCase):
    def test_by_type(self):
        server = FakeIndiServer(*(FakeDevice(name) for name in ('Mount', 'Camera', 'Focuser', 'Unknown')))
        self.addCleanup(server.close)
        for device, interface in zip(server.devices.values(), ('5', '6', '8')):  # Mount and camera have a guide port
            device.add(Prop('Text', 'DRIVER_INFO', {'DRIVER_INTERFACE': interface}, perm='ro'))
        for device in server.devices.values():
            device.add(Prop('Switch', 'CONNECTION', {'CONNECT': 'Off', 'DISCONNECT': 'On'}))
        address = '127.0.0.1:{}'.format(server.port)
        self.assertEqual(IndiMount.find_devices(address), ['Mount@' + address, 'Unknown@' + address])
        self.assertEqual(IndiCamera.find_devices(address), ['Camera@' + address, 'Unknown@' + address])
        self.assertTrue(all(not device.received for device in server.devices.values()))  # Changes nothing

    def test_no_server(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        with self.assertRaisesRegex(AssertionError, 'No INDI server on this computer, port {}'.format(port)):
            IndiMount.find_devices('localhost:{}'.format(port))


class TestIndiCamera(unittest.TestCase):
    def make(self, **kwargs):
        self.ccd = FakeCamera(**kwargs)
        self.server = FakeIndiServer(self.ccd)
        self.addCleanup(self.server.close)
        camera = openpogs.Camera(model='indi', identity='Fake CCD@127.0.0.1:{}'.format(self.server.port))
        self.addCleanup(lambda: camera.is_init and camera.deinitialize())
        return camera

    def collect(self, camera, n, timeout=5):
        frames = []
        done = Event()
        def on_image(image, timestamp):
            frames.append((image, timestamp, dict(camera.last_frame_info)))
            if len(frames) >= n:
                done.set()
        camera.add_event_callback(on_image)
        camera.start()
        ok = done.wait(timeout)
        camera.stop()
        camera.remove_event_callback(on_image)
        self.assertTrue(ok, 'only {} frames'.format(len(frames)))
        return frames

    def test_connect_and_setup(self):
        camera = self.make()
        self.assertIsInstance(camera, IndiCamera)
        self.assertEqual(camera.identity, 'Fake CCD@127.0.0.1:{}'.format(self.server.port))
        self.assertEqual(self.ccd.props['CONNECTION'].values['CONNECT'], 'On')
        self.assertEqual(self.ccd.props['UPLOAD_MODE'].values['UPLOAD_CLIENT'], 'On')
        self.assertEqual((camera.size_max, camera.size_readout, camera.binning, camera.gain), ((640, 480), (640, 480),
                                                                                              1, 50.0))
        self.assertEqual(camera.exposure_time_limit, (1.0, 3600000.0))

    def test_unknown_device_or_server(self):
        self.make()
        with self.assertRaisesRegex(AssertionError, 'not found.*Fake CCD'):
            openpogs.Camera(model='indi', identity='Other@127.0.0.1:{}'.format(self.server.port))
        with self.assertRaises(AssertionError):
            openpogs.Camera(model='indi', identity='Fake CCD@127.0.0.1:1')

    def test_fast_mode_frames_and_timestamps(self):
        camera = self.make()
        camera.exposure_time = 20
        frames = self.collect(camera, 10)
        self.assertEqual(self.ccd.props['CCD_FAST_TOGGLE'].values['INDI_ENABLED'], 'Off')  # Switched off after
        starts = dict(self.ccd.exposures)
        for image, timestamp, info in frames:
            self.assertEqual(image.shape, (480, 640))
            self.assertEqual(info['timestamp_source'], 'DATE-OBS')
            # Mid-exposure, from DATE-OBS (millisecond resolution)
            self.assertAlmostEqual(timestamp.timestamp(), info['start'] + 0.01, delta=1e-6)
            self.assertTrue(any(abs(info['start'] - s) < 0.001 for s in starts))
            self.assertLess(info['latency'], 0.2)
        self.assertEqual(len([r for r in self.ccd.received if r[0] == 'CCD_EXPOSURE']), 1)  # One fast run

    def test_fast_exposure_refused_falls_back_to_loop(self):
        """INDI refuses fast exposure shorter than the upload time (ZWO ASI662MC: 0.18 s). The camera then
        takes single exposures instead of retrying fast exposure after every failure."""
        camera = self.make(upload_time=0.1)
        camera.exposure_time = 10
        t0 = time.time()
        frames = self.collect(camera, 10)
        self.assertLess(time.time() - t0, 2)  # Retrying fast exposure got one frame per retry (0.5 s each)
        self.assertEqual(len(frames), 10)
        fast_runs = [r for r in self.ccd.received if r[0] == 'CCD_FAST_TOGGLE' and r[1].get('INDI_ENABLED') == 'On']
        self.assertEqual(len(fast_runs), 1)
        self.assertEqual(camera._fast_refused, 10)  # However late the image was, as when the computer is busy
        # Still refused at the same exposure: loop mode from the start
        self.collect(camera, 3)
        self.assertEqual(len([r for r in self.ccd.received if r[0] == 'CCD_FAST_TOGGLE'
                              and r[1].get('INDI_ENABLED') == 'On']), 1)
        # Longer, but still refused, right after the previous run's abort: not mistaken for that abort
        camera.exposure_time = 50
        self.collect(camera, 5, timeout=3)
        # Longer than the upload time: fast exposure again
        camera.exposure_time = 150
        self.collect(camera, 3)
        self.assertEqual(len([r for r in self.ccd.received if r[0] == 'CCD_FAST_TOGGLE'
                              and r[1].get('INDI_ENABLED') == 'On']), 3)

    def test_lost_exposure_is_asked_for_again(self):
        """An exposure that never returns (no image, no error; seen on a ZWO ASI662MC) is aborted and
        asked for again after the exposure time plus stall_timeout, instead of stopping the camera for good."""
        camera = self.make(fast=False)
        camera.stall_timeout = 0.5
        camera.exposure_time = 10
        self.ccd.lose_next = 1
        frames = self.collect(camera, 5, timeout=4)
        self.assertEqual(len(frames), 5)
        self.assertEqual(camera.stalled_exposures, 1)

    def test_lost_exposure_in_fast_mode(self):
        camera = self.make()
        camera.stall_timeout = 0.5
        camera.exposure_time = 10
        self.ccd.lose_next = 1
        self.collect(camera, 5, timeout=4)
        self.assertEqual(camera.stalled_exposures, 1)

    def test_camera_stops_after_repeated_stalls(self):
        camera = self.make(fast=False)
        camera.stall_timeout = 0.3
        camera.exposure_time = 10
        self.ccd.lose_next = 100
        with self.assertLogs('openpogs.hardware.Camera', level='ERROR'):
            camera.start()
            self.assertTrue(wait_until(lambda: not camera.is_running, 10))
        self.assertEqual(camera.stalled_exposures, camera.max_stall_restarts + 1)

    def test_no_stall_restarts_while_stopped(self):
        camera = self.make(fast=False)
        camera.stall_timeout = 0.3
        camera.exposure_time = 10
        self.collect(camera, 2)  # Starts and stops
        time.sleep(1)
        self.assertEqual(camera.stalled_exposures, 0)

    def test_16bit_capture_format_selected(self):
        """ZWO drivers keep the capture format between runs; an 8-bit one made the spot trackers miss everything."""
        self.make(capture_formats=('ASI_IMG_RAW8', 'ASI_IMG_RAW16', 'ASI_IMG_RGB24'))
        values = self.ccd.props['CCD_CAPTURE_FORMAT'].values
        self.assertEqual(values['ASI_IMG_RAW16'], 'On')
        self.assertEqual(values['ASI_IMG_RAW8'], 'Off')

    def test_mono_capture_format_without_16bit(self):
        self.make(capture_formats=('INDI_RGB', 'INDI_MONO'))
        self.assertEqual(self.ccd.props['CCD_CAPTURE_FORMAT'].values['INDI_MONO'], 'On')

    def test_loop_mode_with_frame_rate_cap(self):
        camera = self.make(fast=False)
        camera.exposure_time = 10
        camera.frame_rate = 10
        frames = self.collect(camera, 6)
        rate = (len(frames) - 1) / (frames[-1][2]['received'] - frames[0][2]['received'])
        self.assertAlmostEqual(rate, 10, delta=1.5)
        self.assertGreaterEqual(len([r for r in self.ccd.received if r[0] == 'CCD_EXPOSURE']), 6)

    def test_spot_position_roi_and_binning(self):
        from tetra3 import get_centroids_from_image
        camera = self.make()
        x0, y0 = self.ccd.spot_xy
        for size, binning in (((640, 480), 1), ((200, 100), 1), ((100, 50), 2)):
            camera.binning = binning
            camera.size_readout = size
            self.assertEqual(camera.size_readout, size)
            image = camera.get_next_image(timeout=5)
            self.assertEqual(image.shape, size[::-1])
            (y, x), = get_centroids_from_image(image.astype(float), min_area=2)
            # The spot keeps its offset from the sensor centre (scaled by binning): readout is centred
            # (within a quarter pixel: tetra3's centroid of this small sampled spot is slightly biased)
            self.assertAlmostEqual((x - size[0] / 2) * binning, x0 - 320, delta=0.25 * binning)
            self.assertAlmostEqual((y - size[1] / 2) * binning, y0 - 240, delta=0.25 * binning)
        frame = self.ccd.props['CCD_FRAME'].values
        self.assertEqual((frame['X'], frame['Y'], frame['WIDTH'], frame['HEIGHT']), (220, 190, 200, 100))
        with self.assertRaises(ValueError):
            camera.size_readout = (1000, 10)

    def test_binning_keeps_sensor_area(self):
        camera = self.make()
        camera.size_readout = (200, 100)
        camera.binning = 2
        self.assertEqual(camera.size_readout, (100, 50))
        self.assertEqual(camera.size_max, (320, 240))
        camera.binning = 1
        self.assertEqual(camera.size_readout, (200, 100))

    def test_bottom_up_rows_and_colour(self):
        reference = self.make().get_next_image(timeout=5)
        self.server.close()
        flipped = self.make(roworder='BOTTOM-UP').get_next_image(timeout=5)
        np.testing.assert_array_equal(flipped, reference)
        self.server.close()
        colour = self.make(planes=3).get_next_image(timeout=5)
        np.testing.assert_allclose(colour.astype(int), (reference // 3 * 3).astype(int))

    def test_bayer(self):
        camera = self.make(bayer='RGGB')
        raw = camera.get_next_image(timeout=5)
        self.assertEqual(raw.shape, (480, 640))
        camera.bayer_bin = True
        binned = camera.get_next_image(timeout=5)
        self.assertEqual(binned.shape, (240, 320))
        self.assertEqual(int(binned[0, 0]), int(raw[:2, :2].astype(int).sum()))
        self.assertEqual(camera.last_frame_info['bayer'], 'RGGB')

    def test_without_date_obs_uses_arrival_time(self):
        camera = self.make(date_obs=False)
        camera.exposure_time = 50
        camera.get_next_image(timeout=5)
        info = camera.last_frame_info
        self.assertEqual(info['timestamp_source'], 'arrival')
        self.assertAlmostEqual(info['start'], info['received'] - 0.05, delta=1e-6)

    def test_failed_exposure_is_retried(self):
        camera = self.make(fast=False)
        self.ccd.fail_next = 1
        camera.exposure_time = 10
        frames = self.collect(camera, 2, timeout=5)
        self.assertEqual(len(frames), 2)

    def test_changing_exposure_while_running(self):
        """The driver's Alert for our own abort must not start a second exposure run, and images taken with the
        old exposure must not be passed on."""
        camera = self.make()
        camera.exposure_time = 30
        frames = []
        camera.add_event_callback(lambda image, timestamp: frames.append(camera.last_frame_info['exposure']))
        camera.start()
        time.sleep(0.5)
        camera.exposure_time = 10  # Restarts the fast-exposure run once
        time.sleep(0.2)  # Let that command reach the fake camera
        n_before, sent_before = len(frames), len([r for r in self.ccd.received if r[0] == 'CCD_EXPOSURE'])
        time.sleep(1.0)
        camera.stop()
        self.assertEqual(len([r for r in self.ccd.received if r[0] == 'CCD_EXPOSURE']) - sent_before, 0)
        self.assertTrue(all(e == 0.01 for e in frames[n_before + 1:]))
        self.assertGreater(len(frames) - n_before, 20)
        self.assertLess(len(frames) - n_before, 1.0 / 0.01 * 1.2)  # Not two runs at once

    def test_image_from_before_a_change_arrives_late(self):
        """An image that was on its way when the exposures were aborted must not make the driver's Alert for that abort
        look like a refusal of fast exposure."""
        for change in ('exposure_time', 'size_readout'):
            with self.subTest(change):
                camera = self.make()
                camera.exposure_time = 200
                camera.start()
                time.sleep(0.3)
                self.ccd.late_image = True
                setattr(camera, change, 100 if change == 'exposure_time' else (320, 240))
                self.assertTrue(wait_until(lambda: len(self.ccd.exposures) > 3))
                self.assertEqual(camera._mode, 'fast')
                self.assertIsNone(camera._fast_refused)
                camera.deinitialize()

    def test_exposure_limits(self):
        camera = self.make()
        with self.assertRaises(AssertionError):
            camera.exposure_time = 0.1  # 0.1 ms, below the driver's 1 ms minimum
        camera.exposure_time = 5
        self.assertEqual(camera.exposure_time, 5)

    def test_gain(self):
        camera = self.make()
        camera.gain = 120
        self.assertEqual((camera.gain, self.ccd.props['CCD_GAIN'].values['GAIN']), (120.0, 120.0))

    def test_pypogs_tracker_follows_the_spot(self):
        from openpogs.tracking import TrackingThread
        camera = self.make()
        camera.exposure_time = 20
        camera.plate_scale = 2.0
        tracker = TrackingThread(camera=camera)
        camera.start()
        tracker.start()
        self.assertTrue(wait_until(lambda: None not in tracker.track_alt_az, 5))
        alt, az = tracker.track_alt_az
        tracker.stop()
        camera.stop()
        x0, y0 = self.ccd.spot_xy
        self.assertAlmostEqual(az, (x0 - 320) * 2.0, delta=0.5)  # Right of centre: azimuth
        self.assertAlmostEqual(alt, -(y0 - 240) * 2.0, delta=0.5)  # Above centre: altitude


class TestIndiMount(unittest.TestCase):
    def make(self, **kwargs):
        self.fake = FakeMount(**kwargs)
        self.server = FakeIndiServer(self.fake)
        self.addCleanup(self.server.close)
        mount = openpogs.Mount(model='indi', identity='Fake Mount@127.0.0.1:{}'.format(self.server.port))
        self.addCleanup(lambda: mount.is_init and mount.deinitialize())
        return mount

    def test_connect_unparks_and_tracks_custom(self):
        mount = self.make()
        self.assertIsInstance(mount, IndiMount)
        values = lambda name: self.fake.props[name].values
        self.assertEqual(values('TELESCOPE_PARK')['UNPARK'], 'On')
        self.assertEqual(values('TELESCOPE_TRACK_MODE')['TRACK_CUSTOM'], 'On')
        self.assertEqual(values('TELESCOPE_TRACK_STATE')['TRACK_ON'], 'On')
        self.assertEqual(mount.position_source, 'MOUNT_AXES')
        self.assertAlmostEqual(mount.rate_limit[0], 16384 / 3600)
        self.assertEqual(mount.max_rate, (4.0, 4.0))
        np.testing.assert_allclose(mount.get_alt_az(), (45, 120), atol=1e-6)

    def test_rates_are_axis_rates_in_arcsec(self):
        mount = self.make()
        mount.set_rate_alt_az(0.5, -1.25)
        self.assertEqual(self.fake.received[-1], ('TELESCOPE_TRACK_RATE', {'TRACK_RATE_RA': -4500.0,
                                                                          'TRACK_RATE_DE': 1800.0}))
        t0, start = time.time(), np.array(mount.get_alt_az())
        time.sleep(0.5)
        moved = (np.array(mount.get_alt_az()) - start) / (time.time() - t0)
        np.testing.assert_allclose(moved, (0.5, -1.25), atol=0.01)
        # Not fake.axes, which only changes every poll_period
        np.testing.assert_allclose(self.fake.axes_at([time.time()])[0], mount.get_alt_az(), atol=0.02)

    def test_reversal_goes_through_zero(self):
        """Tracking stays on, and the axis that doesn't reverse keeps moving."""
        mount = self.make()
        mount.set_rate_alt_az(0.1, 0.2)
        self.fake.received.clear()
        mount.set_rate_alt_az(-0.1, 0.3)
        self.assertEqual(self.fake.received, [
            ('TELESCOPE_TRACK_RATE', {'TRACK_RATE_RA': 1080.0, 'TRACK_RATE_DE': 0.0}),
            ('TELESCOPE_TRACK_RATE', {'TRACK_RATE_RA': 1080.0, 'TRACK_RATE_DE': -360.0})])
        mount.set_rate_alt_az(0.1, -0.3)  # Both
        self.assertEqual(self.fake.received[2:], [
            ('TELESCOPE_TRACK_RATE', {'TRACK_RATE_RA': 0.0, 'TRACK_RATE_DE': 0.0}),
            ('TELESCOPE_TRACK_RATE', {'TRACK_RATE_RA': -1080.0, 'TRACK_RATE_DE': 360.0})])
        self.assertEqual(mount.reversals, 0)
        self.assertTrue(self.fake.tracking)

    def test_refused_reversal_switches_tracking_off_and_on(self):
        mount = self.make()
        mount.set_rate_alt_az(0.1, 0.2)
        self.fake.refuse_zero = True
        self.fake.received.clear()
        mount.set_rate_alt_az(-0.1, 0.2)
        names = [r[0] for r in self.fake.received]
        self.assertEqual(names, ['TELESCOPE_TRACK_RATE', 'TELESCOPE_TRACK_RATE', 'TELESCOPE_TRACK_STATE',
                                 'TELESCOPE_TRACK_RATE', 'TELESCOPE_TRACK_STATE', 'TELESCOPE_TRACK_RATE'])
        self.assertEqual(mount.reversals, 1)
        self.assertTrue(self.fake.tracking)
        np.testing.assert_allclose(self.fake.rates, (-360, 720))

    def test_no_workaround_when_driver_allows_reversal(self):
        mount = self.make(refuse_reversal=False)
        mount.set_rate_alt_az(0.1, 0.2)
        mount.set_rate_alt_az(-0.1, -0.2)
        self.assertEqual(mount.reversals, 0)
        np.testing.assert_allclose(self.fake.rates, (-360, -720))

    def test_position_between_driver_updates(self):
        mount = self.make(poll_period=1.0)  # The driver reports only once a second
        time.sleep(1.2)
        mount.set_rate_alt_az(0, 1.0)
        for _ in range(4):
            time.sleep(0.3)
            self.fake._advance()
            self.assertAlmostEqual(mount.get_alt_az()[1], self.fake.axes[1] - 360 * (self.fake.axes[1] > 180),
                                   delta=0.02)

    def test_slew_with_pypogs_rate_controller(self):
        mount = self.make()
        mount.move_to_alt_az(46, 121)
        np.testing.assert_allclose(mount.get_alt_az(), (46, 121), atol=0.01)
        time.sleep(0.3)
        np.testing.assert_allclose(self.fake.axes, (46, 121), atol=0.01)

    def test_slew_rate_commands_are_paced(self):
        """Each rate command goes on to the mount (a Celestron's serial line): a slew sends them at 5 Hz, not as fast
        as the server answers (thousands a second)."""
        mount = self.make()
        sent = []
        send = mount._send_rates
        mount._send_rates = lambda alt, azi: (sent.append(time.time()), send(alt, azi))[1]
        alt, azi = mount.get_alt_az()
        t0 = time.time()
        mount.move_to_alt_az(alt, azi + 5)
        elapsed = time.time() - t0
        np.testing.assert_allclose(mount.get_alt_az()[1], azi + 5, atol=0.01)
        self.assertLessEqual(len(sent), elapsed / mount.slew_update_period + 3)

    def test_equatorial_position(self):
        mount = self.make(position='equatorial')
        self.assertEqual(mount.position_source, 'EQUATORIAL_EOD_COORD')
        time.sleep(0.3)
        np.testing.assert_allclose(mount.get_alt_az(), (45, 120), atol=0.002)

    def test_connect_while_tracking(self):
        self.fake = FakeMount()
        self.fake.props['TELESCOPE_TRACK_STATE'].values.update({'TRACK_ON': 'On', 'TRACK_OFF': 'Off'})
        self.server = FakeIndiServer(self.fake)
        self.addCleanup(self.server.close)
        mount = openpogs.Mount(model='indi', identity='Fake Mount@127.0.0.1:{}'.format(self.server.port))
        self.addCleanup(mount.deinitialize)
        self.assertTrue(self.fake.tracking)
        self.assertEqual(self.fake.props['TELESCOPE_TRACK_MODE'].values['TRACK_CUSTOM'], 'On')

    def test_equatorial_mount(self):
        mount = self.make(position='hadec')
        self.fake.set_axes(-20, -30)
        mount.equatorial = True
        self.assertEqual(mount.alt_limit, (-90, 90))
        time.sleep(0.3)
        np.testing.assert_allclose(mount.get_alt_az(), (-20, -30), atol=0.002)
        for rates in ((0.3, 0.4), (-0.3, 0.4), (0.2, -0.4)):  # Reversals go through zero: tracking stays on
            mount.set_rate_alt_az(*rates)
            time.sleep(0.4)
            np.testing.assert_allclose(self.fake.rates, np.array(rates) * 3600)
            self._advance_and_compare(mount)
        self.assertEqual(mount.reversals, 0)
        self.assertNotIn(('TELESCOPE_TRACK_STATE', {'TRACK_OFF': 'On'}), self.fake.received)

    def test_equatorial_limits(self):
        mount = self.make(position='hadec')
        mount.alt_limit, mount.azi_limit = (0, 80), (-60, 60)
        mount.equatorial = True
        self.assertEqual((mount.alt_limit, mount.azi_limit), ((-90, 90), (-60, 60)))
        mount.alt_limit = (-20, 70)
        mount.equatorial = True  # Is it already
        self.assertEqual(mount.alt_limit, (-20, 70))
        mount.equatorial = False
        self.assertEqual(mount.alt_limit, (0, 80))
        # From a profile, where alt_limit is first
        self.assertEqual(apply_settings(mount, {'alt_limit': [-30, 60], 'azi_limit': [-70, 70], 'equatorial': True}), [])
        self.assertEqual((mount.alt_limit, mount.azi_limit), ((-30, 60), (-70, 70)))
        mount.equatorial = False
        self.assertEqual(mount.alt_limit, (0, 80))

    def test_equatorial_position_while_following_a_star(self):
        """INDI sends no new RA/Dec while they don't change. The hour angle must keep up with the sky, also after more
        rate commands than IndiMount remembers."""
        mount = self.make(position='hadec')
        mount.equatorial = True
        ra, dec, lon, start = 3.0, 15.0, 23.73, 1.79e9
        vectors = {'EQUATORIAL_EOD_COORD': {'RA': ra, 'DEC': dec}, 'GEOGRAPHIC_COORD': {'LONG': lon}}
        position = mock.MagicMock(received=start)
        position.__getitem__.side_effect = vectors['EQUATORIAL_EOD_COORD'].__getitem__
        vectors['EQUATORIAL_EOD_COORD'] = position

        def send_rates(alt, azi):
            mount._sent = indi.system_time()
            return True, []

        with mock.patch.object(indi, 'system_time', return_value=start) as clock, \
                mock.patch.object(mount, '_indi', vectors.__getitem__), \
                mock.patch.object(mount, '_send_rates', send_rates):
            for i in range(601):  # Two minutes at 5 Hz
                clock.return_value = start + i * 0.2
                mount.set_rate_alt_az(0, indi.SIDEREAL_RATE)
            expected = hour_angle(ra, lon, clock.return_value)
            np.testing.assert_allclose(mount.get_alt_az(), (dec, expected), atol=1e-4)
            # A last move relative to the stars, not reported yet, is added
            mount.set_rate_alt_az(0.1, 0)
            clock.return_value += 0.5
            np.testing.assert_allclose(mount.get_alt_az(), (dec + 0.05, expected), atol=1e-4)

    def _advance_and_compare(self, mount):
        now = time.time()
        np.testing.assert_allclose(mount.get_alt_az(), self.fake.axes_at(now)[0], atol=0.005)

    def test_equatorial_alignment(self):
        """An hour angle and declination in the MNT frame is the same direction as its alt/az in ENU."""
        lat, lon = 37.98, 23.73
        alignment = openpogs.System().alignment
        alignment.set_location_lat_lon(lat, lon, 100)
        alignment.set_alignment_equatorial()
        t = 1.79e9
        for ha, dec in ((0, 0), (30, 50), (-60, -20), (100, 70), (-170, 60)):
            ra = (skyfield_time(t).gast + (lon - ha) / 15) % 24
            self.assertAlmostEqual(hour_angle(ra, lon, t), ha, places=6)
            alt, az = equatorial_to_horizontal(ra, dec, lat, lon, t)
            np.testing.assert_allclose(alignment.get_mnt_altaz_from_enu_altaz((alt, az)), (dec, ha), atol=1e-6)

    def test_driver_without_track_rate(self):
        self.fake = FakeMount()
        del self.fake.props['TELESCOPE_TRACK_RATE']
        self.server = FakeIndiServer(self.fake)
        self.addCleanup(self.server.close)
        with self.assertRaisesRegex(RuntimeError, 'no TELESCOPE_TRACK_RATE'):
            openpogs.Mount(model='indi', identity='Fake Mount@127.0.0.1:{}'.format(self.server.port))

    def test_deinitialize_stops_and_switches_tracking_off(self):
        mount = self.make()
        mount.set_rate_alt_az(0.1, 0.1)
        mount.deinitialize()
        self.assertFalse(self.fake.tracking)
        np.testing.assert_allclose(self.fake.rates, (0, 0))


def _free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


@unittest.skipUnless(shutil.which('indiserver') and shutil.which('indi_simulator_ccd')
                     and shutil.which('indi_simulator_telescope'), 'INDI simulators not installed')
class TestRealIndi(unittest.TestCase):
    """Against INDI's own simulators."""

    @classmethod
    def setUpClass(cls):
        cls.port = _free_port()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.server = subprocess.Popen(['indiserver', '-p', str(cls.port), '-u', cls.tmp.name + '/indi.sock',
                                       'indi_simulator_telescope', 'indi_simulator_ccd'],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        client = IndiClient('127.0.0.1', cls.port, timeout=10)
        for _ in range(50):
            try:
                client.connect()
                break
            except IndiError:
                time.sleep(0.1)
        try:
            for device in ('Telescope Simulator', 'CCD Simulator'):
                client.wait_for_property(device, 'CONNECTION')
                client.set_and_wait(device, 'CONNECTION', {'CONNECT': 'On'}, timeout=20)
            client.wait_for_property('CCD Simulator', 'SCOPE_INFO')
            client.set_and_wait('CCD Simulator', 'SCOPE_INFO', {'FOCAL_LENGTH': 400, 'APERTURE': 80})
            client.set_and_wait('CCD Simulator', 'POLLING_PERIOD', {'PERIOD_MS': 100})
            client.wait_for_property('Telescope Simulator', 'TELESCOPE_MOUNT_TYPE')
            # Equatorial mode: there the simulator turns TRACK_RATE_RA/DE into motion of its two axes
            client.set_and_wait('Telescope Simulator', 'TELESCOPE_MOUNT_TYPE', {'EQ_GEM': 'On'}, settle=0.5)
        finally:
            client.close()

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        cls.server.wait(10)
        cls.tmp.cleanup()

    def test_find_devices(self):
        address = '127.0.0.1:{}'.format(self.port)
        self.assertEqual(IndiMount.find_devices(address), ['Telescope Simulator@' + address])
        self.assertEqual(IndiCamera.find_devices(address), ['CCD Simulator@' + address])

    def test_ccd_simulator_fast_frames(self):
        camera = openpogs.Camera(model='indi', identity='CCD Simulator@127.0.0.1:{}'.format(self.port))
        try:
            camera.size_readout = (320, 240)
            camera.exposure_time = 50
            frames = []
            camera.add_event_callback(lambda image, timestamp: frames.append((image, timestamp,
                                                                              dict(camera.last_frame_info))))
            camera.start()
            time.sleep(2)
            camera.stop()
            self.assertGreater(len(frames), 15)  # About 13-17 per second
            image, timestamp, info = frames[-1]
            self.assertEqual(image.shape, (240, 320))
            self.assertEqual(info['timestamp_source'], 'DATE-OBS')
            self.assertAlmostEqual(timestamp.timestamp(), info['start'] + 0.025, delta=1e-6)
            self.assertLess(np.median([f[2]['latency'] for f in frames]), 0.2)
            camera.size_readout = camera.size_max
            self.assertEqual(camera.size_readout, (1280, 1024))
        finally:
            camera.deinitialize()

    def test_telescope_simulator_rates_and_reversal(self):
        mount = openpogs.Mount(model='indi', identity='Telescope Simulator@127.0.0.1:{}'.format(self.port))
        try:
            self.assertEqual(mount.position_source, 'MOUNT_AXES')
            for alt, az in ((0.0, 0.1), (0.0, -0.1), (-0.1, 0.1)):
                mount.set_rate_alt_az(alt, az)
                time.sleep(0.3)
                start, t0 = np.array(mount.get_alt_az()), time.time()
                time.sleep(1.0)
                moved = (np.array(mount.get_alt_az()) - start) / (time.time() - t0)
                np.testing.assert_allclose(moved, (alt, az), atol=0.003)
            self.assertEqual(mount.reversals, 0)
            mount.stop()
        finally:
            mount.deinitialize()


@unittest.skipUnless(shutil.which('indiserver') and sattrack_sim.find_simulator(),
                     'indiserver or the SatTrack Mount Simulator ($INDI_SATTRACK_SIM) not found')
class TestSatTrackSimulator(unittest.TestCase):
    """IndiMount through indiserver with a mount driver built on INDI's own telescope base class."""

    @classmethod
    def setUpClass(cls):
        cls.server = sattrack_sim.SimulatorServer()
        cls.truth = sattrack_sim.Truth(cls.server.client)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def setUp(self):
        self.server.set('SIM_OPTIONS', {'ALLOW_REVERSAL': 'Off'})
        self.server.set('SIM_SETTINGS', {'ACCELERATION': 0, 'RATE_DELAY_MS': 0, 'RATE_STEP': 0.25})
        self.server.set('SIM_POSITION', {'ALT': 40.0, 'AZ': 100.0})
        self.mount = openpogs.Mount(model='indi', identity=self.server.identity)

    def tearDown(self):
        self.mount.deinitialize()

    def error(self):
        """pypogs' position minus the true position, arcseconds (alt, az)."""
        position = np.array(self.mount.get_alt_az())
        difference = position - self.truth.axes_at(time.time())[0]
        difference[1] = (difference[1] + 180) % 360 - 180
        return difference * 3600

    def test_connects(self):
        self.assertEqual(self.mount.position_source, 'HORIZONTAL_COORD')
        np.testing.assert_allclose(self.mount.rate_limit, (16384 / 3600,) * 2)
        np.testing.assert_allclose(self.mount.get_alt_az(), (40, 100), atol=1e-6)

    def test_signed_axis_rates(self):
        for alt_rate, az_rate in ((0.3, -0.6), (-0.2, 0.05)):
            self.mount.set_rate_alt_az(alt_rate, az_rate)
            segment = self.truth.wait_for(lambda s: s[5:7] == (alt_rate, az_rate))
            self.assertIsNotNone(segment, 'the simulator did not get the rates')
            time.sleep(0.5)
            np.testing.assert_allclose(self.error(), 0, atol=3)  # 1 ms at 0.6 deg/s is 2 arcsec
        self.assertEqual(self.mount.reversals, 0)  # INDI refuses to reverse while tracking, but not through zero

    def test_command_round_trip(self):
        """indiserver answers in several small writes; without quick acknowledgements each took 40 ms more."""
        times = []
        for i in range(20):
            t0 = time.time()
            self.mount.set_rate_alt_az(0.01 * (i % 3), 0.02)
            times.append(time.time() - t0)
        self.assertLess(np.median(times), 0.015)

    def test_reversal_allowed(self):
        self.server.set('SIM_OPTIONS', {'ALLOW_REVERSAL': 'On'})
        self.mount.set_rate_alt_az(0.1, 0.1)
        self.mount.set_rate_alt_az(-0.1, -0.1)
        self.assertIsNotNone(self.truth.wait_for(lambda s: s[5:7] == (-0.1, -0.1)))
        self.assertEqual(self.mount.reversals, 0)

    def test_extrapolation_between_position_reports(self):
        """Positions arrive once a second; in between pypogs adds the commanded rates."""
        self.mount.set_rate_alt_az(30 / 3600, -10 / 3600)
        errors = []
        for _ in range(25):
            time.sleep(0.1)
            errors.append(self.error())
        self.assertLess(np.abs(errors).max(), 0.5)

    def test_rate_step_and_delay(self):
        self.server.set('SIM_SETTINGS', {'RATE_DELAY_MS': 100, 'ACCELERATION': 2.0})
        t0 = time.time()
        self.mount.set_rate_alt_az(10.1 / 3600, 0)  # 0.25 arcsec/s steps: becomes 10.0
        segment = self.truth.wait_for(lambda s: s[5] != 0)
        self.assertAlmostEqual(segment[5] * 3600, 10.0, places=6)
        self.assertGreater(segment[0] - t0, 0.09)  # Applied after the delay
        self.assertEqual(segment[7], 2.0)

    def test_move_to_alt_az(self):
        self.mount.move_to_alt_az(42, 97)
        np.testing.assert_allclose(self.truth.axes_at(time.time())[0], (42, 97), atol=0.002)

    def test_horizontal_goto(self):
        """The driver's own GoTo (e.g. from KStars), at its 4 deg/s slew rate."""
        self.server.client.send(sattrack_sim.DEVICE, 'HORIZONTAL_COORD', {'ALT': 44.0, 'AZ': 106.0})
        self.assertTrue(wait_until(lambda: self.server.client.get(sattrack_sim.DEVICE, 'HORIZONTAL_COORD').state
                                   == 'Ok' and abs(self.truth.axes_at(time.time())[0][1] - 106) < 1e-3, 10))
        np.testing.assert_allclose(self.truth.axes_at(time.time())[0], (44, 106), atol=1e-3)


if __name__ == '__main__':
    unittest.main()
