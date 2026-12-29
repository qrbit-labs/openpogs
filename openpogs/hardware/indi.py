"""INDI mount and camera drivers
================================

Model 'indi' for Camera and Mount: devices controlled through an INDI server (https://www.indilib.org), e.g. ZWO and
QHY cameras with indi_asi_ccd and indi_qhy_ccd. Uses the small client in openpogs.hardware.indi_client.

The identity is the INDI device name, optionally followed by the server: 'ZWO CCD ASI662MC@localhost:7624'. Without
'@host:port' the server is localhost:7624. Start the server first, e.g. ``indiserver indi_asi_ccd``.

Cameras: any INDI CCD driver. Images are received as FITS and timestamped with the middle of the exposure, from the
driver's DATE-OBS (exposure start) and EXPTIME. If the driver supports fast exposure (CCD_FAST_TOGGLE, e.g. ZWO and
the CCD simulator) the driver exposes frames back to back; otherwise this class starts each exposure when the
previous image arrives.

Mounts: INDI's standard mount interface can't do what pypogs needs (continuous, signed rate control of each axis):
custom track rates are rates in RA and Dec, and the INDI base class refuses to reverse a rate while tracking. This
driver is therefore for INDI mount drivers whose TELESCOPE_TRACK_RATE sets *axis* rates, in arcseconds per second:
TRACK_RATE_RA for the azimuth (primary) axis and TRACK_RATE_DE for the altitude (secondary) axis, such as the
modified Celestron driver (see docs/hardware.rst). Rates are reversed through zero, which INDI accepts; if a driver
refuses that too, tracking is switched off and on around the change. Equatorial mounts whose driver takes rates in hour angle and declination are
supported experimentally with IndiMount.equatorial. See IndiMount.
"""

# Standard imports:
import io
import re
from datetime import datetime, timezone
from threading import Lock, Thread, Timer
from time import sleep, time as system_time

# External imports:
import numpy as np

# Internal imports:
from .base import Mount, Camera
from .indi_client import IndiClient, IndiError


def parse_identity(identity):
    """Split 'Device name@host:port' into (device, host, port). Host defaults to localhost, port to 7624."""
    identity = str(identity).strip()
    device, _, server = identity.rpartition('@') if '@' in identity else (identity, '', '')
    host, _, port = server.partition(':')
    if not device:
        raise ValueError('INDI identity must start with the device name: ' + identity)
    return device, host or 'localhost', int(port) if port else 7624


SIDEREAL_RATE = 360 / 86164.0905  # deg/s: how fast the hour angle of a star grows


class _IndiDevice:
    """PRIVATE: Connection handling shared by the INDI camera and mount."""
    connect_timeout = 10.0
    _interface = 0  # What DRIVER_INTERFACE has for this type of device (basedevice.h in INDI)

    @classmethod
    def find_devices(cls, server=''):
        """Find the devices of this type on an INDI server, by default the one on this computer. See
        :meth:`openpogs.Mount.find_devices`."""
        _, host, port = parse_identity('any@' + server)
        client = IndiClient(host, port, timeout=3.0)
        try:
            client.connect()
            end = system_time() + client.timeout
            while not client.devices() and system_time() < end:
                sleep(0.05)
            client.wait_for_definitions()
            found = [device for device in client.devices() if cls._is_this_type(client.get(device, 'DRIVER_INFO'))]
        except IndiError:
            raise AssertionError('No INDI server on {}, port {}. Start it first.'.format(
                'this computer' if host == 'localhost' else host, port)) from None
        finally:
            client.close()
        return ['{}@{}:{}'.format(device, host, port) for device in found]

    @classmethod
    def _is_this_type(cls, info):
        """PRIVATE: bool: If a device can be of this type, from its DRIVER_INFO. True if it doesn't say."""
        try:
            return bool(int(info['DRIVER_INTERFACE']) & cls._interface)
        except (TypeError, KeyError, ValueError):
            return True

    def _indi_check_identity(self, identity):
        device, host, port = parse_identity(identity)
        client = IndiClient(host, port, timeout=self.connect_timeout)
        try:
            client.connect()
            try:
                client.wait_for_property(device, 'CONNECTION')
            except IndiError:
                devices = client.devices()
                raise AssertionError('INDI device {!r} not found on {}:{}. Devices there: {}'.format(
                    device, host, port, devices)) from None
        except IndiError as err:
            raise AssertionError(str(err)) from None
        finally:
            client.close()
        return '{}@{}:{}'.format(device, host, port)

    def _indi_connect(self):
        """Connect to the server and the device. Returns the client."""
        self._device, host, port = parse_identity(self.identity)
        client = IndiClient(host, port, timeout=self.connect_timeout)
        client.connect()
        try:
            connection = client.wait_for_property(self._device, 'CONNECTION')
            if connection['CONNECT'] != 'On':
                self._log_debug('Connecting INDI device')
                client.set_and_wait(self._device, 'CONNECTION', {'CONNECT': 'On'}, timeout=30)
            client.wait_for_definitions(quiet=0.3, timeout=5)  # Drivers define their properties one by one
        except BaseException:
            client.close()
            raise
        self._client = client
        return client

    def _indi_wait(self, name, timeout=None):
        return self._client.wait_for_property(self._device, name, timeout)

    def _indi(self, name):
        """The Vector of a property of this device, or None."""
        return self._client.get(self._device, name)

    @property
    def indi_client(self):
        """IndiClient: The connection to the INDI server (None if not initialised), for using other properties."""
        return getattr(self, '_client', None)


class IndiCamera(_IndiDevice, Camera, model='indi'):
    """A camera controlled through an INDI CCD driver.

    The identity is 'Device name' or 'Device name@host:port', e.g. 'CCD Simulator@localhost:7624'.

    Images:
        FITS images from the driver's CCD1 BLOB. Rows are put top-down (FITS ROWORDER). Colour (3-plane) images are
        summed to one plane. Raw Bayer images (header BAYERPAT) are passed on as they are, unless bayer_bin is True,
        which sums each 2x2 Bayer cell into one pixel (half the resolution, no colour pattern).

    Timestamps:
        Middle of the exposure: DATE-OBS (start of exposure, UTC, set by the driver) plus half of EXPTIME. Without
        DATE-OBS, the arrival time minus half the exposure is used. last_frame_info has details of the latest frame.

    Frame rate:
        frame_rate is the most frames per second to take (0, the default, means as fast as the camera can). When it
        is 0 and the driver supports fast exposure, the driver takes frames back to back. INDI refuses fast exposure
        when the exposure is shorter than the time to upload an image (with a ZWO ASI662MC about 0.18 s); the camera
        then takes single exposures, and tries fast exposure again only for a longer exposure.

    Stalled exposures:
        If no image arrives within the exposure time plus stall_timeout seconds of asking for one, the exposure is
        aborted and asked for again (counted in stalled_exposures). After max_stall_restarts restarts in a row without
        an image the camera is stopped and an error logged. (A ZWO ASI662MC once stopped this way, with no error from
        the driver.)

    Capture format:
        On connect, the camera selects the 16-bit capture format the driver offers (e.g. ZWO's ASI_IMG_RAW16): ZWO
        drivers keep the format between runs, and the spot trackers' thresholds are set for 16-bit images.
    """
    _interface = 2  # CCD_INTERFACE
    _driver_properties = ('exposure_time', 'frame_rate', 'gain', 'binning', 'size_readout', 'bayer_bin')
    fast_count = 100000  # Frames per fast-exposure run; renewed when it runs out
    settle_time = 0.3  # Seconds without updates before a frame or binning change counts as done
    abort_grace = 1.0  # Seconds after starting or stopping in which exposure failures are from our own abort
    stall_timeout = 3.0  # Seconds beyond the exposure time to wait for an image before asking again
    max_stall_restarts = 5  # Restarts in a row without an image before the camera is stopped

    def __init__(self, *args, **kwargs):
        self._client = None
        self._device = None
        self._exposure = 100.0  # ms
        self._frame_rate = 0.0
        self.bayer_bin = False
        self._running = False
        self._mode = None
        self._fast_refused = None  # Longest exposure (ms) for which the driver refused fast exposure
        self._lock = Lock()
        self._last_start = 0.0
        self._last_abort = 0.0
        self._last_blob = 0.0
        self._has_new_image = False  # If an image has come that was taken after the latest abort
        self._exposures_sent = 0
        self._run = 0  # Incremented on every start, so a monitor thread of an earlier run ends
        self._stalls_in_a_row = 0
        self.stalled_exposures = 0  # Exposures asked for again because no image arrived in time
        self.dropped_frames = 0  # Images dropped because they were taken with an earlier exposure setting
        self.last_frame_info = {}
        super().__init__(*args, **kwargs)

    def _check_identity(self, identity):
        return self._indi_check_identity(identity)

    def _connect(self):
        client = self._indi_connect()
        try:
            self._indi_wait('CCD_EXPOSURE', 30)
            self._indi_wait('CCD1')
            # Images to this client, as FITS, 16-bit (or monochrome) where the driver offers the choice
            for name, element in (('UPLOAD_MODE', 'UPLOAD_CLIENT'), ('CCD_TRANSFER_FORMAT', 'FORMAT_FITS'),
                                  ('CCD_CAPTURE_FORMAT', self._capture_format()),
                                  ('CCD_COMPRESSION', 'INDI_DISABLED')):
                vector = self._indi(name)
                if vector is not None and element in vector.values and vector[element] != 'On':
                    try:
                        client.set_and_wait(self._device, name, {element: 'On'})
                    except IndiError:
                        self._log_warning('Could not set {}.{}'.format(name, element), exc_info=True)
            fmt = self._indi('CCD_CAPTURE_FORMAT')
            if fmt is not None:
                self._log_info('Capture format: {}'.format(next((e for e, v in fmt.values.items() if v == 'On'),
                                                                 'none selected')))
            client.enable_blob(self._device, 'CCD1', 'Also')
            client.add_callback(self._device, 'CCD1', self._on_blob)
            client.add_callback(self._device, 'CCD_EXPOSURE', self._on_exposure_state)
        except BaseException:
            client.close()
            self._client = None
            raise

    def _disconnect(self):
        if self._client is not None:
            self._client.close()
        self._client = None

    def _capture_format(self):
        """PRIVATE: The CCD_CAPTURE_FORMAT element to select: a 16-bit format (raw or mono first), else INDI_MONO."""
        fmt = self._indi('CCD_CAPTURE_FORMAT')
        if fmt is None:
            return None
        sixteen = [e for e in fmt.values if re.search(r'16', e)]
        if sixteen:
            return sorted(sixteen, key=lambda e: not re.search(r'RAW|MONO|Y16', e, re.I))[0]
        return 'INDI_MONO'

    # Settings
    @property
    def exposure_time(self):
        """float: Get or set the exposure time in milliseconds. Applies from the next exposure."""
        return self._exposure
    @exposure_time.setter
    def exposure_time(self, ms):
        ms = float(ms)
        vector = self._indi('CCD_EXPOSURE') if self.is_init else None
        if vector is not None:
            low, high, _ = vector.limits.get('CCD_EXPOSURE_VALUE', (0, 1e9, 0))
            if not low <= ms / 1000 <= high:
                raise AssertionError('Exposure must be between {} and {} ms'.format(low * 1000, high * 1000))
        self._exposure = ms
        if self._mode == 'fast':  # The fast-exposure run uses the exposure it was started with
            self._restart()
        elif self._mode == 'loop' and self._fast_refused is not None and ms > self._fast_refused \
                and self._frame_rate == 0:  # Long enough to try fast exposure again
            self._restart()

    @property
    def exposure_time_limit(self):
        """tuple of float: Get the shortest and longest exposure in milliseconds."""
        low, high, _ = self._indi_wait('CCD_EXPOSURE').limits['CCD_EXPOSURE_VALUE']
        return (low * 1000, high * 1000)

    @property
    def frame_rate(self):
        """float: Get or set the most frames per second to take; 0 means as fast as possible (the default)."""
        return self._frame_rate
    @frame_rate.setter
    def frame_rate(self, hz):
        hz = float(hz)
        assert hz >= 0, 'Frame rate must be positive or 0'
        self._frame_rate = hz
        if self.is_running:
            self._restart()

    @property
    def gain(self):
        """float: Get or set the gain (CCD_GAIN, or Gain in CCD_CONTROLS for ZWO). None if the driver has none."""
        if not self.is_init:
            return None
        name, element = self._gain_property()
        return None if name is None else self._indi(name)[element]
    @gain.setter
    def gain(self, value):
        name, element = self._gain_property()
        if name is None:
            raise AssertionError('This camera has no gain setting')
        self._client.set_and_wait(self._device, name, {element: float(value)})

    def _gain_property(self):
        for name, element in (('CCD_GAIN', 'GAIN'), ('CCD_CONTROLS', 'Gain')):
            vector = self._indi(name)
            if vector is not None and element in vector.values:
                return name, element
        return None, None

    @property
    def binning(self):
        """int: Get or set the binning (same in both directions). Keeps the same sensor area."""
        vector = self._indi('CCD_BINNING') if self.is_init else None
        return int(vector['HOR_BIN']) if vector is not None else 1
    @binning.setter
    def binning(self, binning):
        binning = int(binning)
        if self._indi('CCD_BINNING') is None:
            if binning != 1:
                raise AssertionError('This camera has no binning')
            return
        size = self.size_readout
        old = self.binning
        with self._paused():
            self._client.set_and_wait(self._device, 'CCD_BINNING', {'HOR_BIN': binning, 'VER_BIN': binning},
                                      settle=self.settle_time)
            self._set_frame(round(size[0] * old / binning), round(size[1] * old / binning))

    @property
    def size_max(self):
        """tuple of int: Get the largest readout size (width, height) in pixels at the current binning."""
        info = self._indi_wait('CCD_INFO')
        return (int(info['CCD_MAX_X']) // self.binning, int(info['CCD_MAX_Y']) // self.binning)

    @property
    def size_readout(self):
        """tuple of int: Get or set the readout size (width, height) in pixels after binning, centred on the
        sensor."""
        frame = self._indi_wait('CCD_FRAME')
        return (int(frame['WIDTH']) // self.binning, int(frame['HEIGHT']) // self.binning)
    @size_readout.setter
    def size_readout(self, size):
        if isinstance(size, (int, float)):
            size = (size, size)
        width, height = (int(x) for x in size)
        max_w, max_h = self.size_max
        if not (0 < width <= max_w and 0 < height <= max_h):
            raise ValueError('Readout size must be between 1 and ' + str((max_w, max_h)))
        with self._paused():
            self._set_frame(width, height)

    def _set_frame(self, width, height):
        """PRIVATE: Set CCD_FRAME (unbinned sensor pixels) centred, for a readout of width x height binned pixels."""
        info = self._indi_wait('CCD_INFO')
        b = self.binning
        w, h = width * b, height * b
        x = max(0, (int(info['CCD_MAX_X']) - w) // 2)
        y = max(0, (int(info['CCD_MAX_Y']) - h) // 2)
        self._client.set_and_wait(self._device, 'CCD_FRAME', {'X': x, 'Y': y, 'WIDTH': w, 'HEIGHT': h},
                                  settle=self.settle_time)

    # Acquisition
    @property
    def is_running(self):
        return self.is_init and self._running

    def _start(self):
        fast = (self._indi('CCD_FAST_TOGGLE') is not None and self._frame_rate == 0
                and (self._fast_refused is None or self._exposure > self._fast_refused))
        with self._lock:
            self._running = True
            self._mode = 'fast' if fast else 'loop'
            self._run += 1
            run = self._run
            self._stalls_in_a_row = 0
        if fast:
            self._client.set_and_wait(self._device, 'CCD_FAST_TOGGLE', {'INDI_ENABLED': 'On'})
            self._client.set_and_wait(self._device, 'CCD_FAST_COUNT', {'FRAMES': self.fast_count})
        self._start_exposure()
        Thread(target=self._monitor, args=(run,), daemon=True, name='IndiCameraMonitor').start()

    def _monitor(self, run):
        """PRIVATE: Ask again for an exposure that never delivers an image; stop after max_stall_restarts in a row."""
        while True:
            sleep(0.2)
            with self._lock:
                if not self._running or self._run != run:
                    return
                allowed = self._exposure / 1000 + self.stall_timeout + (1 / self._frame_rate if self._frame_rate else 0)
                quiet = system_time() - max(self._last_blob, self._last_start)
                if quiet <= allowed:
                    continue
                self._stalls_in_a_row += 1
                self.stalled_exposures += 1
                stalls = self._stalls_in_a_row
                self._last_abort = system_time()  # The driver's answer to the abort is not a new failure
                self._has_new_image = False
                self._last_start = system_time()  # Re-arm for the new exposure
            if stalls > self.max_stall_restarts:
                self._log_error('No image after {} restarts; stopping the camera'.format(self.max_stall_restarts))
                try:
                    self.stop()
                except Exception:
                    self._log_warning('Could not stop the camera', exc_info=True)
                return
            self._log_warning('No image {:.1f} s after asking for it; asking again ({} of {})'.format(
                quiet, stalls, self.max_stall_restarts))
            try:
                self._client.send(self._device, 'CCD_ABORT_EXPOSURE', {'ABORT': 'On'})
                sleep(0.1)
                if self._mode == 'fast':
                    self._client.send(self._device, 'CCD_FAST_COUNT', {'FRAMES': self.fast_count})
                self._start_exposure()
            except IndiError:
                self._log_warning('Could not restart exposures', exc_info=True)

    def _stop(self):
        with self._lock:
            self._running = False
            mode, self._mode = self._mode, None
            self._last_abort = system_time()
            self._has_new_image = False
        try:
            self._client.send(self._device, 'CCD_ABORT_EXPOSURE', {'ABORT': 'On'})
        except IndiError:
            self._log_debug('Abort failed', exc_info=True)
        if mode == 'fast':
            try:
                self._client.set_and_wait(self._device, 'CCD_FAST_TOGGLE', {'INDI_DISABLED': 'On'})
            except IndiError:
                self._log_warning('Could not switch off fast exposure', exc_info=True)

    def _restart(self):
        """PRIVATE: Stop and start again (to apply settings that need a new exposure run)."""
        if self.is_running:
            self._stop()
            self._start()

    class _Pause:
        def __init__(self, camera):
            self.camera, self.was_running = camera, camera.is_running
        def __enter__(self):
            if self.was_running:
                self.camera._stop()
        def __exit__(self, *args):
            if self.was_running:
                self.camera._start()

    def _paused(self):
        """PRIVATE: Context in which acquisition is stopped (settings like the frame can't change mid-exposure)."""
        return self._Pause(self)

    def _start_exposure(self):
        """PRIVATE: Start one exposure (loop mode) or a fast-exposure run."""
        with self._lock:
            if not self._running:
                return
            self._last_start = system_time()
            self._exposures_sent += 1
        self._client.send(self._device, 'CCD_EXPOSURE', {'CCD_EXPOSURE_VALUE': self._exposure / 1000})

    def _on_exposure_state(self, vector):
        """PRIVATE: Restart after a failed exposure, or when a fast-exposure run has ended."""
        if not self._running or vector.state not in ('Alert', 'Ok', 'Idle'):
            return
        if vector.state == 'Alert':
            if system_time() - self._last_abort < self.abort_grace and not self._has_new_image:
                return  # The driver reporting our own abort (e.g. a settings change), before any new image
            if self._mode == 'fast':
                # Usually "Rapid exposure not possible since upload time is ...": take single exposures instead, and
                # try fast exposure again only for a longer exposure. The latency of an image is about the upload time,
                # but can be much longer when the computer is busy, so don't take that as the limit
                with self._lock:
                    self._mode = 'loop'
                    self._fast_refused = max(self._exposure, self._fast_refused or 0)
                self._log_warning('Fast exposure failed at {} ms; taking single exposures'.format(self._exposure))
                self._client.send(self._device, 'CCD_FAST_TOGGLE', {'INDI_DISABLED': 'On'})
                Timer(0, self._retry).start()
                return
            self._log_warning('Exposure failed; trying again')
            Timer(0.5, self._retry).start()  # Not here: this runs in the INDI reader thread
        elif self._mode == 'fast':
            fast_count = self._indi('CCD_FAST_COUNT')
            if fast_count is not None and fast_count['FRAMES'] <= 1 and vector['CCD_EXPOSURE_VALUE'] == 0:
                self._client.send(self._device, 'CCD_FAST_COUNT', {'FRAMES': self.fast_count})
                self._start_exposure()

    def _retry(self):
        """PRIVATE: Start again after a failed exposure."""
        if not self._running:
            return
        try:
            if self._mode == 'fast':
                self._client.send(self._device, 'CCD_FAST_COUNT', {'FRAMES': self.fast_count})
            self._start_exposure()
        except IndiError:
            self._log_warning('Could not restart exposures', exc_info=True)

    def _on_blob(self, vector):
        """PRIVATE: A new image (runs in the INDI reader thread)."""
        received = system_time()
        self._last_blob = received
        if not self._running:
            return
        self._stalls_in_a_row = 0
        asked = self._last_start  # Before the next exposure is started
        if self._mode == 'loop':
            # Start the next exposure first, respecting frame_rate
            delay = 0.0 if not self._frame_rate else self._last_start + 1 / self._frame_rate - received
            if delay > 0:
                Timer(delay, self._start_exposure).start()
            else:
                self._start_exposure()
        try:
            image, timestamp, info = self.decode(vector['CCD1'], vector.formats.get('CCD1', ''), received)
        except Exception:
            self._log_warning('Could not read image from INDI', exc_info=True)
            return
        if abs(info['exposure'] * 1000 - self._exposure) > max(0.01 * self._exposure, 0.01):
            self.dropped_frames += 1  # Taken before the exposure setting changed
            return
        if received - asked >= info['exposure']:  # Else it was still on its way when the exposures were aborted
            self._has_new_image = True
        self.last_frame_info = info
        self._new_image(image, timestamp)

    def decode(self, blob, fmt='.fits', received=None):
        """Decode an image BLOB from the driver. Returns (image, timestamp, info) with the 2D image, the
        mid-exposure UTC datetime and a dict of details."""
        from astropy.io import fits
        if fmt and fmt.lower() not in ('.fits', '.fit', '.fts'):
            raise ValueError('Unsupported image format {} (use FITS)'.format(fmt))
        with fits.open(io.BytesIO(blob)) as hdul:
            header = hdul[0].header
            data = np.asarray(hdul[0].data)
        if data.ndim == 3:  # Colour planes
            data = data.sum(axis=0, dtype=np.uint32)
            data = np.clip(data, 0, 65535).astype(np.uint16)
        if str(header.get('ROWORDER', 'TOP-DOWN')).strip().upper() == 'BOTTOM-UP':
            data = data[::-1]
        bayer = header.get('BAYERPAT')
        if bayer and self.bayer_bin:
            h, w = (data.shape[0] // 2) * 2, (data.shape[1] // 2) * 2
            data = data[:h, :w].reshape(h // 2, 2, w // 2, 2).sum(axis=(1, 3), dtype=np.uint32)
            data = np.clip(data, 0, 65535).astype(np.uint16)
        exposure = float(header.get('EXPTIME', self._exposure / 1000))
        start = header.get('DATE-OBS')
        if start:
            start = datetime.fromisoformat(str(start).strip()).replace(tzinfo=timezone.utc).timestamp()
            source = 'DATE-OBS'
        else:
            start = (received or system_time()) - exposure
            source = 'arrival'
        timestamp = datetime.fromtimestamp(start + exposure / 2, timezone.utc)
        info = {'exposure': exposure, 'start': start, 'timestamp_source': source, 'bayer': bayer,
                'received': received, 'latency': None if received is None else received - (start + exposure)}
        return np.ascontiguousarray(data), timestamp, info


class IndiMount(_IndiDevice, Mount, model='indi'):
    """A mount controlled through an INDI driver that sets *axis* rates with TELESCOPE_TRACK_RATE.

    The identity is 'Device name' or 'Device name@host:port'.

    Rates:
        set_rate_alt_az(alt, azi) sends TRACK_RATE_DE = alt and TRACK_RATE_RA = azi, in arcseconds per second, with
        custom tracking on. This is how the modified Celestron driver works; most INDI drivers with custom
        rates use RA/Dec sky rates instead, which only suit equatorial mounts (see below). INDI refuses to reverse a
        rate while tracking, so a rate is reversed through zero. If the driver refuses that too, tracking is switched
        off, the rate set, and tracking switched on again.

    Position:
        From MOUNT_AXES (PRIMARY = azimuth, SECONDARY = altitude) if the driver has it, otherwise HORIZONTAL_COORD,
        otherwise EQUATORIAL_EOD_COORD converted to alt/az with the driver's GEOGRAPHIC_COORD. Drivers send positions
        every polling period (often 1 s), so the position is extrapolated from the driver's timestamp with the
        commanded rates.

    Equatorial mounts (equatorial = True, set after connecting):
        The two axes are hour angle ("azimuth", degrees, positive west) and declination ("altitude", positive north).
        For any driver whose TELESCOPE_TRACK_RATE is a rate in these two angles: 15.04 arcsec/s in RA follows the stars,
        0 stands still. That is INDI's convention, but some drivers add the RA rate to sidereal tracking instead, or
        ignore the declination rate (see docs/hardware.rst). The position is read from EQUATORIAL_EOD_COORD. Use it with
        System.alignment.set_alignment_equatorial(), and set max_rate to what the mount can do: the limits of
        TELESCOPE_TRACK_RATE are often far higher.

    Rate limit:
        From the TELESCOPE_TRACK_RATE limits (often 16384 arcsec/s, about 4.55 deg/s).
    """
    _interface = 1  # TELESCOPE_INTERFACE
    answer_timeout = 2.0  # Seconds to wait for the driver to react to a rate command
    # A rate command returns as soon as the driver answers, but the driver then passes it on to the mount (for a
    # Celestron, over a 9600 baud serial line). Without a period a 5 degree slew sent thousands of commands a second.
    # 5 Hz, as the tracking loop.
    slew_update_period = 0.2
    _driver_properties = ('equatorial',)

    def __init__(self, *args, **kwargs):
        self._client = None
        self._device = None
        self._position_source = None
        self._rate_history = [(0.0, 0.0, 0.0)]  # (time, alt rate, az rate) of recent rate commands, deg/s
        self._equatorial = False
        self._altitude_limit = None  # alt_limit from before equatorial was set
        self._lock = Lock()
        self.reversals = 0  # Number of times tracking was switched off and on to reverse a rate
        super().__init__(*args, **kwargs)

    def _check_identity(self, identity):
        return self._indi_check_identity(identity)

    def _connect(self):
        client = self._indi_connect()
        try:
            for name in ('TELESCOPE_TRACK_RATE', 'TELESCOPE_TRACK_MODE', 'TELESCOPE_TRACK_STATE'):
                try:
                    self._indi_wait(name, 10)
                except IndiError:
                    raise RuntimeError('INDI mount {} has no {}: it can not take rate commands. INDI mounts need a '
                                       'driver with custom axis rates (see openpogs.hardware.indi).'.format(
                                           self._device, name)) from None
            for name in ('MOUNT_AXES', 'HORIZONTAL_COORD', 'EQUATORIAL_EOD_COORD'):
                if self._indi(name) is not None:
                    self._position_source = name
                    break
            else:
                raise RuntimeError('INDI mount {} reports no position'.format(self._device))
            if self._position_source == 'EQUATORIAL_EOD_COORD':
                self._indi_wait('GEOGRAPHIC_COORD')
            limits = self._indi('TELESCOPE_TRACK_RATE').limits
            rate_limit = []
            for element in ('TRACK_RATE_DE', 'TRACK_RATE_RA'):
                low, high, _ = limits.get(element, (0, 0, 0))
                rate_limit.append(min(abs(low), abs(high)) / 3600 if high > low else None)
            self._rate_limit = tuple(rate_limit)
            self._max_rate = tuple(m if lim is None else min(m, lim) for m, lim in zip(self._max_rate, rate_limit))
            park = self._indi('TELESCOPE_PARK')
            if park is not None and park['PARK'] == 'On':
                self._log_info('Unparking')
                client.set_and_wait(self._device, 'TELESCOPE_PARK', {'UNPARK': 'On'}, timeout=60)
            self._send_rates(0.0, 0.0)
            client.set_and_wait(self._device, 'TELESCOPE_TRACK_MODE', {'TRACK_CUSTOM': 'On'},
                                ok_states=('Ok', 'Idle', 'Busy'))
            # If it is already tracking (e.g. after a GoTo), drivers may not answer a second TRACK_ON
            if self._indi('TELESCOPE_TRACK_STATE')['TRACK_ON'] != 'On':
                self._tracking(True)
        except BaseException:
            client.close()
            self._client = None
            raise

    def _disconnect(self):
        try:
            self._send_rates(0.0, 0.0)  # Mounts may keep the last rates and use them when tracking is next switched on
        except Exception:
            self._log_warning('Could not set the rates to zero', exc_info=True)
        try:
            self._tracking(False)
        except Exception:
            self._log_warning('Could not switch off tracking', exc_info=True)
        if self._client is not None:
            self._client.close()
        self._client = None

    @property
    def position_source(self):
        """str: The INDI property the position is read from."""
        return self._position_source

    @property
    def equatorial(self):
        """bool: Get or set if the axes are hour angle ("azimuth") and declination ("altitude"), for a driver of an
        equatorial mount that takes hour angle and declination rates. Default False. The limits are then of these
        axes too. Changing it to True sets alt_limit to (-90, 90), as declinations are often negative, and changing it
        back restores the altitude limits. azi_limit stays the same, so set the hour angles that are safe."""
        return self._equatorial
    @equatorial.setter
    def equatorial(self, equatorial):
        equatorial = bool(equatorial)
        if equatorial:
            assert self.is_init, 'Must be initialised'
            for name in ('EQUATORIAL_EOD_COORD', 'GEOGRAPHIC_COORD'):
                self._indi_wait(name)
            if not self._equatorial:
                self._altitude_limit = self.alt_limit
                self.alt_limit = (-90, 90)
        elif self._equatorial:
            self.alt_limit = self._altitude_limit
        self._equatorial = equatorial
        self._log_debug('Set equatorial to: ' + str(equatorial))

    def _tracking(self, on):
        self._client.set_and_wait(self._device, 'TELESCOPE_TRACK_STATE', {'TRACK_ON' if on else 'TRACK_OFF': 'On'},
                                  ok_states=('Ok', 'Idle', 'Busy'))

    def _send_rates(self, alt, azi):
        """PRIVATE: Send TRACK_RATE (axis rates in arcsec/s). Returns (accepted, messages); the time it was sent is
        in self._sent (the driver applies the rate when it gets it, not when its answer arrives here)."""
        self._sent = system_time()
        vector, messages = self._client.send_and_answer(self._device, 'TELESCOPE_TRACK_RATE',
                                                        {'TRACK_RATE_RA': azi * 3600, 'TRACK_RATE_DE': alt * 3600},
                                                        timeout=self.answer_timeout)
        refused = vector.state == 'Alert' or any('error' in m.lower() or 'cannot' in m.lower() for m in messages)
        return not refused, messages

    def _set_rate_alt_az(self, alt, azi):
        with self._lock:
            history = []
            # INDI refuses to go from one direction to the other while tracking, but not to go through zero. So the mount
            # keeps tracking, and an axis that doesn't reverse keeps moving; the firmware reverses the motor.
            _, last_alt, last_azi = self._rate_history[-1]
            if alt * last_alt < 0 or azi * last_azi < 0:
                via = (0.0 if alt * last_alt < 0 else alt, 0.0 if azi * last_azi < 0 else azi)
                if self._send_rates(*via)[0]:
                    history.append((self._sent, *via))
            accepted, messages = self._send_rates(alt, azi)
            if not accepted:
                # Usually "Cannot reverse tracking while tracking is engaged": switch tracking off and on around it.
                # The mount stops while tracking is off; note that for the position extrapolation.
                self._log_debug('Driver refused the rate ({}), switching tracking off and on'.format(messages))
                history.append((system_time(), 0.0, 0.0))
                self._tracking(False)
                accepted, messages = self._send_rates(alt, azi)
                history.append((system_time(), alt, azi))
                self._tracking(True)
                if accepted:
                    # Some drivers (e.g. the INDI telescope simulator) only apply a rate received while tracking
                    accepted, messages = self._send_rates(alt, azi)
                self.reversals += 1
                if not accepted:
                    raise AssertionError('INDI mount refused the rates: ' + '; '.join(messages))
            self._rate_history = (self._rate_history + history + [(self._sent, alt, azi)])[-50:]

    def _get_alt_az(self):
        with self._lock:
            return self._extrapolated_position()

    def _raw_position(self):
        """PRIVATE: (alt, az, time) of the latest position from the driver. The time is when it arrived here: INDI
        timestamps are often only to the second, and come from the driver's computer clock."""
        vector = self._indi('EQUATORIAL_EOD_COORD' if self._equatorial else self._position_source)
        t = vector.received or system_time()
        if self._equatorial:
            return vector['DEC'], hour_angle(vector['RA'], self._indi('GEOGRAPHIC_COORD')['LONG'], t), t
        if self._position_source == 'MOUNT_AXES':
            return vector['SECONDARY'], vector['PRIMARY'], t
        if self._position_source == 'HORIZONTAL_COORD':
            return vector['ALT'], vector['AZ'], t
        geo = self._indi('GEOGRAPHIC_COORD')
        alt, az = equatorial_to_horizontal(vector['RA'], vector['DEC'], geo['LAT'], geo['LONG'], t)
        return alt, az, t

    def _extrapolated_position(self):
        """PRIVATE: Latest position from the driver, moved on to now with the rates commanded since it was measured.
        """
        alt, az, t = self._raw_position()
        now = system_time()
        # Clock mismatch between computers, or very old data: don't extrapolate. Except for equatorial mounts: INDI only
        # sends RA/Dec when they change, so while following a star the latest position gets old.
        if not 0 <= now - t < (np.inf if self._equatorial else 30):
            return alt, az
        # With an unchanged RA the hour angle grows at the sidereal rate, however old the position is. Only the motion
        # relative to the stars comes from the rates. It soon brings a new position, so a short history is enough.
        sky_rate = SIDEREAL_RATE if self._equatorial else 0.0
        az += sky_rate * (now - t)
        # Integrate the commanded rates over [t, now]
        history = self._rate_history
        for i, (start, alt_rate, az_rate) in enumerate(history):
            end = history[i + 1][0] if i + 1 < len(history) else now
            overlap = min(end, now) - max(start, t)
            if overlap > 0:
                alt += alt_rate * overlap
                az += (az_rate - sky_rate) * overlap
        return alt, az


def hour_angle(ra_hours, lon, posix):
    """Hour angle (degrees, -180 to 180, positive west) of RA (hours) of date at longitude lon (degrees, east positive)
    at time posix."""
    from ..sim.sky import skyfield_time
    return float((skyfield_time(posix).gast * 15 + lon - ra_hours * 15 + 180) % 360 - 180)


def equatorial_to_horizontal(ra_hours, dec, lat, lon, posix):
    """Alt/az (degrees) of RA (hours) / Dec (degrees) of date for an observer at lat/lon (degrees, east positive) at
    time posix, without refraction. Uses Greenwich apparent sidereal time."""
    from ..sim.sky import skyfield_time
    gast = skyfield_time(posix).gast  # hours
    ha = np.deg2rad((gast + lon / 15 - ra_hours) * 15)
    dec, lat = np.deg2rad(dec), np.deg2rad(lat)
    alt = np.arcsin(np.sin(dec) * np.sin(lat) + np.cos(dec) * np.cos(lat) * np.cos(ha))
    az = np.arctan2(-np.cos(dec) * np.sin(ha), np.sin(dec) * np.cos(lat) - np.cos(dec) * np.sin(lat) * np.cos(ha))
    return float(np.rad2deg(alt)), float(np.rad2deg(az) % 360)
