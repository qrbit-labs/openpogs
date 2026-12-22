"""Alpaca simulator server: OpenPOGS' simulated devices as Alpaca hardware, for testing
================================================================================================

A test tool, not part of OpenPOGS itself: in real use OpenPOGS is an Alpaca *client*, and the Alpaca servers belong
to the hardware (a mount with Alpaca built in, or ASCOM Remote serving Windows drivers). This server stands in for
them: it serves OpenPOGS' simulated mount as an Alpaca telescope and simulated satellite cameras as Alpaca cameras, so
OpenPOGS' Alpaca drivers (and other Alpaca software) can be tested end to end without hardware or Windows. It plays
the part the SatTrack Mount Simulator plays for INDI. From the openpogs folder::

    python tests/alpaca_sim_server.py --tle stations.tle --satellite "ISS (ZARYA)"

serves a simulated mount (telescope 0) and simulated coarse and fine cameras (camera 0 and 1) on port 11111. In
OpenPOGS, add them with model 'alpaca' and identities '0@localhost:11111' (mount), '0@localhost:11111' (coarse
camera) and '1@localhost:11111' (fine camera). Run with --help for the options.

From Python (tests)::

    server = AlpacaServer([TelescopeDevice(mount), CameraDevice(source, size)], port=0)
    ...
    server.close()

The telescope moves with MoveAxis (and SlewToAltAzAsync); the cameras take real exposures: a SimCamera draws each
one for the exact exposure time, on the simulation clock. Images are sent as ImageBytes or JSON. The management API
and UDP discovery are included. It passes ASCOM's ConformU conformance checks (see the Alpaca section of
ARCHITECTURE.md).

Protocol reference: ASCOM Alpaca API v1 (https://ascom-standards.org/api/).
"""

# Standard imports:
import json
import socket
import sys
import uuid
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from itertools import count
from pathlib import Path
from threading import Thread, Lock, Event
from urllib.parse import urlsplit, parse_qsl

# External imports:
import numpy as np

# Internal imports (the openpogs folder on the path when run as a script):
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from openpogs.hardware.alpaca_client import (encode_imagebytes, encode_imagebytes_error, DEFAULT_PORT,  # noqa: E402
                                           DISCOVERY_PORT, NOT_IMPLEMENTED, INVALID_VALUE, VALUE_NOT_SET,
                                           NOT_CONNECTED, INVALID_OPERATION, ACTION_NOT_IMPLEMENTED)
from openpogs.sim.clock import clock as default_clock  # noqa: E402

SERVER_NAME = 'OpenPOGS Alpaca server'
MANUFACTURER = 'OpenPOGS'
VERSION = '1.0'


class DeviceError(Exception):
    """An Alpaca error to report to the client (HTTP 200 with ErrorNumber)."""
    def __init__(self, number, message):
        super().__init__(message)
        self.number, self.message = number, message


class BadRequest(Exception):
    """A malformed request (HTTP 400): missing or unreadable parameters."""


def not_implemented(member):
    raise DeviceError(NOT_IMPLEMENTED, member + ' is not implemented')


def fits_time(posix):
    """FITS-style UTC time string, as Alpaca uses for times."""
    return datetime.fromtimestamp(posix, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3]


class Params:
    """Request parameters. GET parameter names are matched ignoring case; PUT parameter names must match exactly
    (as the Alpaca API requires)."""
    def __init__(self, pairs, exact):
        self.exact = exact
        self.values = {}
        for key, value in pairs:
            self.values[key if exact else key.lower()] = value

    def raw(self, name):
        value = self.values.get(name if self.exact else name.lower())
        if value is None:
            raise BadRequest('Missing parameter ' + name)
        return value

    def float(self, name):
        try:
            value = float(self.raw(name))
        except ValueError:
            raise BadRequest('Parameter {} must be a number'.format(name)) from None
        if not np.isfinite(value):
            raise BadRequest('Parameter {} must be finite'.format(name))
        return value

    def int(self, name):
        try:
            return int(self.raw(name))
        except ValueError:
            raise BadRequest('Parameter {} must be an integer'.format(name)) from None

    def bool(self, name):
        value = self.raw(name).strip().lower()
        if value not in ('true', 'false'):
            raise BadRequest('Parameter {} must be true or false'.format(name))
        return value == 'true'


class AlpacaDevice:
    """Base for a device served over Alpaca. Members are methods get_<member> and put_<member> (lower case), called
    with the request's Params. Device-specific members raise NOT_CONNECTED until the client connects."""
    device_type = None
    interface_version = 1
    _always_available = ('connected', 'connecting', 'connect', 'disconnect', 'name', 'description', 'driverinfo',
                         'driverversion', 'interfaceversion', 'supportedactions', 'devicestate')

    def __init__(self, name, description=''):
        self.name, self.description = name, description or name
        self.unique_id = str(uuid.uuid4())
        self.number = None  # Set by the server
        self.connected = False
        self.lock = Lock()

    def handle(self, method, member, params):
        member = member.lower()
        handler = getattr(self, '{}_{}'.format(method.lower(), member), None)
        if handler is None:
            other = 'put' if method == 'GET' else 'get'
            if getattr(self, '{}_{}'.format(other, member), None) is not None:
                raise BadRequest('{} can not be used with {}'.format(member, method))
            raise LookupError(member)
        if not self.connected and member not in self._always_available:
            raise DeviceError(NOT_CONNECTED, 'Not connected')
        return handler(params)

    # Common members
    def get_connected(self, p):
        return self.connected
    def put_connected(self, p):
        value = p.bool('Connected')
        self.on_connect(value)
        self.connected = value
    def get_connecting(self, p):
        return False
    def put_connect(self, p):
        self.on_connect(True)
        self.connected = True
    def put_disconnect(self, p):
        self.on_connect(False)
        self.connected = False
    def get_name(self, p):
        return self.name
    def get_description(self, p):
        return self.description
    def get_driverinfo(self, p):
        return SERVER_NAME + ': OpenPOGS device served over ASCOM Alpaca'
    def get_driverversion(self, p):
        return VERSION
    def get_interfaceversion(self, p):
        return self.interface_version
    def get_supportedactions(self, p):
        return []
    def get_devicestate(self, p):
        return [{'Name': 'TimeStamp', 'Value': fits_time(default_clock.timestamp())}]
    def put_action(self, p):
        raise DeviceError(ACTION_NOT_IMPLEMENTED, 'No actions are supported')
    def put_commandblind(self, p):
        not_implemented('CommandBlind')
    def put_commandbool(self, p):
        not_implemented('CommandBool')
    def put_commandstring(self, p):
        not_implemented('CommandString')

    def on_connect(self, connect):
        """Called when a client sets Connected (True or False)."""


class TelescopeDevice(AlpacaDevice):
    """An OpenPOGS Mount served as an Alpaca telescope (ITelescopeV4, alt-az).

    Primary axis (0) = azimuth, secondary axis (1) = altitude. MoveAxis rates go to the mount's set_rate_alt_az;
    the allowed rates (AxisRates) are 0 to the mount's rate_limit (or max_rate if it has none), and the mount's
    max_rate is raised to that. Altitude and Azimuth are the mount's angles. RA/Dec (of date) and sidereal time are
    computed for the site location.
    """
    device_type = 'telescope'
    interface_version = 4

    def __init__(self, mount, name='OpenPOGS Simulated Mount', location=(0.0, 0.0, 0.0), clock=None):
        super().__init__(name, 'OpenPOGS {} mount'.format(mount.model))
        self.mount = mount
        self.clock = clock or default_clock
        self.site = [float(x) for x in location]
        self._rates = [0.0, 0.0]  # Axis 0 (azimuth), axis 1 (altitude), deg/s
        self._goto = False
        limit = [x for x in mount.rate_limit if x is not None]
        self.max_axis_rate = min(limit) if limit else min(mount.max_rate)
        try:
            mount.max_rate = self.max_axis_rate
        except ValueError:
            pass

    def _alt_az(self):
        alt, az = self.mount.get_alt_az()
        return alt, az % 360

    def get_alignmentmode(self, p):
        return 0
    def get_altitude(self, p):
        return self._alt_az()[0]
    def get_azimuth(self, p):
        return self._alt_az()[1]
    def get_athome(self, p):
        return False
    def get_atpark(self, p):
        return False
    def get_axisrates(self, p):
        axis = p.int('Axis')
        if axis not in (0, 1, 2):
            raise DeviceError(INVALID_VALUE, 'Axis must be 0, 1 or 2')
        return [] if axis == 2 else [{'Minimum': 0.0, 'Maximum': self.max_axis_rate}]
    def get_canmoveaxis(self, p):
        axis = p.int('Axis')
        if axis not in (0, 1, 2):
            raise DeviceError(INVALID_VALUE, 'Axis must be 0, 1 or 2')
        return axis in (0, 1)
    def get_canslewaltazasync(self, p):
        return True

    def get_declination(self, p):
        return self._radec()[1]
    def get_rightascension(self, p):
        return self._radec()[0]
    def _radec(self):
        from openpogs.sim.sky import skyfield_time, wgs84
        alt, az = self._alt_az()
        place = wgs84.latlon(self.site[0], self.site[1], elevation_m=self.site[2])
        t = skyfield_time(self.clock.timestamp())
        ra, dec, _ = place.at(t).from_altaz(alt_degrees=alt, az_degrees=az).radec(epoch=t)  # Of date
        return float(ra.hours), float(dec.degrees)
    def get_siderealtime(self, p):
        from openpogs.sim.sky import skyfield_time
        return float((skyfield_time(self.clock.timestamp()).gast + self.site[1] / 15) % 24)
    def get_declinationrate(self, p):
        return 0.0
    def get_rightascensionrate(self, p):
        return 0.0
    def get_equatorialsystem(self, p):
        return 1  # Topocentric (of date)
    def get_ispulseguiding(self, p):
        not_implemented('IsPulseGuiding')
    def get_sideofpier(self, p):
        not_implemented('SideOfPier')
    def get_sitelatitude(self, p):
        return self.site[0]
    def put_sitelatitude(self, p):
        value = p.float('SiteLatitude')
        if not -90 <= value <= 90:
            raise DeviceError(INVALID_VALUE, 'SiteLatitude must be -90 to 90')
        self.site[0] = value
    def get_sitelongitude(self, p):
        return self.site[1]
    def put_sitelongitude(self, p):
        value = p.float('SiteLongitude')
        if not -180 <= value <= 180:
            raise DeviceError(INVALID_VALUE, 'SiteLongitude must be -180 to 180')
        self.site[1] = value
    def get_siteelevation(self, p):
        return self.site[2]
    def put_siteelevation(self, p):
        value = p.float('SiteElevation')
        if not -300 <= value <= 10000:
            raise DeviceError(INVALID_VALUE, 'SiteElevation must be -300 to 10000')
        self.site[2] = value
    def get_slewing(self, p):
        return any(self._rates) or (self._goto and self.mount.is_moving)
    def get_slewsettletime(self, p):
        return 0
    def put_slewsettletime(self, p):
        if p.int('SlewSettleTime') < 0:
            raise DeviceError(INVALID_VALUE, 'SlewSettleTime must be positive')
        not_implemented('SlewSettleTime')
    def get_targetdeclination(self, p):
        raise DeviceError(VALUE_NOT_SET, 'No target set')
    def get_targetrightascension(self, p):
        raise DeviceError(VALUE_NOT_SET, 'No target set')
    def get_tracking(self, p):
        return False
    def put_tracking(self, p):
        if p.bool('Tracking'):
            not_implemented('Tracking')
    def get_trackingrate(self, p):
        return 0
    def put_trackingrate(self, p):
        if p.int('TrackingRate') not in (0, 1, 2, 3):
            raise DeviceError(INVALID_VALUE, 'Unknown tracking rate')
        not_implemented('TrackingRate')
    def get_trackingrates(self, p):
        return [0]
    def get_utcdate(self, p):
        return fits_time(self.clock.timestamp()) + 'Z'
    def put_utcdate(self, p):
        not_implemented('UTCDate')
    def get_aperturearea(self, p):
        not_implemented('ApertureArea')
    def get_aperturediameter(self, p):
        not_implemented('ApertureDiameter')
    def get_focallength(self, p):
        not_implemented('FocalLength')
    def get_guideratedeclination(self, p):
        not_implemented('GuideRateDeclination')
    def get_guideraterightascension(self, p):
        not_implemented('GuideRateRightAscension')
    def get_destinationsideofpier(self, p):
        not_implemented('DestinationSideOfPier')

    # Motion
    def put_moveaxis(self, p):
        axis, rate = p.int('Axis'), p.float('Rate')
        if axis not in (0, 1, 2):
            raise DeviceError(INVALID_VALUE, 'Axis must be 0, 1 or 2')
        if axis == 2:
            not_implemented('MoveAxis on the tertiary axis')
        if abs(rate) > self.max_axis_rate + 1e-9:
            raise DeviceError(INVALID_VALUE, 'Rate {} is outside AxisRates (0 to {})'.format(rate, self.max_axis_rate))
        with self.lock:
            if self._goto:
                self.mount.stop()
                self._goto = False
            self._rates[axis] = rate
            self.mount.set_rate_alt_az(self._rates[1], self._rates[0])

    def put_slewtoaltazasync(self, p):
        az, alt = p.float('Azimuth'), p.float('Altitude')
        if not 0 <= az < 360 or not -90 <= alt <= 90:
            raise DeviceError(INVALID_VALUE, 'Azimuth must be 0 to 360 and Altitude -90 to 90')
        with self.lock:
            self._rates = [0.0, 0.0]
            try:
                self.mount.move_to_alt_az(alt, az, block=False)
            except AssertionError as err:
                raise DeviceError(INVALID_VALUE, str(err)) from None
            self._goto = True

    def put_abortslew(self, p):
        with self.lock:
            self._rates = [0.0, 0.0]
            self._goto = False
            self.mount.stop()

    def on_connect(self, connect):
        if not connect:
            self.put_abortslew(None)


def _add_members(cls, method, names, function):
    """PRIVATE: Add simple members (e.g. not implemented ones) to a device class."""
    for name in names:
        setattr(cls, '{}_{}'.format(method, name), (lambda name: lambda self, p: function(name))(name))


# Capabilities the telescope doesn't have, and the members that go with them
_add_members(TelescopeDevice, 'get', ('canfindhome', 'canpark', 'canpulseguide', 'cansetdeclinationrate',
                                      'cansetguiderates', 'cansetpark', 'cansetpierside', 'cansetrightascensionrate',
                                      'cansettracking', 'canslew', 'canslewaltaz', 'canslewasync', 'cansync',
                                      'cansyncaltaz', 'canunpark', 'doesrefraction'), lambda name: False)
_add_members(TelescopeDevice, 'put', ('findhome', 'park', 'unpark', 'setpark', 'pulseguide', 'slewtocoordinates',
                                      'slewtocoordinatesasync', 'slewtotarget', 'slewtotargetasync', 'slewtoaltaz',
                                      'synctocoordinates', 'synctotarget', 'synctoaltaz', 'targetdeclination',
                                      'targetrightascension', 'declinationrate', 'rightascensionrate',
                                      'guideratedeclination', 'guideraterightascension', 'sideofpier',
                                      'doesrefraction'), not_implemented)


class CameraDevice(AlpacaDevice):
    """A camera served over Alpaca (ICameraV4).

    Args:
        source: Draws exposures: a function source(t_start, duration, x, y, width, height) returning an image of
            height x width *unbinned* sensor pixels starting at (x, y), for the exposure from t_start (POSIX seconds
            on the clock) lasting duration seconds. For an OpenPOGS SimCamera, use sim_camera_source(camera).
        sensor_size (tuple of int): (width, height) of the sensor in pixels.
        pixel_size (float): Pixel size in micrometres.
        max_adu (int): Largest pixel value.
        max_bin (int): Largest binning; binned pixels are the sum of the sensor pixels.
    """
    device_type = 'camera'
    interface_version = 4
    IDLE, WAITING, EXPOSING, READING, DOWNLOAD, ERROR = range(6)

    def __init__(self, source, sensor_size, name='OpenPOGS Simulated Camera', pixel_size=3.75, max_adu=65535,
                 max_bin=4, clock=None):
        super().__init__(name, 'OpenPOGS simulated camera')
        self.source = source
        self.sensor_size = tuple(int(x) for x in sensor_size)
        self.pixel_size, self.max_adu, self.max_bin = float(pixel_size), int(max_adu), int(max_bin)
        self.clock = clock or default_clock
        self.bin = 1
        self.frame = [0, 0, *self.sensor_size]  # StartX, StartY, NumX, NumY (binned pixels)
        self.gain = 0
        self.state = self.IDLE
        self.image = None
        self.image_ready = False
        self.last_start = None
        self.last_duration = None
        self.exposures = 0  # Number of exposures taken
        self._exposure_thread = None
        self._abort = Event()

    # Sensor
    def get_cameraxsize(self, p):
        return self.sensor_size[0]
    def get_cameraysize(self, p):
        return self.sensor_size[1]
    def get_pixelsizex(self, p):
        return self.pixel_size
    def get_pixelsizey(self, p):
        return self.pixel_size
    def get_maxadu(self, p):
        return self.max_adu
    def get_sensortype(self, p):
        return 0  # Monochrome
    def get_sensorname(self, p):
        return 'Simulated'
    def get_electronsperadu(self, p):
        return 1.0
    def get_fullwellcapacity(self, p):
        return float(self.max_adu)
    def get_hasshutter(self, p):
        return False
    def get_exposuremin(self, p):
        return 0.0001
    def get_exposuremax(self, p):
        return 3600.0
    def get_exposureresolution(self, p):
        return 0.0
    def get_readoutmode(self, p):
        return 0
    def put_readoutmode(self, p):
        if p.int('ReadoutMode') != 0:
            raise DeviceError(INVALID_VALUE, 'Only readout mode 0')
    def get_readoutmodes(self, p):
        return ['Default']
    def get_canfastreadout(self, p):
        return False
    def get_canabortexposure(self, p):
        return True
    def get_canstopexposure(self, p):
        return True
    def get_canasymmetricbin(self, p):
        return False
    def get_cangetcoolerpower(self, p):
        return False
    def get_cansetccdtemperature(self, p):
        return False
    def get_canpulseguide(self, p):
        return False
    def get_ispulseguiding(self, p):
        not_implemented('IsPulseGuiding')

    # Gain (value mode, 0-100)
    def get_gain(self, p):
        return self.gain
    def put_gain(self, p):
        gain = p.int('Gain')
        if not 0 <= gain <= 100:
            raise DeviceError(INVALID_VALUE, 'Gain must be 0 to 100')
        self.gain = gain
    def get_gainmin(self, p):
        return 0
    def get_gainmax(self, p):
        return 100
    def get_gains(self, p):
        not_implemented('Gains')

    # Binning and region of interest
    def get_binx(self, p):
        return self.bin
    def get_biny(self, p):
        return self.bin
    def _set_bin(self, value):
        if not 1 <= value <= self.max_bin:
            raise DeviceError(INVALID_VALUE, 'Binning must be 1 to {}'.format(self.max_bin))
        self.bin = value
    def put_binx(self, p):
        self._set_bin(p.int('BinX'))
    def put_biny(self, p):
        self._set_bin(p.int('BinY'))
    def get_maxbinx(self, p):
        return self.max_bin
    def get_maxbiny(self, p):
        return self.max_bin
    def get_startx(self, p):
        return self.frame[0]
    def put_startx(self, p):
        self.frame[0] = self._non_negative(p.int('StartX'), 'StartX')
    def get_starty(self, p):
        return self.frame[1]
    def put_starty(self, p):
        self.frame[1] = self._non_negative(p.int('StartY'), 'StartY')
    def get_numx(self, p):
        return self.frame[2]
    def put_numx(self, p):
        self.frame[2] = self._non_negative(p.int('NumX'), 'NumX', 1)
    def get_numy(self, p):
        return self.frame[3]
    def put_numy(self, p):
        self.frame[3] = self._non_negative(p.int('NumY'), 'NumY', 1)
    @staticmethod
    def _non_negative(value, name, low=0):
        if value < low:
            raise DeviceError(INVALID_VALUE, '{} must be at least {}'.format(name, low))
        return value

    # Exposures
    def get_camerastate(self, p):
        return self.state
    def get_imageready(self, p):
        return self.image_ready
    def get_percentcompleted(self, p):
        if self.state == self.EXPOSING and self.last_duration:
            return int(min(100, 100 * (self.clock.timestamp() - self.last_start) / self.last_duration))
        return 100 if self.image_ready else 0
    def get_lastexposurestarttime(self, p):
        if self.last_start is None:
            raise DeviceError(VALUE_NOT_SET, 'No exposure taken yet')
        return fits_time(self.last_start)
    def get_lastexposureduration(self, p):
        if self.last_duration is None:
            raise DeviceError(VALUE_NOT_SET, 'No exposure taken yet')
        return self.last_duration

    def put_startexposure(self, p):
        duration, light = p.float('Duration'), p.bool('Light')
        if duration < 0:
            raise DeviceError(INVALID_VALUE, 'Duration must not be negative')
        x, y, w, h = self.frame
        b = self.bin
        if (x + w) * b > self.sensor_size[0] or (y + h) * b > self.sensor_size[1]:
            raise DeviceError(INVALID_VALUE, 'The region of interest {} at binning {} is outside the sensor'.format(
                self.frame, b))
        with self.lock:
            if self.state in (self.EXPOSING, self.READING):
                raise DeviceError(INVALID_OPERATION, 'An exposure is already in progress')
            self.image_ready = False
            self.image = None
            self.state = self.EXPOSING
            self.last_start = self.clock.timestamp()
            self.last_duration = duration
            self._abort = Event()  # Each exposure has its own, so an aborted one can't affect the next
            self._exposure_thread = Thread(target=self._expose, args=(self._abort, self.last_start, duration,
                                                                       (x, y, w, h, b), light), daemon=True)
            self._exposure_thread.start()

    def _expose(self, abort, t_start, duration, frame, light):
        x, y, w, h, b = frame
        if abort.wait(max(0.0, t_start + duration - self.clock.timestamp())):
            return
        with self.lock:
            if abort.is_set():
                return
            self.state = self.READING
        try:
            image = np.asarray(self.source(t_start, duration, x * b, y * b, w * b, h * b))
            if not light:
                image = np.zeros_like(image)
            if b > 1:
                image = image.reshape(h, b, w, b).sum(axis=(1, 3), dtype=np.int64)
            image = np.clip(image, 0, self.max_adu).astype(np.uint16 if self.max_adu <= 65535 else np.int32)
        except Exception:
            import logging
            logging.getLogger('alpaca_sim_server').exception('Failed to draw exposure')
            with self.lock:
                if not abort.is_set():
                    self.state = self.ERROR
            return
        with self.lock:
            if abort.is_set():
                return
            self.image = image
            self.image_ready = True
            self.state = self.IDLE
            self.exposures += 1

    def put_abortexposure(self, p):
        with self.lock:
            self._abort.set()
            if self.state in (self.EXPOSING, self.READING):
                self.state = self.IDLE

    def put_stopexposure(self, p):
        self.put_abortexposure(p)

    def image_array(self):
        if not self.image_ready or self.image is None:
            raise DeviceError(INVALID_OPERATION, 'No image ready')
        return self.image

    def get_imagearray(self, p):
        image = self.image_array()
        return ImageValue(image)

    def get_imagearrayvariant(self, p):
        return ImageValue(self.image_array())


# Not available on the camera
_add_members(CameraDevice, 'get', ('bayeroffsetx', 'bayeroffsety', 'ccdtemperature', 'cooleron', 'coolerpower',
                                   'heatsinktemperature', 'setccdtemperature', 'fastreadout', 'offset', 'offsetmin',
                                   'offsetmax', 'offsets', 'subexposureduration'), not_implemented)
_add_members(CameraDevice, 'put', ('cooleron', 'setccdtemperature', 'fastreadout', 'offset', 'subexposureduration',
                                   'pulseguide'), not_implemented)


class ImageValue:
    """PRIVATE: An image answer, sent as ImageBytes or JSON depending on what the client accepts."""
    def __init__(self, image):
        self.image = image


def sim_camera_source(camera):
    """An exposure source for CameraDevice drawing with an OpenPOGS SimCamera (which must be initialised, and have
    its mount, observer, satellite or System set as for OpenPOGS, see openpogs.hardware.simulated).

    A centred region of interest is drawn directly (fast); any other region is cut from a full frame."""
    full = camera.size_max
    lock = Lock()

    def source(t_start, duration, x, y, width, height):
        with lock:
            centred = (x == (full[0] - width) // 2 and y == (full[1] - height) // 2)
            if centred:
                camera.size_readout = (width, height)
                return camera.render_frame(t_start, duration)
            camera.size_readout = full
            image = camera.render_frame(t_start, duration)
            return image[y:y + height, x:x + width]
    return source


class AlpacaServer:
    """An Alpaca server for a list of devices (TelescopeDevice, CameraDevice, ...), in background threads.

    Devices are numbered from 0 within each device type, in the order given.

    Args:
        devices (list): The devices.
        host (str): Address to listen on. Default '127.0.0.1' (this computer only); '0.0.0.0' for the network.
        port (int): Port; 0 picks a free one (see .port). Default 11111.
        discovery (bool or int): Answer Alpaca discovery broadcasts on UDP port 32227 (or on this port, if an int).
            Default False.
        strict_put_names (bool): Refuse PUT parameters whose names don't match exactly (the Alpaca rule). Default
            True.
        imagebytes (bool): Send images as ImageBytes to clients that accept it. Default True; False sends JSON only.
    """

    def __init__(self, devices, host='127.0.0.1', port=DEFAULT_PORT, discovery=False, strict_put_names=True,
                 imagebytes=True):
        self.devices = {}
        for device in devices:
            same = [d for d in self.devices.values() if d.device_type == device.device_type]
            device.number = len(same)
            self.devices[(device.device_type, device.number)] = device
        self.strict_put_names = strict_put_names
        self.imagebytes = imagebytes
        self._transaction = count(1)
        self._transaction_lock = Lock()
        self.requests = 0
        self._connections = set()  # Open client connections (sockets)
        self._connections_lock = Lock()
        handler = type('Handler', (_Handler,), {'server_app': self})
        self._httpd = ThreadingHTTPServer((host, port), handler)
        self._httpd.daemon_threads = True
        self.host, self.port = self._httpd.server_address[:2]
        self._thread = Thread(target=self._httpd.serve_forever, args=(0.05,), name='AlpacaServer', daemon=True)
        self._thread.start()
        self._discovery = None
        if discovery is not False:
            self._discovery = _DiscoveryResponder(self.port, DISCOVERY_PORT if discovery is True else discovery)

    def close(self):
        """Stop the server and close the clients' connections."""
        self._httpd.shutdown()
        self._httpd.server_close()
        with self._connections_lock:
            for connection in self._connections:
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        if self._discovery is not None:
            self._discovery.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def next_transaction(self):
        with self._transaction_lock:
            return next(self._transaction)

    def configured_devices(self):
        return [{'DeviceName': d.name, 'DeviceType': d.device_type.capitalize(), 'DeviceNumber': d.number,
                 'UniqueID': d.unique_id} for d in self.devices.values()]


class _Handler(BaseHTTPRequestHandler):
    """PRIVATE: HTTP request handler of AlpacaServer."""
    protocol_version = 'HTTP/1.1'
    disable_nagle_algorithm = True
    server_app = None

    def log_message(self, format, *args):
        pass

    def setup(self):
        super().setup()
        with self.server_app._connections_lock:
            self.server_app._connections.add(self.connection)

    def finish(self):
        with self.server_app._connections_lock:
            self.server_app._connections.discard(self.connection)
        super().finish()

    def do_GET(self):
        self._handle('GET')

    def do_PUT(self):
        self._handle('PUT')

    def _handle(self, method):
        app = self.server_app
        app.requests += 1
        url = urlsplit(self.path)
        parts = [part for part in url.path.split('/') if part]
        query = parse_qsl(url.query, keep_blank_values=True)
        body = []
        if method == 'PUT':
            length = int(self.headers.get('Content-Length') or 0)
            body = parse_qsl(self.rfile.read(length).decode('utf-8', 'replace'), keep_blank_values=True)
        pairs = body if method == 'PUT' else query
        client_tid = 0
        exact = method == 'PUT' and app.strict_put_names
        for key, value in pairs:
            if key == 'ClientTransactionID' or (not exact and key.lower() == 'clienttransactionid'):
                try:
                    client_tid = max(0, int(value)) & 0xFFFFFFFF
                except ValueError:
                    client_tid = 0
        server_tid = app.next_transaction()
        try:
            if any(part != part.lower() for part in parts):
                raise BadRequest('Alpaca URLs are lower case')
            if len(parts) >= 2 and parts[0] == 'management':
                value = self._management(method, parts[1:])
            elif len(parts) == 5 and parts[0] == 'api' and parts[1] == 'v1':
                device_type, number, member = parts[2], parts[3], parts[4]
                try:
                    device = app.devices[(device_type, int(number))]
                except (ValueError, KeyError):
                    raise BadRequest('No {} device {}'.format(device_type, number)) from None
                strict = method == 'PUT' and app.strict_put_names
                params = Params(pairs, exact=strict)
                try:
                    value = device.handle(method, member, params)
                except LookupError:
                    raise BadRequest('Unknown member {}'.format(member)) from None
                except (BadRequest, DeviceError):
                    raise
                except Exception as err:  # A problem in the device: an Alpaca driver error
                    raise DeviceError(0x500, '{}: {}'.format(type(err).__name__, err)) from None
            else:
                raise BadRequest('Not an Alpaca URL')
        except BadRequest as err:
            self._send(400, 'text/plain', str(err).encode())
            return
        except DeviceError as err:
            if self._wants_imagebytes() and parts[-1].lower() == 'imagearray':
                self._send(200, 'application/imagebytes',
                           encode_imagebytes_error(err.number, err.message, client_tid, server_tid))
                return
            self._json({'ErrorNumber': err.number, 'ErrorMessage': err.message}, client_tid, server_tid)
            return
        except Exception as err:
            self._send(500, 'text/plain', 'Internal error: {}'.format(err).encode())
            return
        if isinstance(value, ImageValue):
            if self._wants_imagebytes():
                self._send(200, 'application/imagebytes', encode_imagebytes(value.image, client_tid, server_tid))
            else:
                array = np.swapaxes(value.image, 0, 1)  # [x][y]
                self._json({'Type': 2, 'Rank': array.ndim, 'Value': array.tolist(), 'ErrorNumber': 0,
                            'ErrorMessage': ''}, client_tid, server_tid)
            return
        answer = {'ErrorNumber': 0, 'ErrorMessage': ''}
        if value is not None or method == 'GET':
            answer['Value'] = value
        self._json(answer, client_tid, server_tid)

    def _wants_imagebytes(self):
        return self.server_app.imagebytes and 'application/imagebytes' in self.headers.get('Accept', '').lower()

    def _management(self, method, parts):
        if method != 'GET':
            raise BadRequest('Management API is GET only')
        app = self.server_app
        if parts == ['apiversions']:
            return [1]
        if parts == ['v1', 'description']:
            return {'ServerName': SERVER_NAME, 'Manufacturer': MANUFACTURER, 'ManufacturerVersion': VERSION,
                    'Location': socket.gethostname()}
        if parts == ['v1', 'configureddevices']:
            return app.configured_devices()
        raise BadRequest('Unknown management request')

    def _json(self, answer, client_tid, server_tid):
        answer['ClientTransactionID'] = client_tid
        answer['ServerTransactionID'] = server_tid
        self._send(200, 'application/json', json.dumps(answer).encode())

    def _send(self, status, content_type, data):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class _DiscoveryResponder:
    """PRIVATE: Answers Alpaca discovery broadcasts ('alpacadiscovery1' on UDP port 32227) with the HTTP port."""

    def __init__(self, http_port, port=DISCOVERY_PORT):
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, 'SO_REUSEPORT'):
            self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        self._socket.bind(('', port))
        self._socket.settimeout(0.5)
        self._answer = json.dumps({'AlpacaPort': http_port}).encode()
        self._stop = Event()
        self._thread = Thread(target=self._run, name='AlpacaDiscovery', daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            try:
                data, address = self._socket.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError:
                break
            if data.startswith(b'alpacadiscovery1'):
                try:
                    self._socket.sendto(self._answer, address)
                except OSError:
                    pass

    def close(self):
        self._stop.set()
        self._thread.join()
        self._socket.close()


def simulator_server(tle=None, location=(37.98, 23.73, 100.0), port=DEFAULT_PORT, host='127.0.0.1',
                     discovery=False, start_alt_az=(30.0, 180.0), sky_offset=(0.0, 0.0), satellite_magnitude=4.0,
                     clock=None):
    """Serve an OpenPOGS simulated mount (telescope 0) and simulated coarse and fine cameras (camera 0 and 1) over
    Alpaca. The cameras draw the stars, and the satellite given by tle (two lines, or a skyfield EarthSatellite), as
    seen from location (lat, lon, height) where the simulated mount really points.

    Returns (server, mount, coarse camera, fine camera): the AlpacaServer and the OpenPOGS simulated devices."""
    from openpogs.hardware.simulated import SimMount, SimCamera
    from openpogs.sim.sky import Observer, Satellite
    clock = clock or default_clock
    mount = SimMount(model='sim', identity='alpaca mount', name='AlpacaSimMount', auto_init=False, clock=clock)
    mount.start_alt_az = start_alt_az
    mount.sky_offset = sky_offset
    mount.command_delay = 0  # Requests over the network take their own time
    mount.initialize()
    observer = Observer(*location)
    cameras = []
    for preset in ('coarse', 'fine'):
        camera = SimCamera(model='sim', identity=preset, name='AlpacaSim' + preset.capitalize(), clock=clock)
        camera.mount, camera.observer = mount, observer
        if tle is not None:
            camera.satellite = Satellite(tle, magnitude=satellite_magnitude)
        cameras.append(camera)
    devices = [TelescopeDevice(mount, location=location, clock=clock)]
    for camera, label in zip(cameras, ('coarse', 'fine')):
        sensor = camera.sensor
        devices.append(CameraDevice(sim_camera_source(camera), camera.size_max,
                                    name='OpenPOGS Simulated {} Camera'.format(label.capitalize()),
                                    max_adu=sensor.max_adu, clock=clock))
    server = AlpacaServer(devices, host=host, port=port, discovery=discovery)
    return server, mount, cameras[0], cameras[1]


def main(argv=None):
    """Command line: serve the simulated mount and cameras until interrupted."""
    import argparse
    import time
    from pathlib import Path
    parser = argparse.ArgumentParser(description='For testing: serve a simulated mount (telescope 0) and simulated '
                                                 'coarse and fine satellite cameras (camera 0 and 1) over ASCOM '
                                                 'Alpaca.')
    parser.add_argument('--port', type=int, default=DEFAULT_PORT, help='HTTP port (default 11111)')
    parser.add_argument('--host', default='0.0.0.0',
                        help='address to listen on (default 0.0.0.0: the network; 127.0.0.1: this computer only)')
    parser.add_argument('--no-discovery', action='store_true', help="don't answer Alpaca discovery broadcasts")
    parser.add_argument('--tle', type=Path, help='file with the satellite to draw (name line and two TLE lines, '
                                                 'as from CelesTrak)')
    parser.add_argument('--satellite', help='name of the satellite in the TLE file (default: the first)')
    parser.add_argument('--location', default='37.98,23.73,100',
                        help='latitude,longitude,height of the simulated site (default Athens: 37.98,23.73,100)')
    parser.add_argument('--start', default='30,180', help='mount starting position alt,az in degrees')
    args = parser.parse_args(argv)
    tle = None
    if args.tle:
        lines = [line.strip() for line in args.tle.read_text().splitlines() if line.strip()]
        for i in range(len(lines) - 1):
            if lines[i].startswith('1 ') and lines[i + 1].startswith('2 '):
                name = lines[i - 1] if i > 0 and not lines[i - 1].startswith(('1 ', '2 ')) else ''
                if args.satellite is None or name.lower() == args.satellite.lower():
                    tle = (lines[i], lines[i + 1])
                    print('Satellite:', name or tle[0][2:7])
                    break
        if tle is None:
            parser.error('satellite not found in ' + str(args.tle))
    location = tuple(float(x) for x in args.location.split(','))
    start = tuple(float(x) for x in args.start.split(','))
    server, *_ = simulator_server(tle, location, args.port, args.host, not args.no_discovery, start)
    print('Alpaca server on port {}: telescope 0 (simulated mount), camera 0 (coarse), camera 1 (fine). '
          'Ctrl+C to stop.'.format(server.port))
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        server.close()


if __name__ == '__main__':
    main()
