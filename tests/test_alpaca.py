"""Tests of the Alpaca client, the Alpaca mount and camera drivers, and the Alpaca server.

Most tests use the Alpaca simulator server (tests/alpaca_sim_server.py) in this process, serving the simulated mount
and test cameras, so they run without anything installed. TestAscomSimulators runs against ASCOM's Alpaca simulators
($ASCOM_ALPACA_SIMULATORS, see tests/ascom_simulators.py) and is skipped without them.
"""

import http.client
import json
import logging
from unittest import mock
import socket
import struct
import time
import unittest
from threading import Event

import numpy as np

import openpogs
from openpogs.hardware.alpaca import AlpacaMount, AlpacaCamera, continuous_limit, parse_fits_time
from openpogs.hardware.alpaca_client import (AlpacaClient, AlpacaError, parse_identity, decode_imagebytes,
                                           encode_imagebytes, encode_imagebytes_error, management, find_device,
                                           discover, NOT_CONNECTED, INVALID_VALUE, NOT_IMPLEMENTED)
from .alpaca_sim_server import (AlpacaServer, TelescopeDevice, CameraDevice, fits_time,
                                simulator_server)
from openpogs.sim.clock import SimClock
from . import ascom_simulators

logging.disable(logging.INFO)  # Keep test output readable

TLE = ('1 25544U 98067A   26290.50000000  .00010000  00000+0  18000-3 0  9990',
       '2 25544  51.6400 120.0000 0004000  90.0000 270.0000 15.50000000400000')


def wait_until(condition, timeout=5.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if condition():
            return True
        time.sleep(0.01)
    return False


def sim_mount(**kwargs):
    mount = openpogs.Mount(model='sim', identity='mount', auto_init=False)
    mount.command_delay = 0
    mount.start_alt_az = (30.0, 100.0)
    for key, value in kwargs.items():
        setattr(mount, key, value)
    mount.initialize()
    return mount


def spot_source(spot=(300.0, 200.0), flux=5000.0, calls=None):
    """An exposure source drawing one Gaussian spot at sensor pixel spot (x, y) on a background of 100."""
    def source(t_start, duration, x, y, width, height):
        if calls is not None:
            calls.append((t_start, duration, x, y, width, height))
        yy, xx = np.mgrid[y:y + height, x:x + width]
        return 100 + flux * np.exp(-((xx - spot[0]) ** 2 + (yy - spot[1]) ** 2) / (2 * 1.5 ** 2))
    return source


class TestImageBytes(unittest.TestCase):
    def test_round_trip(self):
        rng = np.random.default_rng(1)
        for dtype in (np.uint16, np.int32, np.uint8, np.int16, np.float32, np.float64, np.uint32):
            for shape in ((5, 7), (4, 6, 3)):
                image = (rng.random(shape) * 200).astype(dtype)
                decoded = decode_imagebytes(encode_imagebytes(image, 3, 4))
                self.assertEqual(decoded.dtype, np.dtype(dtype))
                np.testing.assert_array_equal(decoded, image)

    def test_element_order_is_x_major_with_y_fastest(self):
        # Alpaca's array is [x][y]; ImageBytes sends it with the y index varying fastest
        width, height = 3, 2
        values = [10 * x + y for x in range(width) for y in range(height)]
        header = struct.pack('<iiIIiiiiiii', 1, 0, 0, 0, 44, 2, 8, 2, width, height, 0)
        image = decode_imagebytes(header + struct.pack('<{}H'.format(len(values)), *values))
        self.assertEqual(image.shape, (height, width))
        for x in range(width):
            for y in range(height):
                self.assertEqual(image[y, x], 10 * x + y)

    def test_header(self):
        data = encode_imagebytes(np.zeros((2, 3), np.uint16), 7, 9)
        self.assertEqual(struct.unpack_from('<iiIIiiiiiii', data), (1, 0, 7, 9, 44, 2, 8, 2, 3, 2, 0))

    def test_error_message(self):
        with self.assertRaises(AlpacaError) as context:
            decode_imagebytes(encode_imagebytes_error(0x40B, 'No image'))
        self.assertEqual(context.exception.number, 0x40B)
        self.assertIn('No image', str(context.exception))

    def test_malformed(self):
        with self.assertRaises(AlpacaError):
            decode_imagebytes(b'short')
        data = bytearray(encode_imagebytes(np.zeros((2, 3), np.uint16)))
        with self.assertRaises(AlpacaError):
            decode_imagebytes(bytes(data[:-2]))
        data[0] = 2
        with self.assertRaises(AlpacaError):
            decode_imagebytes(bytes(data))


class TestParsing(unittest.TestCase):
    def test_identity(self):
        self.assertEqual(parse_identity('192.168.1.5'), (0, '192.168.1.5', 11111))
        self.assertEqual(parse_identity('1@192.168.1.5:32323'), (1, '192.168.1.5', 32323))
        self.assertEqual(parse_identity('Telescope Simulator@laptop2:32323'),
                         ('Telescope Simulator', 'laptop2', 32323))
        self.assertEqual(parse_identity(':5555'), (0, 'localhost', 5555))
        self.assertEqual(parse_identity('2@[::1]:11111'), (2, '::1', 11111))
        with self.assertRaises(ValueError):
            parse_identity('0@host:port')

    def test_fits_time(self):
        self.assertAlmostEqual(parse_fits_time('2026-10-18T12:00:00.250'), 1792324800.25)
        self.assertAlmostEqual(parse_fits_time('2026-10-18T12:00:00.2500000Z'), 1792324800.25)
        self.assertIsNone(parse_fits_time('yesterday'))
        self.assertEqual(parse_fits_time(fits_time(1792324800.125)), 1792324800.125)

    def test_continuous_limit(self):
        self.assertEqual(continuous_limit([(0, 6.667), (10, 20)]), 6.667)
        self.assertEqual(continuous_limit([(0, 2), (1, 4), (4, 5)]), 5)
        self.assertEqual(continuous_limit([(0.5, 3)]), 3)

    def test_allowed_rate(self):
        ranges = [(0.0, 6.667), (10.0, 20.0)]
        self.assertEqual(AlpacaMount.allowed_rate(1.5, ranges), 1.5)
        self.assertEqual(AlpacaMount.allowed_rate(-7.0, ranges), -6.667)
        self.assertEqual(AlpacaMount.allowed_rate(9.0, ranges), 10.0)
        slow = [(0.5, 4.0)]
        self.assertEqual(AlpacaMount.allowed_rate(0.2, slow), 0.0)  # Nearer to stopped than to the slowest rate
        self.assertEqual(AlpacaMount.allowed_rate(-0.3, slow), -0.5)
        self.assertEqual(AlpacaMount.allowed_rate(0.0, slow), 0.0)


class ServerTestCase(unittest.TestCase):
    """A server with a simulated mount (telescope 0) and a camera drawing a spot (camera 0)."""
    camera_options = {}
    server_options = {}

    def setUp(self):
        self.mount = sim_mount()
        self.addCleanup(self.mount.deinitialize)
        self.telescope = self.make_telescope()
        self.camera = self.make_camera()
        self.server = AlpacaServer([self.telescope, self.camera], port=0, **self.server_options)
        self.addCleanup(self.server.close)
        self.address = '127.0.0.1:{}'.format(self.server.port)

    def make_telescope(self):
        return TelescopeDevice(self.mount, location=(37.98, 23.73, 100))

    def make_camera(self):
        self.source_calls = []
        options = dict(name='Spot Camera', max_bin=4)
        options.update(self.camera_options)
        return CameraDevice(spot_source(calls=self.source_calls), (640, 480), **options)

    def raw(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.port, timeout=5)
        try:
            hdrs = dict(headers or {})
            if body is not None:
                hdrs['Content-Type'] = 'application/x-www-form-urlencoded'
            conn.request(method, path, body=body, headers=hdrs)
            response = conn.getresponse()
            return response.status, response.getheader('Content-Type'), response.read()
        finally:
            conn.close()


class TestServerAndClient(ServerTestCase):
    def test_management(self):
        self.assertEqual(management('127.0.0.1', self.server.port, 'apiversions'), [1])
        self.assertIn('ServerName', management('127.0.0.1', self.server.port, 'v1/description'))
        devices = management('127.0.0.1', self.server.port)
        self.assertEqual([(d['DeviceType'], d['DeviceNumber']) for d in devices], [('Telescope', 0), ('Camera', 0)])
        self.assertEqual(find_device('127.0.0.1', self.server.port, 'camera', 'spot camera'), (0, 'Spot Camera'))
        self.assertEqual(find_device('127.0.0.1', self.server.port, 'telescope', 0)[0], 0)
        with self.assertRaises(AlpacaError) as context:
            find_device('127.0.0.1', self.server.port, 'camera', 3)
        self.assertIn('Spot Camera', str(context.exception))

    def test_find_devices(self):
        self.assertEqual(AlpacaMount.find_devices(self.address), ['OpenPOGS Simulated Mount@' + self.address])
        self.assertEqual(AlpacaCamera.find_devices(self.address), ['Spot Camera@' + self.address])
        with mock.patch('openpogs.hardware.alpaca.discover', return_value=[('127.0.0.1', self.server.port)] * 2), \
                mock.patch('openpogs.hardware.alpaca.DEFAULT_PORT', self.server.port):  # One server, three times
            self.assertEqual(AlpacaCamera.find_devices(), ['Spot Camera@' + self.address])
        self.server.close()
        with self.assertRaisesRegex(AssertionError, 'No Alpaca server found on ' + self.address):
            AlpacaMount.find_devices(self.address)

    def test_get_put_and_errors(self):
        client = AlpacaClient('127.0.0.1', self.server.port, 'telescope', 0)
        self.addCleanup(client.close)
        self.assertEqual(client.get('Name'), 'OpenPOGS Simulated Mount')
        with self.assertRaises(AlpacaError) as context:
            client.get('Altitude')
        self.assertEqual(context.exception.number, NOT_CONNECTED)
        client.put('Connect')
        self.assertTrue(client.get('Connected'))
        self.assertAlmostEqual(client.get('Altitude'), 30.0, places=3)
        with self.assertRaises(AlpacaError) as context:
            client.put('MoveAxis', Axis=0, Rate=99.0)
        self.assertEqual(context.exception.number, INVALID_VALUE)
        with self.assertRaises(AlpacaError) as context:
            client.put('Park')
        self.assertEqual(context.exception.number, NOT_IMPLEMENTED)
        with self.assertRaises(AlpacaError) as context:
            client.get('NoSuchMember')
        self.assertEqual(context.exception.status, 400)
        self.assertIsNone(context.exception.number)
        self.assertLess(client.round_trip, 0.5)

    def test_parameter_name_case(self):
        client = AlpacaClient('127.0.0.1', self.server.port, 'telescope', 0)
        self.addCleanup(client.close)
        client.put('Connected', Connected=True)
        self.assertEqual(client.get('AxisRates', aXiS=1), [{'Minimum': 0.0, 'Maximum': 6.0}])  # GET: any case
        with self.assertRaises(AlpacaError) as context:
            client.put('MoveAxis', axis=0, rate=1.0)  # PUT: exact case only
        self.assertEqual(context.exception.status, 400)

    def test_transaction_ids(self):
        status, _, data = self.raw('GET', '/api/v1/telescope/0/name?ClientID=5&ClientTransactionID=1234')
        first = json.loads(data)
        self.assertEqual((status, first['ClientTransactionID'], first['ErrorNumber']), (200, 1234, 0))
        _, _, data = self.raw('PUT', '/api/v1/telescope/0/connected', 'Connected=true&ClientTransactionID=77')
        second = json.loads(data)
        self.assertEqual(second['ClientTransactionID'], 77)
        self.assertNotIn('Value', second)
        self.assertGreater(second['ServerTransactionID'], first['ServerTransactionID'])
        _, _, data = self.raw('GET', '/api/v1/telescope/0/name')
        self.assertEqual(json.loads(data)['ClientTransactionID'], 0)
        _, _, data = self.raw('GET', '/api/v1/telescope/0/name?clienttransactionid=12')  # GET: any case
        self.assertEqual(json.loads(data)['ClientTransactionID'], 12)
        _, _, data = self.raw('PUT', '/api/v1/telescope/0/connected', 'Connected=true&clienttransactionid=12')
        self.assertEqual(json.loads(data)['ClientTransactionID'], 0)  # PUT: exact case only

    def test_bad_requests(self):
        self.telescope.connected = True
        for path in ('/api/v1/telescope/5/name', '/api/v1/focuser/0/name', '/api/v1/telescope/0', '/whatever',
                     '/api/v1/telescope/0/axisrates', '/api/v1/TELESCOPE/0/name', '/api/v1/telescope/0/Name',
                     '/API/v1/telescope/0/name', '/management/V1/configureddevices'):
            status, content_type, _ = self.raw('GET', path)
            self.assertEqual(status, 400, path)
            self.assertTrue(content_type.startswith('text/plain'))
        status, _, _ = self.raw('PUT', '/api/v1/telescope/0/connected', 'Connected=maybe')
        self.assertEqual(status, 400)
        status, _, _ = self.raw('PUT', '/api/v1/telescope/0/name', 'Name=x')
        self.assertEqual(status, 400)

    def test_device_failure_is_a_driver_error(self):
        def fail(p):
            raise ValueError('broken')
        self.telescope.get_altitude = fail
        client = AlpacaClient('127.0.0.1', self.server.port, 'telescope', 0)
        self.addCleanup(client.close)
        client.put('Connected', Connected=True)
        with self.assertRaises(AlpacaError) as context:
            client.get('Altitude')
        self.assertEqual(context.exception.number, 0x500)
        self.assertIn('broken', str(context.exception))

    def test_connection_kept_open_and_reopened(self):
        client = AlpacaClient('127.0.0.1', self.server.port, 'telescope', 0)
        self.addCleanup(client.close)
        client.get('Name')
        sock = client._connection._conn.sock
        client.get('Name')
        self.assertIs(client._connection._conn.sock, sock)  # Same TCP connection
        self.assertEqual(sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY), 1)
        sock.shutdown(socket.SHUT_RDWR)  # The connection drops: the next request opens a new one
        self.assertEqual(client.get('Name'), 'OpenPOGS Simulated Mount')

    def test_no_server(self):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        with self.assertRaises(AlpacaError) as context:
            AlpacaClient('127.0.0.1', port, 'telescope', 0, timeout=1).get('Name')
        self.assertIsNone(context.exception.status)

    def test_discovery(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(('127.0.0.1', 0))
            udp_port = s.getsockname()[1]
        server = AlpacaServer([], port=0, discovery=udp_port)
        self.addCleanup(server.close)
        self.assertIn(('127.0.0.1', server.port), discover(0.5, udp_port, '127.0.0.1'))


class TestAlpacaMount(ServerTestCase):
    def make(self, identity=None):
        mount = openpogs.Mount(model='alpaca', identity=identity or '0@' + self.address)
        self.addCleanup(lambda: mount.is_init and mount.deinitialize())
        return mount

    def test_connect(self):
        mount = self.make('OpenPOGS simulated mount@' + self.address)
        self.assertIsInstance(mount, AlpacaMount)
        self.assertEqual(mount.identity, '0@' + self.address)
        self.assertTrue(self.telescope.connected)
        self.assertEqual(mount.alignment_mode, 'altaz')
        self.assertEqual(mount.rate_limit, (6.0, 6.0))
        self.assertEqual(mount.max_rate, (4.0, 4.0))
        self.assertEqual(mount.axis_rates, ([(0.0, 6.0)], [(0.0, 6.0)]))
        self.assertEqual(mount.get_alt_az(), (30.0, 100.0))

    def test_unknown_device(self):
        with self.assertRaises(AssertionError):
            self.make('2@' + self.address)
        with self.assertRaises(AssertionError):
            self.make('Nonexistent@' + self.address)

    def test_rates_move_the_axes(self):
        mount = self.make()
        mount.set_rate_alt_az(1.0, -2.0)
        self.assertEqual(self.telescope._rates, [-2.0, 1.0])  # Axis 0 azimuth, axis 1 altitude
        self.assertEqual((self.mount.state_cache['alt_rate'], self.mount.state_cache['azi_rate']), (1.0, -2.0))
        time.sleep(0.5)
        alt, az = mount.get_alt_az()
        true_alt, true_az = self.mount.get_alt_az()
        self.assertAlmostEqual(alt, true_alt, delta=0.01)
        self.assertAlmostEqual(az, true_az, delta=0.02)
        self.assertAlmostEqual(alt - 30, 0.5, delta=0.05)
        mount.stop()
        self.assertEqual(self.telescope._rates, [0.0, 0.0])

    def test_position_is_moved_on_to_one_moment(self):
        mount = self.make()
        mount.set_rate_alt_az(3.0, 3.0)
        time.sleep(0.1)
        for _ in range(20):
            alt, az = mount.get_alt_az()
            true_alt, true_az = self.mount.get_alt_az()  # Right after: within a millisecond or so
            self.assertLess(abs(alt - true_alt), 0.01)
            self.assertLess(abs(az - true_az), 0.01)
            self.assertLess(abs((alt - 30) - (az - 100)), 0.006)  # Both read for the same moment

    def test_rate_signs(self):
        mount = self.make()
        mount.rate_signs = (-1, 1)
        mount.set_rate_alt_az(1.0, 1.0)
        self.assertEqual(self.telescope._rates, [1.0, -1.0])
        with self.assertRaises(AssertionError):
            mount.rate_signs = (0, 1)

    def test_rate_controlled_slew(self):
        mount = self.make()
        mount.move_to_alt_az(30.2, 99.8)
        self.assertAlmostEqual(self.mount.get_alt_az()[0], 30.2, delta=0.01)
        self.assertAlmostEqual(self.mount.get_alt_az()[1], 99.8, delta=0.01)
        self.assertFalse(mount.is_moving)

    def test_slew_rate_commands_are_paced(self):
        """A slew sends rates at 5 Hz, not as fast as the server answers: each may take the mount tens of
        milliseconds."""
        mount = self.make()
        sent = []
        send = mount._set_rate_alt_az
        mount._set_rate_alt_az = lambda alt, azi: (sent.append(time.time()), send(alt, azi))[1]
        t0 = time.time()
        mount.move_to_alt_az(30.2, 101.0)
        elapsed = time.time() - t0
        self.assertAlmostEqual(self.mount.get_alt_az()[1], 101.0, delta=0.01)
        self.assertLessEqual(len(sent), elapsed / mount.slew_update_period + 3)

    def test_mount_goto(self):
        mount = self.make()
        mount.move_to_alt_az(30.2, 100.1, block=False, rate_control=False)
        self.assertTrue(mount.is_moving)
        mount.wait_for_move_to(timeout=20)
        self.assertFalse(mount.is_moving)
        self.assertAlmostEqual(mount.get_alt_az()[0], 30.2, delta=0.01)

    def test_deinitialize_stops(self):
        mount = self.make()
        mount.set_rate_alt_az(1.0, 1.0)
        mount.deinitialize()
        self.assertEqual(self.telescope._rates, [0.0, 0.0])

    def test_errors_are_assertion_errors(self):
        mount = self.make()
        self.server.close()
        with self.assertRaises(AssertionError):
            mount.get_alt_az()
        with self.assertRaises(AssertionError):
            mount.set_rate_alt_az(0.1, 0.1)


class TestAlpacaMountVariants(ServerTestCase):
    """Mounts that report different capabilities."""
    def make_telescope(self):
        device = TelescopeDevice(self.mount)
        self.calls = []
        variant = self.variant
        if variant == 'gaps':
            device.get_axisrates = lambda p: [{'Minimum': 0.0, 'Maximum': 6.667}, {'Minimum': 10.0, 'Maximum': 20.0}]
            device.max_axis_rate = 20.0
        elif variant == 'equatorial':
            device.get_alignmentmode = lambda p: 2
        elif variant == 'no_moveaxis':
            device.get_canmoveaxis = lambda p: p.int('Axis') == 0
        elif variant == 'parked_tracking':
            state = {'parked': True, 'tracking': True}
            device.get_atpark = lambda p: state['parked']
            device.get_tracking = lambda p: state['tracking']
            device.get_cansettracking = lambda p: True
            device.put_unpark = lambda p: (self.calls.append('unpark'), state.update(parked=False))
            device.put_tracking = lambda p: (self.calls.append(('tracking', p.bool('Tracking'))),
                                             state.update(tracking=p.bool('Tracking')))
        elif variant == 'version3':
            device.interface_version = 3
            device.put_connect = lambda p: self.fail('Connect() is for interface version 4')
        return device

    def make(self, variant):
        self.variant = variant
        ServerTestCase.setUp(self)
        return openpogs.Mount(model='alpaca', identity='0@' + self.address, auto_init=False)

    def setUp(self):
        pass

    def test_rate_ranges_with_gaps(self):
        mount = self.make('gaps')
        mount.initialize()
        self.addCleanup(mount.deinitialize)
        self.assertAlmostEqual(mount.rate_limit[0], 6.667)
        with self.assertRaises(ValueError):
            mount.max_rate = 8

    def test_equatorial_mount_refused(self):
        mount = self.make('equatorial')
        with self.assertRaises(RuntimeError) as context:
            mount.initialize()
        self.assertIn('germanpolar', str(context.exception))

    def test_mount_without_moveaxis_refused(self):
        mount = self.make('no_moveaxis')
        with self.assertRaises(RuntimeError) as context:
            mount.initialize()
        self.assertIn('CanMoveAxis', str(context.exception))

    def test_unparks_and_stops_tracking(self):
        mount = self.make('parked_tracking')
        mount.initialize()
        self.addCleanup(mount.deinitialize)
        self.assertEqual(self.calls, ['unpark', ('tracking', False)])

    def test_older_interface_connects_with_connected(self):
        mount = self.make('version3')
        mount.initialize()
        self.addCleanup(mount.deinitialize)
        self.assertEqual(mount.interface_version, 3)
        self.assertTrue(self.telescope.connected)


class CameraTestCase(ServerTestCase):
    def make(self, identity=None, **settings):
        camera = openpogs.Camera(model='alpaca', identity=identity or '0@' + self.address)
        self.addCleanup(lambda: camera.is_init and camera.deinitialize())
        for key, value in settings.items():
            setattr(camera, key, value)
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


class TestAlpacaCamera(CameraTestCase):
    def test_connect(self):
        camera = self.make('spot camera@' + self.address)
        self.assertIsInstance(camera, AlpacaCamera)
        self.assertEqual(camera.identity, '0@' + self.address)
        self.assertEqual(camera.size_max, (640, 480))
        self.assertEqual(camera.size_readout, (640, 480))
        self.assertEqual(camera.exposure_time_limit, (0.1, 3600000.0))

    def test_frames_and_timestamps(self):
        camera = self.make(exposure_time=20)
        frames = self.collect(camera, 5)
        for image, timestamp, info in frames:
            self.assertEqual(image.shape, (480, 640))
            self.assertEqual(image.dtype, np.uint16)
            self.assertEqual(info['timestamp_source'], 'LastExposureStartTime')
            self.assertAlmostEqual(info['exposure'], 0.02)
            self.assertAlmostEqual(timestamp.timestamp(), info['start'] + 0.01, places=3)
        starts = [call[0] for call in self.source_calls]
        for _, timestamp, _ in frames:  # Mid-exposure of an exposure the server really took (ms resolution)
            self.assertLess(min(abs(timestamp.timestamp() - 0.01 - s) for s in starts), 0.002)

    def test_spot_position_and_orientation(self):
        for imagebytes in (True, False):
            with self.subTest(imagebytes=imagebytes):
                self.server.imagebytes = imagebytes
                camera = self.make(exposure_time=10)
                image = camera.get_next_image()
                self.assertEqual(np.unravel_index(np.argmax(image), image.shape), (200, 300))  # Row y, column x
                camera.deinitialize()

    def test_region_of_interest_and_binning(self):
        camera = self.make(exposure_time=10)
        camera.size_readout = (200, 100)
        self.assertEqual(self.camera.frame, [220, 190, 200, 100])
        image = camera.get_next_image()
        self.assertEqual(image.shape, (100, 200))
        self.assertEqual(np.unravel_index(np.argmax(image), image.shape), (200 - 190, 300 - 220))
        camera.binning = 2  # Keeps the sensor area: 100 x 50 binned pixels
        self.assertEqual(camera.size_readout, (100, 50))
        self.assertEqual(camera.size_max, (320, 240))
        image = camera.get_next_image()
        self.assertEqual(image.shape, (50, 100))
        self.assertEqual(np.unravel_index(np.argmax(image), image.shape), (5, 40))
        self.assertAlmostEqual(np.median(image), 400, delta=1)  # Sum of 2 x 2 pixels
        self.assertEqual(self.source_calls[-1][2:], (220, 190, 200, 100))  # Same sensor pixels
        with self.assertRaises(AssertionError):
            camera.binning = 5
        with self.assertRaises(ValueError):
            camera.size_readout = (400, 100)

    def test_settings(self):
        camera = self.make()
        with self.assertRaises(AssertionError):
            camera.exposure_time = 0.01
        camera.gain = 40
        self.assertEqual(camera.gain, 40)
        self.assertEqual(self.camera.gain, 40)
        with self.assertRaises(AssertionError):
            camera.gain = 400
        self.assertEqual(set(camera.available_properties) >= {'exposure_time', 'gain', 'binning', 'size_readout'},
                         True)

    def test_frame_rate_cap(self):
        camera = self.make(exposure_time=5, frame_rate=10)
        frames = self.collect(camera, 6)
        times = [f[1].timestamp() for f in frames]
        self.assertAlmostEqual(np.median(np.diff(times)), 0.1, delta=0.02)

    def test_changing_exposure_while_running(self):
        camera = self.make(exposure_time=10)
        camera.start()
        time.sleep(0.2)
        camera.exposure_time = 30
        time.sleep(0.2)
        image = camera.get_next_image()
        camera.stop()
        self.assertIsNotNone(image)
        self.assertAlmostEqual(camera.last_frame_info['exposure'], 0.03)

    def test_stop_and_start_again(self):
        camera = self.make(exposure_time=10)
        for _ in range(10):  # Stopping at any moment of the exposure cycle leaves the camera ready to start again
            camera.start()
            time.sleep(np.random.uniform(0.01, 0.05))
            camera.stop()
            self.assertNotIn(self.camera.state, (self.camera.EXPOSING, self.camera.READING))
        self.assertIsNotNone(camera.get_next_image(timeout=2))

    def test_stop_aborts_a_long_exposure(self):
        camera = self.make(exposure_time=5000)
        camera.start()
        time.sleep(0.2)
        t0 = time.time()
        camera.stop()
        self.assertLess(time.time() - t0, 1)

    def test_failed_exposure_is_retried(self):
        camera = self.make(exposure_time=10)
        source, failures = self.camera.source, [1]
        def flaky(*args):
            if failures:
                failures.pop()
                raise RuntimeError('readout failed')
            return source(*args)
        self.camera.source = flaky
        t0 = time.time()
        with self.assertLogs('alpaca_sim_server', 'ERROR'), \
                self.assertLogs('openpogs.hardware.Camera', 'WARNING'):
            image = camera.get_next_image(timeout=5)
        self.assertIsNotNone(image)
        self.assertLess(time.time() - t0, 4)

    def test_pypogs_tracker_follows_the_spot(self):
        from openpogs.tracking import TrackingThread
        camera = self.make(exposure_time=20, plate_scale=2.0)
        tracker = TrackingThread(camera=camera)
        camera.start()
        tracker.start()
        self.assertTrue(wait_until(lambda: None not in tracker.track_alt_az, 5))
        alt, az = tracker.track_alt_az
        tracker.stop()
        camera.stop()
        # pypogs measures from the image centre (320, 240) with pixel centres at index + 0.5
        self.assertAlmostEqual(az, (300.5 - 320) * 2.0, delta=0.5)  # Left of centre: negative azimuth
        self.assertAlmostEqual(alt, -(200.5 - 240) * 2.0, delta=0.5)  # Above centre: positive altitude


class TestAlpacaCameraTimestamps(CameraTestCase):
    def test_whole_second_start_times_are_not_used(self):
        self.camera.get_lastexposurestarttime = lambda p: fits_time(self.camera.last_start)[:19]
        camera = self.make(exposure_time=10)
        camera.get_next_image()
        info = camera.last_frame_info
        self.assertEqual(info['timestamp_source'], 'request')
        self.assertLess(abs(info['start'] - self.source_calls[-1][0]), 0.01)

    def test_camera_clock_far_from_local_clock(self):
        clock = SimClock()
        clock.offset = 86400
        self.camera.clock = clock
        camera = self.make(exposure_time=10)
        camera.get_next_image()
        self.assertEqual(camera.last_frame_info['timestamp_source'], 'request')  # A day apart: not believed
        camera.clock = clock  # Local times on the same clock as the camera's
        camera.get_next_image()
        self.assertEqual(camera.last_frame_info['timestamp_source'], 'LastExposureStartTime')
        self.assertAlmostEqual(camera.last_frame_info["start"], self.source_calls[-1][0], delta=0.002)  # ms resolution


class TestAlpacaCameraColour(CameraTestCase):
    def test_colour_planes_are_summed(self):
        planes = np.stack([np.full((480, 640), v, np.uint16) for v in (10, 20, 30)], axis=2)
        self.camera.image_array = lambda: planes
        camera = self.make(exposure_time=10)
        image = camera.get_next_image()
        self.assertEqual(image.shape, (480, 640))
        self.assertTrue(np.all(image == 60))


class TestSimulatorServer(unittest.TestCase):
    """The simulated mount and satellite cameras served over Alpaca, as used by the closed-loop test."""
    def test_cameras_see_the_stars_where_the_mount_points(self):
        server, mount, coarse, fine = simulator_server(TLE, port=0, start_alt_az=(60, 30))
        self.addCleanup(server.close)
        self.addCleanup(mount.deinitialize)
        address = '127.0.0.1:{}'.format(server.port)
        alpaca_mount = openpogs.Mount(model='alpaca', identity='0@' + address)
        self.addCleanup(alpaca_mount.deinitialize)
        camera = openpogs.Camera(model='alpaca', identity='OpenPOGS Simulated Coarse Camera@' + address)
        self.addCleanup(camera.deinitialize)
        camera.exposure_time = 100
        self.assertEqual(alpaca_mount.get_alt_az(), (60.0, 30.0))
        image = camera.get_next_image()
        self.assertEqual(image.shape, (960, 1280))
        self.assertGreater(coarse.last_frame_info['stars'], 10)
        self.assertGreater(image.max(), 1000)  # Stars
        local = coarse.render_frame(coarse.clock.timestamp() - 0.1, 0.1)
        self.assertEqual(local.shape, image.shape)


@unittest.skipUnless(ascom_simulators.find_simulators(), 'ASCOM Alpaca simulators not found (ASCOM_ALPACA_SIMULATORS)')
class TestAscomSimulators(unittest.TestCase):
    """Against ASCOM's own Alpaca simulators, with the telescope in alt-az mode."""
    @classmethod
    def setUpClass(cls):
        cls.process = ascom_simulators.SimulatorsProcess()

    @classmethod
    def tearDownClass(cls):
        cls.process.close()

    def test_mount_rates(self):
        mount = openpogs.Mount(model='alpaca', identity='0@' + self.process.address)
        self.addCleanup(mount.deinitialize)
        self.assertEqual(mount.alignment_mode, 'altaz')
        self.assertEqual(mount.interface_version, 4)
        self.assertAlmostEqual(mount.rate_limit[0], 6.667, places=2)  # Ranges 0-6.667 and 10-20 deg/s
        for alt_rate, az_rate in ((0.5, 1.0), (-0.5, -1.0)):
            mount.set_rate_alt_az(alt_rate, az_rate)
            time.sleep(0.3)
            alt0, az0 = mount.get_alt_az()
            t0 = time.time()
            time.sleep(1.0)
            alt1, az1 = mount.get_alt_az()
            dt = time.time() - t0
            self.assertAlmostEqual((alt1 - alt0) / dt, alt_rate, delta=0.1 * abs(alt_rate))
            self.assertAlmostEqual(((az1 - az0 + 180) % 360 - 180) / dt, az_rate, delta=0.1 * abs(az_rate))
        mount.stop()

    def test_camera(self):
        camera = openpogs.Camera(model='alpaca', identity='0@' + self.process.address)
        self.addCleanup(camera.deinitialize)
        camera.exposure_time = 10
        image = camera.get_next_image()
        self.assertEqual(image.shape, (camera.size_readout[1], camera.size_readout[0]))
        self.assertGreater(image.std(), 0)
        info = camera.last_frame_info
        self.assertLess(abs(info['start'] - time.time()), 10)
        camera.size_readout = (256, 256)
        self.assertEqual(camera.get_next_image().shape, (256, 256))


if __name__ == '__main__':
    unittest.main()
