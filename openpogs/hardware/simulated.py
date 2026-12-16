"""Simulated mount and camera
============================

Model 'sim' for both Mount and Camera, for testing OpenPOGS without hardware or a clear night.

- SimMount: a two-axis mount that moves at the commanded rates and remembers its path, so a simulated camera can
  draw exactly what it saw during each exposure.
- SimCamera: draws images of the satellite (the System's target) and the stars where the mount points, with motion
  blur, sky background and noise (see openpogs.sim.render).

Both run on openpogs.sim.clock (real speed, adjustable start time). To fly a pass at any time, set the clock and patch
astropy so pypogs uses the same time::

    from openpogs.sim.clock import clock
    from openpogs.hardware.simulated import attach

    clock.set_time(datetime(2026, 10, 17, 7, 35, tzinfo=timezone.utc))
    with clock.patch_astropy():
        system = openpogs.System()
        system.add_mount(model='sim', identity='mount')
        system.add_coarse_camera(model='sim', identity='coarse')
        system.alignment.set_location_lat_lon(37.98, 23.73, 100)
        system.alignment.set_alignment_enu()
        system.target.set_target_from_tle(tle)
        attach(system)  # The cameras use the System's mount, location and target
        ...

Errors can be added on purpose to test acquisition and the controllers: SimMount.sky_offset (the mount is not where
pypogs' alignment thinks), SimMount.periodic_error (a worm error, an openpogs.pec model), SimCamera.boresight_offset
(camera not parallel to the mount axis), SimCamera.tle_time_offset (satellite ahead of or behind its TLE),
SimCamera.timestamp_error.
"""

# Standard imports:
from dataclasses import replace
from datetime import datetime, timezone
from threading import Thread, Event, Lock
from time import sleep, monotonic

# External imports:
import numpy as np

# Internal imports:
from .base import Mount, Camera
from ..sim import render as sim_render
from ..sim.clock import clock as default_clock
from ..sim.sky import Observer, Satellite, StarCatalog, flux_from_magnitude


class SimMount(Mount, model='sim'):
    """A simulated two-axis mount. The identity can be any string.

    The axes move at exactly the commanded rates (no acceleration limit), starting from start_alt_az. Each command
    takes command_delay seconds, like a serial command to a real mount. The mount's path is kept for history_length
    seconds, see encoder_alt_az_at() and sky_alt_az_at().

    The mount's own goto (rate_control=False) is not supported.

    periodic_error (openpogs.pec.PeriodicErrorModel or None, default None) adds a periodic (worm) error: where the mount
    really points is its encoder angles minus periodic_error.error(encoder angles), plus sky_offset. The encoders,
    and so get_alt_az(), don't see it, like the motor-side encoders of a Celestron CPC.
    """
    _rate_limit = (6.0, 6.0)
    _driver_properties = ('start_alt_az', 'sky_offset', 'command_delay')

    def __init__(self, *args, clock=None, **kwargs):
        self.clock = clock or default_clock
        self._start_alt_az = (0.0, 0.0)
        self._sky_offset = (0.0, 0.0)
        self.periodic_error = None
        self.command_delay = 0.005
        self.history_length = 120.0
        self._segments = np.zeros((0, 5))  # rows: start time (POSIX s), alt, az, alt rate, az rate
        self._latest = (0.0, 0.0)  # Latest clock time seen, and monotonic() at that moment
        self._lock = Lock()
        super().__init__(*args, **kwargs)

    @property
    def start_alt_az(self):
        """tuple of float: Get or set the (alt, az) encoder angles in degrees when the mount is initialised."""
        return self._start_alt_az
    @start_alt_az.setter
    def start_alt_az(self, pos):
        self._start_alt_az = tuple(float(x) for x in pos)

    @property
    def sky_offset(self):
        """tuple of float: Get or set where the mount really points minus its encoder angles, (alt, az) degrees.
        Simulates an alignment error: pypogs believes the encoders, the cameras see the real sky. Default (0, 0)."""
        return self._sky_offset
    @sky_offset.setter
    def sky_offset(self, offset):
        self._sky_offset = tuple(float(x) for x in offset)

    def set_position(self, alt, az):
        """Move the axes to (alt, az) degrees instantly (keeping the current rates). For setting up tests."""
        with self._lock:
            t = self._now()
            self._append(t, alt, az, *self._segments[-1, 3:])

    def encoder_alt_az_at(self, posix):
        """Encoder angles (alt, az) in degrees, shape (N, 2), at times posix (array of POSIX seconds) in the past
        history_length seconds. Angles are not wrapped.

        If the clock is changed (clock.set_time()), the mount continues from where it was, and the path before is
        forgotten at the next command."""
        posix = np.atleast_1d(np.asarray(posix, dtype=float))
        with self._lock:
            seg = self._segments.copy()
        i = np.clip(np.searchsorted(seg[:, 0], posix, side='right') - 1, 0, None)
        dt = (posix - seg[i, 0])[:, None]
        return seg[i, 1:3] + seg[i, 3:5] * dt

    def sky_alt_az_at(self, posix):
        """Where the mount really points, (alt, az) in degrees, shape (N, 2): encoder angles plus sky_offset, minus
        the periodic_error if set."""
        encoder = self.encoder_alt_az_at(posix)
        sky = encoder + np.array(self._sky_offset)
        if self.periodic_error is not None:
            sky -= self.periodic_error.error(encoder)
        return sky

    def _now(self):
        """PRIVATE: Current clock time (call with the lock held).

        If the clock was changed (clock.set_time()) since the last call, the path is restarted at the new time from
        where the mount really is, so a jump of the clock doesn't move the mount."""
        t, real = self.clock.timestamp(), monotonic()
        expected = self._latest[0] + (real - self._latest[1])
        if abs(t - expected) > 0.01:
            last = self._segments[-1]
            pos = last[1:3] + last[3:5] * (expected - last[0])
            self._segments = np.array([[t, pos[0], pos[1], last[3], last[4]]])
        self._latest = (t, real)
        return t

    def _append(self, t, alt, az, alt_rate, az_rate):
        """PRIVATE: Start a new path segment (call with the lock held). Drops segments older than history_length."""
        seg = np.vstack((self._segments, [t, alt, az, alt_rate, az_rate]))
        old = np.nonzero(seg[:, 0] < t - self.history_length)[0]
        if old.size > 1:
            seg = seg[old[-1]:]  # Keep the last segment that started before the cut, it covers the cut time
        self._segments = seg

    def _check_identity(self, identity):
        return str(identity)

    def _connect(self):
        with self._lock:
            self._latest = (self.clock.timestamp(), monotonic())
            self._segments = np.array([[self._latest[0], *self._start_alt_az, 0.0, 0.0]])

    def _disconnect(self):
        pass

    def _get_alt_az(self):
        sleep(self.command_delay)
        with self._lock:
            t = self._now()
        return tuple(self.encoder_alt_az_at(t)[0])

    def _set_rate_alt_az(self, alt, azi):
        sleep(self.command_delay)
        with self._lock:
            t = self._now()
            last = self._segments[-1]
            pos = last[1:3] + last[3:5] * (t - last[0])
            self._append(t, pos[0], pos[1], alt, azi)


# Camera presets, loosely based on the test hardware. zero_point is electrons per second from a magnitude 0 star:
# about 1.4e10 e-/s per square metre of aperture for a mono sensor with ~70% QE.
PRESETS = {
    # Wide-field coarse camera (e.g. ZWO ASI120 Mini, 3.75 um pixels, ~19 mm focal length): 14.4 x 10.8 degrees
    'coarse': dict(sensor=sim_render.Sensor(width=1280, height=960, pixel_scale=40.6, psf_fwhm=1.8, read_noise=4.0,
                                            gain=1.0, bias=100.0, max_adu=4095),
                   aperture_area=0.0003, exposure=100.0, frame_rate=10.0),
    # Fine camera behind the telescope (e.g. ZWO ASI662 on an 8-11" telescope, binned): 19 x 11 arcminutes
    'fine': dict(sensor=sim_render.Sensor(width=1920, height=1080, pixel_scale=0.6, psf_fwhm=1.5, read_noise=2.0,
                                          gain=1.0, bias=100.0, max_adu=65535),
                 aperture_area=0.028, exposure=20.0, frame_rate=20.0),
}
PRESETS['star'] = PRESETS['coarse']

_default_stars = None


def default_stars():
    """StarCatalog: The tetra3 default database stars (loaded once)."""
    global _default_stars
    if _default_stars is None:
        _default_stars = StarCatalog.from_tetra3()
    return _default_stars


class SimCamera(Camera, model='sim'):
    """A simulated camera drawing the satellite and stars where its mount points.

    The identity is a preset: 'coarse' (14.4 x 10.8 degrees, 40.6"/px), 'fine' (19 x 11 arcminutes, 0.6"/px) or
    'star' (same as coarse). Every setting can be changed afterwards.

    What it draws comes from (in order of priority): the attributes mount, observer, satellite and stars if set,
    otherwise the System given to attach(): its mount, location and target. Stars default to the tetra3 database.
    Without a mount or location the camera only draws background and noise.

    Each frame is exposed from t to t + exposure_time on the simulation clock, drawn using the mount's path during
    that time (exact for SimMount; for other mounts, the current position and the last commanded rates), and
    delivered with the timestamp of the middle of the exposure (plus timestamp_error).
    """
    _driver_properties = ('exposure_time', 'frame_rate', 'size_readout', 'satellite_magnitude', 'sky_brightness',
                          'seeing', 'true_pixel_scale', 'true_rotation', 'boresight_offset', 'tle_time_offset',
                          'timestamp_error')

    def __init__(self, *args, clock=None, **kwargs):
        self.clock = clock or default_clock
        self.system = None
        self.mount = None
        self.observer = None
        self.satellite = None
        self.stars = None
        self.satellite_magnitude = 4.0
        self.sky_brightness = 19.5  # magnitudes per square arcsecond (suburban sky)
        self.seeing = 3.0  # arcseconds FWHM
        self.boresight_offset = (0.0, 0.0)  # (alt, az) arcseconds on the sky
        self.tle_time_offset = 0.0  # seconds
        self.timestamp_error = 0.0  # seconds
        self.seed = None  # Noise random seed, for repeatable images
        self.last_frame_info = {}
        self._preset = None
        self._thread = None
        self._stop_event = Event()
        self._observer_cache = (None, None)
        self._satellite_cache = (None, None)
        super().__init__(*args, **kwargs)

    # Settings
    def _check_identity(self, identity):
        identity = str(identity).lower()
        assert identity in PRESETS, 'Unknown preset ' + identity + ', use one of ' + str(tuple(PRESETS))
        preset = PRESETS[identity]
        self.sensor = replace(preset['sensor'])
        self._sensor_max = (self.sensor.width, self.sensor.height)
        self.aperture_area = preset['aperture_area']
        self._exposure = preset['exposure']
        self._frame_rate = preset['frame_rate']
        self._plate_scale = self.sensor.pixel_scale  # pypogs' setting starts at the true value
        return identity

    @property
    def exposure_time(self):
        """float: Get or set the exposure time in milliseconds."""
        return self._exposure
    @exposure_time.setter
    def exposure_time(self, ms):
        assert float(ms) > 0, 'Exposure must be positive'
        self._exposure = float(ms)

    @property
    def frame_rate(self):
        """float: Get or set the frame rate in Hz. The camera can't go faster than the exposure time allows, or
        than the computer can draw the images."""
        return self._frame_rate
    @frame_rate.setter
    def frame_rate(self, hz):
        assert float(hz) > 0, 'Frame rate must be positive'
        self._frame_rate = float(hz)

    @property
    def size_max(self):
        """tuple of int: Get the full sensor size (width, height) in pixels."""
        return self._sensor_max

    @property
    def size_readout(self):
        """tuple of int: Get or set the readout size (width, height) in pixels, centred on the sensor."""
        return (self.sensor.width, self.sensor.height)
    @size_readout.setter
    def size_readout(self, size):
        if isinstance(size, (int, float)):
            size = (size, size)
        size = tuple(int(x) for x in size)
        if not (0 < size[0] <= self._sensor_max[0] and 0 < size[1] <= self._sensor_max[1]):
            raise ValueError('Readout size must be between 1 and ' + str(self._sensor_max))
        self.sensor = replace(self.sensor, width=size[0], height=size[1])

    @property
    def true_pixel_scale(self):
        """float: Get or set the real pixel scale (arcsec/pixel) used to draw. pypogs' plate_scale should match."""
        return self.sensor.pixel_scale
    @true_pixel_scale.setter
    def true_pixel_scale(self, arcsec):
        self.sensor = replace(self.sensor, pixel_scale=float(arcsec))

    @property
    def true_rotation(self):
        """float: Get or set the real rotation (degrees) of the image relative to the mount axes. pypogs' rotation
        should match."""
        return self.sensor.rotation
    @true_rotation.setter
    def true_rotation(self, degrees):
        self.sensor = replace(self.sensor, rotation=float(degrees))

    @property
    def is_running(self):
        return self.is_init and self._thread is not None and self._thread.is_alive()

    def _connect(self):
        pass

    def _disconnect(self):
        pass

    def _start(self):
        self._stop_event.clear()
        self._thread = Thread(target=self._run, name=self.name + 'Sim', daemon=True)
        self._thread.start()

    def _stop(self):
        self._stop_event.set()
        self._thread.join()

    # Scene
    def _resolve(self):
        """PRIVATE: Find the mount, observer, satellite and stars to draw with."""
        system = self.system
        mount = self.mount or (system.mount if system is not None else None)
        observer = self.observer
        if observer is None and system is not None and system.alignment.is_located:
            location = tuple(system.alignment.get_location_lat_lon_height())
            if self._observer_cache[0] != location:
                self._observer_cache = (location, Observer(*location))
            observer = self._observer_cache[1]
        satellite = self.satellite
        if satellite is None and system is not None and system.target.has_target:
            target = system.target.target_object
            from skyfield.sgp4lib import EarthSatellite
            if isinstance(target, EarthSatellite):
                if self._satellite_cache[0] is not target:
                    self._satellite_cache = (target, Satellite(target))
                satellite = self._satellite_cache[1]
        if satellite is not None:
            satellite.magnitude = self.satellite_magnitude
            satellite.time_offset = self.tle_time_offset
        stars = self.stars if self.stars is not None else default_stars()
        return mount, observer, satellite, stars

    def _pointing_function(self, mount, t_start, exposure):
        """PRIVATE: pointing(t) -> (N, 2) camera boresight (alt, az) in degrees, t in seconds from t_start."""
        if hasattr(mount, 'sky_alt_az_at'):
            path = lambda t: mount.sky_alt_az_at(t_start + t)
        else:
            alt, az = mount.get_alt_az()
            state = mount.state_cache or {}
            rates = np.array([state.get('alt_rate', 0.0), state.get('azi_rate', 0.0)])
            path = lambda t: np.array([alt, az]) + rates * (np.asarray(t)[:, None] - exposure)
        d_alt, d_az = self.boresight_offset
        def pointing(t):
            p = path(np.asarray(t, dtype=float)).copy()
            p[:, 0] += d_alt / 3600
            p[:, 1] += d_az / 3600 / np.cos(np.deg2rad(np.clip(p[:, 0], -89, 89)))
            return p
        return pointing

    def render_frame(self, t_start, exposure, rng=None):
        """Draw the exposure from t_start (POSIX seconds) lasting exposure (seconds). Returns a uint16 image.

        Also stores information about the frame in last_frame_info (sources drawn, drawing steps, satellite pixel
        position at mid-exposure).
        """
        sensor = replace(self.sensor, psf_fwhm=float(np.hypot(self.seeing / self.sensor.pixel_scale,
                                                              self.sensor.psf_fwhm)))
        mount, observer, satellite, stars = self._resolve()
        zero_point = 1.4e10 * self.aperture_area
        background = flux_from_magnitude(self.sky_brightness, zero_point) * sensor.pixel_scale ** 2
        info = {'t_start': t_start, 'exposure': exposure, 'satellite_xy': None, 'stars': 0, 'steps': 0}
        signal = np.zeros((sensor.height, sensor.width))
        if mount is not None and mount.is_init and observer is not None:
            pointing = self._pointing_function(mount, t_start, exposure)
            # Stars that may cross the field during the exposure
            p3 = pointing(np.array([0, exposure / 2, exposure]))
            motion = np.degrees(np.arccos(np.clip(np.sum(sim_render.unit_vectors(p3[0])
                                                         * sim_render.unit_vectors(p3[-1])), -1, 1)))
            radius = np.hypot(sensor.width, sensor.height) / 2 * sensor.pixel_scale / 3600 + motion + 0.1
            index = stars.near(observer.radec_of(p3[1], t_start + exposure / 2), radius)
            flux = list(flux_from_magnitude(stars.magnitude[index], zero_point))
            parts = [lambda t, index=index: stars.alt_az(observer, t_start + t, index)]
            if satellite is not None:
                flux.append(flux_from_magnitude(satellite.magnitude, zero_point))
                parts.append(lambda t: satellite.alt_az(observer, t_start + t)[None])
            sources = lambda t: np.concatenate([part(np.asarray(t, dtype=float)) for part in parts], axis=0)
            signal, steps = sim_render.render_signal(sensor, exposure, pointing, sources, np.array(flux))
            info.update(stars=int(index.size), steps=steps)
            if satellite is not None:
                x, y = sim_render.project(sensor, pointing(np.array([exposure / 2])),
                                          satellite.alt_az(observer, t_start + exposure / 2)[None])
                info['satellite_xy'] = (float(x[0, 0]), float(y[0, 0]))
        self.last_frame_info = info
        return sim_render.add_noise(sensor, signal, exposure, background, rng)

    def _run(self):
        """PRIVATE: Acquisition loop."""
        rng = np.random.default_rng(self.seed)
        while not self._stop_event.is_set():
            t_start = self.clock.timestamp()
            exposure = self._exposure / 1000
            period = max(1 / self._frame_rate, exposure)
            # Wait for the exposure to end (pointing during it is only known afterwards)
            if self._stop_event.wait(max(0.0, t_start + exposure - self.clock.timestamp())):
                break
            try:
                image = self.render_frame(t_start, exposure, rng)
            except Exception:
                self._log_exception('Failed to draw simulated image')
                self._stop_event.wait(0.5)
                continue
            timestamp = datetime.fromtimestamp(t_start + exposure / 2 + self.timestamp_error, timezone.utc)
            self._new_image(image, timestamp)
            self._stop_event.wait(max(0.0, t_start + period - self.clock.timestamp()))


def attach(system):
    """Let every simulated camera in a pypogs System draw the System's mount, location and target."""
    for camera in {system.star_camera, system.coarse_camera, system.fine_camera}:
        if isinstance(camera, SimCamera):
            camera.system = system
