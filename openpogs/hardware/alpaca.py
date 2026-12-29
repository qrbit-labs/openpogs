"""ASCOM Alpaca mount and camera drivers
======================================

Model 'alpaca' for Camera and Mount: devices controlled over ASCOM Alpaca (https://ascom-standards.org), the
network protocol of ASCOM. That includes devices with Alpaca built in (e.g. the Pegasus Astro NYX mounts), Windows
ASCOM drivers made available on the network by ASCOM Remote, and Alpaca simulators. Uses the small client in
openpogs.hardware.alpaca_client.

The identity is '[device@]host[:port]': the device number or name on the Alpaca server, and the server. Without
'device@' the server's device 0 is used; without ':port', port 11111. For example '192.168.1.20:32323' or
'Telescope Simulator@localhost:32323'.

Mounts: tracked with MoveAxis, which moves an axis at a signed rate in degrees per second; the rates allowed are read
from AxisRates. Only mounts in alt-az mode are supported for now. See AlpacaMount.

Cameras: exposures one after the other with StartExposure; images are fetched with the binary ImageBytes format and
timestamped with the middle of the exposure. See AlpacaCamera.
"""

# Standard imports:
from datetime import datetime, timezone
from threading import Thread, Event, Lock
from time import sleep, time as system_time

# External imports:
import numpy as np

# Internal imports:
from .base import Mount, Camera
from .alpaca_client import (AlpacaClient, AlpacaError, parse_identity, discover, find_device,
                            management, DEFAULT_PORT, NOT_IMPLEMENTED, ACTION_NOT_IMPLEMENTED)

ALIGNMENT_MODES = {0: 'altaz', 1: 'polar', 2: 'germanpolar'}


class _AlpacaDevice:
    """PRIVATE: Connection handling shared by the Alpaca camera and mount. Subclasses set _device_type."""
    _device_type = None
    request_timeout = 5.0  # Seconds
    interface_version = None
    """int: The device's Alpaca interface version (read when connecting)."""

    @classmethod
    def find_devices(cls, server=''):
        """Find the devices of this type on an Alpaca server, by default on all servers of this computer and the local
        network. See :meth:`openpogs.Mount.find_devices`."""
        if server:
            servers = [parse_identity('@' + server)[1:]]
        else:
            try:
                servers = discover()
            except OSError:  # No network
                servers = []
            servers.append(('localhost', DEFAULT_PORT))  # Can have discovery switched off
        found, seen, answered = [], set(), False
        for host, port in servers:
            try:
                devices = management(host, port, timeout=2.0) or []
            except AlpacaError:
                continue
            answered = True
            devices = [d for d in devices if str(d.get('DeviceType')).lower() == cls._device_type]
            names = [d.get('DeviceName') for d in devices]
            for device, name in zip(devices, names):
                unique = (device.get('UniqueID') or (host, port), name, device.get('DeviceNumber'))
                if unique in seen:  # The same server under another address
                    continue
                seen.add(unique)
                if not name or names.count(name) > 1 or name.isdigit():
                    name = device.get('DeviceNumber')
                found.append('{}@{}:{}'.format(name, host, port))
        assert answered, 'No Alpaca server found' + (' on ' + server if server else ' on this computer or its network')
        return found

    def _alpaca_check_identity(self, identity):
        device, host, port = parse_identity(identity)
        try:
            number, name = find_device(host, port, self._device_type, device, timeout=self.request_timeout)
        except AlpacaError as err:
            if not isinstance(device, int) or err.status is None or 'No ' + self._device_type in str(err):
                raise AssertionError(str(err)) from None
            # No management API: check that the device answers
            try:
                AlpacaClient(host, port, self._device_type, device, self.request_timeout).get('Name')
            except AlpacaError as err:
                raise AssertionError(str(err)) from None
            number = device
        return '{}@{}:{}'.format(number, host, port)

    def _alpaca_connect(self):
        """Create the client and connect the device. Returns the client."""
        number, host, port = parse_identity(self.identity)
        client = AlpacaClient(host, port, self._device_type, number, self.request_timeout)
        try:
            self.interface_version = int(self._optional('InterfaceVersion', 1, client=client) or 1)
            if not client.get('Connected'):
                self._log_debug('Connecting Alpaca device')
                if self.interface_version >= 4:  # Connect() returns at once; Connecting is True until done
                    client.put('Connect')
                    deadline = system_time() + 60
                    while client.get('Connecting'):
                        if system_time() > deadline:
                            raise AlpacaError('{} still connecting after 60 s'.format(client))
                        sleep(0.1)
                else:
                    client.put('Connected', Connected=True, timeout=60)
                if not client.get('Connected'):
                    raise AlpacaError('{} did not connect'.format(client))
            self.device_name = client.get('Name')
        except BaseException:
            client.close()
            raise
        self._client = client
        return client

    def _optional(self, member, default=None, client=None, **params):
        """PRIVATE: A property or GET method the device may not implement: its value, or default."""
        try:
            return (client or self._client).get(member, **params)
        except AlpacaError as err:
            if err.number in (NOT_IMPLEMENTED, ACTION_NOT_IMPLEMENTED) or err.status in (400, 404):
                return default
            raise

    @property
    def alpaca_client(self):
        """AlpacaClient: The connection to the Alpaca device (None if not initialised), for using other members."""
        return getattr(self, '_client', None)


class AlpacaMount(_AlpacaDevice, Mount, model='alpaca'):
    """A mount controlled over ASCOM Alpaca with MoveAxis.

    The identity is '[device@]host[:port]', e.g. '0@192.168.1.20:11111'.

    Rates:
        set_rate_alt_az(alt, azi) calls MoveAxis on the secondary axis (altitude) and the primary axis (azimuth), in
        degrees per second. The mount must report CanMoveAxis for both. The allowed rates come from AxisRates:
        rate_limit is the fastest rate up to which every rate is allowed (the ranges may have gaps), and a rate
        between the allowed ranges is moved to the nearest allowed one, or to 0. Tracking is switched off when
        connecting, so the axes move at the commanded rates only. ASCOM doesn't define which direction a positive
        rate moves an axis; see rate_signs.

    Position:
        Altitude and Azimuth. Each is read in its own request, so both are moved on to the same moment with the
        commanded rates. These come from the mount's own pointing model: with no model (or only a sync), they are
        the axis angles that pypogs' alignment expects.

    Mount modes:
        Only alt-az mounts (AlignmentMode altaz) for now. Equatorial mounts report RA/Dec, which would have to be
        turned into axis angles taking the pier side into account.

    Moves:
        move_to_alt_az(..., rate_control=False) uses the mount's own SlewToAltAzAsync if it has it. A rate-controlled
        move sends a new rate every slew_update_period seconds.
    """
    _device_type = 'telescope'
    _driver_properties = ('rate_signs',)
    # MoveAxis returns as soon as the server has the request, but the mount behind it may take much longer for each
    # rate: a Celestron behind INDI's Alpaca server about 70 ms on its serial line. Without a period a slew sent
    # thousands of MoveAxis a second, the rates queued up in the driver, and the mount went on moving at old ones.
    # 5 Hz, as the tracking loop.
    slew_update_period = 0.2

    def __init__(self, *args, **kwargs):
        self._client = None
        self.device_name = None
        self._axis_rates = ([], [])  # Allowed (min, max) magnitudes for (altitude, azimuth), deg/s
        self._rate_signs = (1, 1)
        self._commanded = (0.0, 0.0)  # Latest commanded (alt, az) rates, deg/s
        self._goto = False
        self._lock = Lock()
        self.alignment_mode = None
        super().__init__(*args, **kwargs)

    def _check_identity(self, identity):
        return self._alpaca_check_identity(identity)

    def _connect(self):
        client = self._alpaca_connect()
        try:
            mode = self._optional('AlignmentMode')
            self.alignment_mode = ALIGNMENT_MODES.get(mode, mode)
            if mode is not None and mode != 0:
                raise RuntimeError('Alpaca mount {} is in {} mode; OpenPOGS supports Alpaca mounts in alt-az mode '
                                   'only for now'.format(self.device_name, self.alignment_mode))
            axis_rates = []
            for axis in (1, 0):  # Secondary (altitude), primary (azimuth)
                if not client.get('CanMoveAxis', Axis=axis):
                    raise RuntimeError('Alpaca mount {} can not move axis {} at a set rate (CanMoveAxis is False); '
                                       'OpenPOGS needs MoveAxis on both axes'.format(self.device_name, axis))
                ranges = client.get('AxisRates', Axis=axis) or []
                ranges = sorted(tuple(sorted((abs(float(r['Minimum'])), abs(float(r['Maximum']))))) for r in ranges)
                if not ranges:
                    raise RuntimeError('Alpaca mount {} reports no AxisRates for axis {}'.format(self.device_name,
                                                                                               axis))
                if ranges[0][0] > 0:
                    self._log_warning('Axis {} can not move slower than {} deg/s; slower rates are rounded to that '
                                      'or to 0'.format(axis, ranges[0][0]))
                axis_rates.append(ranges)
            self._axis_rates = tuple(axis_rates)
            self._rate_limit = tuple(continuous_limit(r) for r in axis_rates)
            self._max_rate = tuple(min(m, lim) for m, lim in zip(self._max_rate, self._rate_limit))
            if self._optional('AtPark', False):
                self._log_info('Unparking')
                client.put('Unpark', timeout=120)
            if self._optional('Tracking', False) and self._optional('CanSetTracking', False):
                client.put('Tracking', Tracking=False)
            for axis in (0, 1):
                client.put('MoveAxis', Axis=axis, Rate=0.0)
            self._commanded = (0.0, 0.0)
        except BaseException:
            client.close()
            self._client = None
            raise

    def _disconnect(self):
        if self._client is not None:
            self._client.close()
        self._client = None

    @property
    def rate_signs(self):
        """tuple of int: Get or set the directions of the axes, (altitude, azimuth): 1 if a positive MoveAxis rate
        increases the reported Altitude/Azimuth (as it should), -1 to reverse that axis. Default (1, 1)."""
        return self._rate_signs
    @rate_signs.setter
    def rate_signs(self, signs):
        signs = tuple(int(np.sign(float(s))) for s in signs)
        assert len(signs) == 2 and all(s in (-1, 1) for s in signs), 'Signs must be two of 1 or -1'
        self._rate_signs = signs

    @property
    def axis_rates(self):
        """tuple: The allowed rate ranges for (altitude, azimuth): for each axis a list of (minimum, maximum)
        magnitudes in degrees per second, as reported by AxisRates."""
        return self._axis_rates

    @staticmethod
    def allowed_rate(rate, axis_ranges):
        """The rate (deg/s, signed) nearest to rate that is in the allowed ranges (list of (min, max) magnitudes).
        0 (stop) is always allowed."""
        magnitude = abs(rate)
        if magnitude == 0 or not axis_ranges:
            return rate
        best = 0.0
        for low, high in axis_ranges:
            candidate = min(max(magnitude, low), high)
            if abs(candidate - magnitude) < abs(best - magnitude):
                best = candidate
        return float(np.copysign(best, rate))

    def _set_rate_alt_az(self, alt, azi):
        alt = self.allowed_rate(alt, self._axis_rates[0])
        azi = self.allowed_rate(azi, self._axis_rates[1])
        with self._lock:
            try:
                self._client.put('MoveAxis', Axis=1, Rate=alt * self._rate_signs[0])
                self._client.put('MoveAxis', Axis=0, Rate=azi * self._rate_signs[1])
            except AlpacaError as err:
                raise AssertionError('Alpaca mount: ' + str(err)) from None
            self._commanded = (alt, azi)

    def _get_alt_az(self):
        try:
            t0 = system_time()
            alt = self._client.get('Altitude')
            t1 = system_time()
            azi = self._client.get('Azimuth')
            t2 = system_time()
        except AlpacaError as err:
            raise AssertionError('Alpaca mount: ' + str(err)) from None
        # Each value was measured during its request: move both on to the end of the second request
        alt_rate, azi_rate = self._commanded
        return alt + alt_rate * (t2 - (t0 + t1) / 2), azi + azi_rate * (t2 - (t1 + t2) / 2)

    def _move_to_alt_az(self, alt, azi):
        if not self._optional('CanSlewAltAzAsync', False):
            raise NotImplementedError('This Alpaca mount has no SlewToAltAzAsync, use rate_control')
        with self._lock:
            self._client.put('SlewToAltAzAsync', Azimuth=self.degrees_to_0_360(azi), Altitude=float(alt))
            self._goto = True

    def _is_slewing(self):
        # Slewing is also True while MoveAxis rates are set; only report the mount's own gotos
        if not self._goto:
            return False
        try:
            self._goto = bool(self._client.get('Slewing'))
        except AlpacaError as err:
            raise AssertionError('Alpaca mount: ' + str(err)) from None
        return self._goto


class AlpacaCamera(_AlpacaDevice, Camera, model='alpaca'):
    """A camera controlled over ASCOM Alpaca.

    The identity is '[device@]host[:port]', e.g. '1@localhost:11111'.

    Acquisition:
        One exposure after another (StartExposure, wait for ImageReady, download), in a thread. frame_rate is the
        most frames per second to take; 0 (the default) means as fast as the camera can.

    Images:
        Downloaded with ImageBytes (binary) if the device offers it, otherwise as JSON. Colour (3-plane) images are
        summed to one plane. Raw Bayer images (SensorType 2 or more) are passed on as they are, unless bayer_bin is
        True, which sums each 2x2 Bayer cell into one pixel.

    Timestamps:
        Middle of the exposure: the start plus half of LastExposureDuration (or of the exposure asked for). The start
        is the camera's LastExposureStartTime if it has fractions of a second and agrees with this computer's clock
        (within max_clock_difference); otherwise the time StartExposure was sent. last_frame_info has details of the
        latest frame, including which start time was used ('timestamp_source'). Local times come from the computer's
        clock, or from the clock attribute if set (e.g. openpogs.sim.clock.clock when the camera is simulated).

    Region of interest and binning:
        size_readout is centred on the sensor (StartX/StartY/NumX/NumY, in binned pixels). Changing binning keeps
        the same sensor area.
    """
    _device_type = 'camera'
    _driver_properties = ('exposure_time', 'frame_rate', 'gain', 'binning', 'size_readout', 'bayer_bin')
    poll_period = 0.005  # Seconds between ImageReady checks after the exposure time

    def __init__(self, *args, **kwargs):
        self._client = None
        self.device_name = None
        self._exposure = 100.0  # ms
        self._frame_rate = 0.0
        self._sensor = (0, 0)
        self._sensor_type = 0
        self.bayer_bin = False
        self.clock = None  # Time source with a timestamp() method; None: the computer's clock
        self._thread = None
        self._stop_event = Event()
        self._lock = Lock()  # Held during each exposure and download; settings changes wait for it
        self.last_frame_info = {}
        super().__init__(*args, **kwargs)

    def _check_identity(self, identity):
        return self._alpaca_check_identity(identity)

    def _connect(self):
        client = self._alpaca_connect()
        try:
            self._sensor = (int(client.get('CameraXSize')), int(client.get('CameraYSize')))
            self._sensor_type = int(self._optional('SensorType', 0) or 0)
            self._max_bin = int(self._optional('MaxBinX', 1) or 1)
            low, high = self._optional('ExposureMin'), self._optional('ExposureMax')
            self._exposure_limits = (None if low is None else low * 1000, None if high is None else high * 1000)
            if self._optional('CanAbortExposure', False):
                self._abort = 'AbortExposure'
            elif self._optional('CanStopExposure', False):
                self._abort = 'StopExposure'
            else:
                self._abort = None
            # Full frame at the current binning
            self._set_frame(*self.size_max)
        except BaseException:
            client.close()
            self._client = None
            raise

    def _disconnect(self):
        if self._client is not None:
            self._client.close()
        self._client = None

    # Settings
    @property
    def exposure_time(self):
        """float: Get or set the exposure time in milliseconds. Applies from the next exposure."""
        return self._exposure
    @exposure_time.setter
    def exposure_time(self, ms):
        ms = float(ms)
        if self.is_init:
            low, high = self._exposure_limits
            if (low is not None and ms < low) or (high is not None and ms > high):
                raise AssertionError('Exposure must be between {} and {} ms'.format(low, high))
        elif ms <= 0:
            raise AssertionError('Exposure must be positive')
        self._exposure = ms

    @property
    def exposure_time_limit(self):
        """tuple of float: Get the shortest and longest exposure in milliseconds (None if the camera doesn't say)."""
        return self._exposure_limits

    @property
    def frame_rate(self):
        """float: Get or set the most frames per second to take; 0 means as fast as possible (the default)."""
        return self._frame_rate
    @frame_rate.setter
    def frame_rate(self, hz):
        hz = float(hz)
        assert hz >= 0, 'Frame rate must be positive or 0'
        self._frame_rate = hz

    @property
    def gain(self):
        """Get or set the camera's Gain (a value, or an index into the camera's Gains list, depending on the camera).
        None if the camera has no gain setting."""
        if not self.is_init:
            return None
        return self._optional('Gain')
    @gain.setter
    def gain(self, value):
        with self._lock:
            try:
                self._client.put('Gain', Gain=int(round(float(value))))
            except AlpacaError as err:
                raise AssertionError('Can not set gain: ' + str(err)) from None

    @property
    def binning(self):
        """int: Get or set the binning (same in both directions). Keeps the same sensor area."""
        if not self.is_init:
            return 1
        return int(self._client.get('BinX'))
    @binning.setter
    def binning(self, binning):
        binning = int(binning)
        if not 1 <= binning <= self._max_bin:
            raise AssertionError('Binning must be between 1 and {}'.format(self._max_bin))
        with self._lock:
            old = self.binning
            width, height = (int(self._client.get('NumX')), int(self._client.get('NumY')))
            self._client.put('BinX', BinX=binning)
            self._client.put('BinY', BinY=binning)
            max_w, max_h = self._sensor[0] // binning, self._sensor[1] // binning
            self._set_frame(min(max_w, max(1, round(width * old / binning))),
                            min(max_h, max(1, round(height * old / binning))))

    @property
    def size_max(self):
        """tuple of int: Get the largest readout size (width, height) in pixels at the current binning."""
        b = self.binning
        return (self._sensor[0] // b, self._sensor[1] // b)

    @property
    def size_readout(self):
        """tuple of int: Get or set the readout size (width, height) in pixels after binning, centred on the
        sensor."""
        return (int(self._client.get('NumX')), int(self._client.get('NumY')))
    @size_readout.setter
    def size_readout(self, size):
        if isinstance(size, (int, float)):
            size = (size, size)
        width, height = (int(x) for x in size)
        max_w, max_h = self.size_max
        if not (0 < width <= max_w and 0 < height <= max_h):
            raise ValueError('Readout size must be between 1 and ' + str((max_w, max_h)))
        with self._lock:
            self._set_frame(width, height)

    def _set_frame(self, width, height):
        """PRIVATE: Set a centred readout of width x height binned pixels."""
        max_w, max_h = self.size_max
        self._client.put('NumX', NumX=width)
        self._client.put('NumY', NumY=height)
        self._client.put('StartX', StartX=(max_w - width) // 2)
        self._client.put('StartY', StartY=(max_h - height) // 2)

    # Acquisition
    @property
    def is_running(self):
        return self.is_init and self._thread is not None and self._thread.is_alive()

    def _start(self):
        self._stop_event.clear()
        self._thread = Thread(target=self._run, name=self.name + 'Alpaca', daemon=True)
        self._thread.start()

    def _stop(self):
        self._stop_event.set()
        self._thread.join()  # First, so that the thread can't start another exposure after the abort
        if self._abort is not None:
            try:
                self._client.put(self._abort)
            except AlpacaError:
                self._log_debug('Abort failed', exc_info=True)

    def _run(self):
        """PRIVATE: Acquisition loop."""
        while not self._stop_event.is_set():
            t_start = system_time()
            try:
                with self._lock:
                    frame = self.expose()
            except AlpacaError as err:
                if self._stop_event.is_set():
                    break
                self._log_warning('Exposure failed ({}); trying again'.format(err))
                self._stop_event.wait(0.5)
                continue
            if frame is None:
                break
            image, timestamp, info = frame
            self.last_frame_info = info
            self._new_image(image, timestamp)
            if self._frame_rate:
                self._stop_event.wait(max(0.0, t_start + 1 / self._frame_rate - system_time()))

    def expose(self):
        """Take one exposure with the current settings and download it (the acquisition thread does this; it can
        also be used directly when the camera is not running). Returns (image, timestamp, info) with the 2D image,
        the mid-exposure UTC datetime and a dict of details, or None if stopped."""
        now = self.clock.timestamp if self.clock is not None else system_time
        exposure = self._exposure / 1000
        t0 = now()
        self._client.put('StartExposure', Duration=exposure, Light=True)
        sent = (t0 + now()) / 2
        # Wait for the exposure, then check for the image often
        if self._stop_event.wait(max(0.0, sent + exposure - now())):
            return None
        deadline = sent + exposure + 10 + 2 * exposure
        while not self._client.get('ImageReady'):
            if self._stop_event.wait(self.poll_period):
                return None
            if now() > sent + exposure + 1 and self._optional('CameraState') == 5:  # Error
                raise AlpacaError('The camera reports an error (CameraState 5)')
            if now() > deadline:
                raise AlpacaError('Image not ready 10 s after the exposure ended')
        ready = now()
        image = self._client.image_array()
        received = now()
        start, source = self._exposure_start(sent)
        duration = self._optional('LastExposureDuration')
        duration = exposure if duration is None else float(duration)
        image = self._to_mono(image)
        timestamp = datetime.fromtimestamp(start + duration / 2, timezone.utc)
        info = {'exposure': duration, 'start': start, 'timestamp_source': source, 'ready': ready,
                'received': received, 'download': received - ready, 'latency': received - (start + duration)}
        return image, timestamp, info

    max_clock_difference = 2.0  # Seconds; a camera start time further than this from the local one isn't used

    def _exposure_start(self, sent):
        """PRIVATE: (POSIX start time, source) of the latest exposure. The camera's LastExposureStartTime if it has
        fractions of a second (some drivers give whole seconds only) and agrees with this computer's clock to
        max_clock_difference; otherwise the time StartExposure was sent."""
        text = self._optional('LastExposureStartTime')
        if text and '.' in str(text):
            start = parse_fits_time(text)
            if start is not None and abs(start - sent) < self.max_clock_difference:
                return start, 'LastExposureStartTime'
        return sent, 'request'

    def _to_mono(self, image):
        """PRIVATE: Sum colour planes; bin Bayer cells if bayer_bin."""
        if image.ndim == 3:
            image = np.clip(image.sum(axis=2, dtype=np.int64), 0, 65535).astype(np.uint16)
        if self.bayer_bin and self._sensor_type >= 2:
            h, w = (image.shape[0] // 2) * 2, (image.shape[1] // 2) * 2
            image = image[:h, :w].reshape(h // 2, 2, w // 2, 2).sum(axis=(1, 3), dtype=np.int64)
            image = np.clip(image, 0, 65535).astype(np.uint16)
        return image


def continuous_limit(ranges):
    """The fastest rate up to which every rate is allowed, from sorted (min, max) magnitude ranges: the end of the
    ranges joined up from the slowest one. E.g. [(0, 6.67), (10, 20)] gives 6.67."""
    limit = ranges[0][1]
    for low, high in ranges[1:]:
        if low > limit + 1e-9:
            break
        limit = max(limit, high)
    return limit


def parse_fits_time(text):
    """POSIX time of a FITS-style UTC time string ('2026-10-18T12:34:56.789'), or None if it can't be read."""
    text = str(text).strip().rstrip('Z')
    try:
        return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None
