"""Measures the rotation and plate scale of the cameras, and where the target has to be in the coarse camera to be seen in
the fine camera, by moving the telescope a little around a star.

Usually started with System.calibrate_cameras(), or in *Setup and profiles* of the GUI::

    calibration = system.calibrate_cameras()  # The target is a star, which is in view
    calibration.wait()
    print(calibration.cameras['coarse_camera'].rotation)
    calibration.apply()

The telescope follows the star and stops at five places around it. How the star moves in the images when the mount moves
gives everything that is measured. It always gets to these places in the same directions, so that backlash of the gears
doesn't matter much.
"""

from datetime import timezone
from threading import Event, Thread
from time import monotonic, sleep

import numpy as np
from astropy.coordinates import SkyCoord
from astropy.time import Time as apy_time
from scipy import ndimage

CAMERAS = {'coarse_camera': 'Coarse camera', 'fine_camera': 'Fine camera', 'star_camera': 'Star camera'}
_EDGE = 15  # pixels
_TOO_SLOW = 'The maximum rate of the mount is too low to follow the star'
# Where to stop (azimuth, altitude), in units of the span and in the direction the star moves. The first is only passed
_PLACES = np.array([(-1, -1), (-.5, -.5), (0, -.5), (.5, -.5), (.5, 0), (.5, .5)])


def find_spot(image):
    """Find the brightest star in an image.

    Args:
        image (numpy.ndarray): A 2D image.

    Returns:
        numpy.ndarray or None: Pixels right of and above the centre of the image. None if there is no star.
    """
    smooth = ndimage.median_filter(image, 3)  # Without hot pixels
    background = np.median(smooth)
    noise = 1.4826 * np.median(np.abs(smooth - background))
    labels, count = ndimage.label(smooth > background + 8 * max(noise, 1))
    if count == 0:
        return None
    index = np.arange(1, count + 1)
    brightest = labels == index[np.argmax(ndimage.sum(smooth - background, labels, index))]
    if brightest.sum() < 3:
        return None
    rows, columns = np.nonzero(ndimage.binary_dilation(brightest, iterations=2))
    weight = np.clip(image[rows, columns] - background, 0, None)
    height, width = image.shape
    return np.array([np.average(columns, weights=weight) + .5 - width / 2,
                     height / 2 - np.average(rows, weights=weight) - .5])


def _is_near_edge(spot, shape):
    return abs(spot[0]) > shape[1] / 2 - _EDGE or abs(spot[1]) > shape[0] / 2 - _EDGE


class CameraCalibration:
    """What was measured for a camera.

    Args:
        offsets (array_like): (N, 2) where the star was relative to where the mount pointed, (azimuth on the sky,
            altitude) in arcseconds.
        spots (array_like): (N, 2) where the star was in the image, pixels right of and above the centre.

    Attributes:
        rotation (float): For Camera.rotation, degrees.
        plate_scale (float): Arcseconds per pixel of the image, so with binning if there is any.
        is_mirrored (bool): If the image has to be flipped. The rotation is that of the flipped image.
        movement (float): How far the star moved in the image, in pixels, along the axis with the smallest movement.
        residual (float): How far the star was from where it should have been, median in pixels.
        distortion (float): How different the two axes are, 0 if they are at right angles and have the same scale.
    """
    def __init__(self, offsets, spots):
        offsets, spots = np.asarray(offsets, dtype=float), np.asarray(spots, dtype=float)
        self._middle = offsets.mean(axis=0)
        x = np.column_stack((offsets - self._middle, np.ones(len(offsets))))
        good = np.ones(len(x), bool)
        for _ in range(3):  # Without outliers
            solution = np.linalg.lstsq(x[good], spots[good], rcond=None)[0]
            error = np.hypot(*(spots - x @ solution).T)
            good = error <= max(3 * np.median(error), 1)
        matrix, self._centre = solution[:2].T, solution[2]  # pixels per arcsecond
        self.movement = float(np.min(np.hypot(*matrix) * np.ptp(offsets, axis=0)))
        self.residual = float(np.median(error))
        self.is_mirrored = bool(np.linalg.det(matrix) < 0)
        if self.is_mirrored:
            matrix, self._centre = matrix * [[-1], [1]], self._centre * [-1, 1]
        self._matrix = matrix
        size = np.sqrt(abs(np.linalg.det(matrix)))
        self.plate_scale = float(1 / size) if size > 0 else np.inf
        cos, sin = matrix[0, 0] + matrix[1, 1], matrix[1, 0] - matrix[0, 1]  # The rotation nearest to the matrix
        self.rotation = float(np.degrees(np.arctan2(sin, cos)))
        ideal = size * np.array([[np.cos(np.arctan2(sin, cos)), -np.sin(np.arctan2(sin, cos))],
                                 [np.sin(np.arctan2(sin, cos)), np.cos(np.arctan2(sin, cos))]])
        self.distortion = float(np.linalg.norm(matrix - ideal) / np.linalg.norm(ideal)) if size > 0 else np.inf

    def get_spot(self, offset):
        """numpy.ndarray: Where a star with this offset is in the (flipped) image, pixels from the centre."""
        return self._matrix @ (np.asarray(offset) - self._middle) + self._centre

    def get_offset(self, spot):
        """numpy.ndarray: The offset of a star at this place in the (flipped) image. The reverse of get_spot()."""
        return np.linalg.solve(self._matrix, np.asarray(spot) - self._centre) + self._middle

    def check(self):
        """Raises AssertionError if this can't be right."""
        assert self.movement >= 20, 'the star hardly moved in the image. The mount may have too much backlash'
        assert self.distortion < .1 and self.residual < max(1, .05 * self.movement), \
            'the star did not move as the mount did. Clouds, wind, backlash or another star may be the reason'


class _Stopped(AssertionError):
    pass


class Calibration:
    """Calibrates the cameras of a System that see the star which is its target. Created by System.calibrate_cameras().

    Nothing is changed in the System until apply() is called.

    Args:
        system (openpogs.System): The System. It must have a mount that is aligned, a star as its target, and the
            brightest star in the images must be this star.

    Attributes:
        cameras (dict): The CameraCalibration of each camera that was calibrated, by its attribute of System, e.g.
            'coarse_camera'.
        problems (dict): Why the other cameras were not calibrated, as text.
        coarse_goal (tuple of float or None): For System.coarse_track_thread.goal_x_y, in arcseconds: where the target
            has to be in the coarse camera to be at the goal of the fine camera. None unless both were calibrated.
        progress (str): What is being done now.
        error (Exception or None): Why it failed, if it did.
        settle_time (float): Seconds to wait after each move.
        images_per_place (int): How many images of each camera to use at each place.
        speed (float): How fast to move, in arcseconds per second. Large moves are faster.
    """
    settle_time = 1.0
    images_per_place = 4
    speed = 180.0

    def __init__(self, system):
        self._system = system
        self.cameras = {}
        self.problems = {}
        self.coarse_goal = None
        self.progress = 'Starting'
        self.error = None
        self._stop = Event()
        self._latest = {}  # role: (image, posix time)
        self._goals = {}  # role: goal in pixels, before the calibration
        self._check()
        self._star = system.target.target_object
        self._devices = {role: camera for role, camera in ((role, getattr(system, role)) for role in CAMERAS)
                         if camera is not None and not (role == 'star_camera' and camera is system.coarse_camera)}
        self._settings = {role: self._get_settings(camera) for role, camera in self._devices.items()}
        self.thread = Thread(target=self._run, name='Calibration', daemon=True)

    def _check(self):
        """PRIVATE: Raises AssertionError if it can't start."""
        system = self._system
        assert system.mount is not None, 'Connect the mount first'
        assert any(getattr(system, role) is not None for role in CAMERAS), 'Connect a camera first'
        assert system.is_init, 'A device is not connected'
        assert system.alignment.is_located, 'Set the location first'
        assert system.alignment.is_aligned, 'Align the mount first'
        assert system.target.has_target and isinstance(system.target.target_object, SkyCoord), \
            'Set the star that is in view as the target first. It can not be a satellite'
        assert not system.is_busy, 'Stop the telescope first'
        mount, star = np.array(system.mount.get_alt_az()), self._get_star([apy_time.now().unix])[:, 0]
        away = (star - mount + 180) % 360 - 180
        assert abs(star[0]) < 80, 'The star is too near the {}. Choose one that is lower'.format(
            'pole' if getattr(system.mount, 'equatorial', False) else 'zenith')
        assert np.hypot(away[0], away[1] * np.cos(np.radians(star[0]))) < 5, \
            'The telescope does not point at the target. Point it at the star first'

    @staticmethod
    def _get_settings(camera):
        """PRIVATE: What the result depends on."""
        return camera.binning, camera.flip_x, camera.flip_y, camera.rotate_90

    @property
    def is_running(self):
        """bool: If it is measuring."""
        return self.thread.is_alive()

    def stop(self):
        """Stop measuring, and the telescope. Doesn't wait for it."""
        self._stop.set()

    def wait(self):
        """Wait until it is finished. Raises the error if it failed."""
        self.thread.join()
        if self.error is not None:
            raise self.error

    def apply(self):
        """Use what was measured: sets the rotation, plate scale and flip of the cameras, and the goal of the coarse
        camera. Goals that were not measured stay at the same place in the image."""
        system = self._system
        assert not self.is_running and self.error is None and self.cameras, 'There is no result'
        assert not system.is_busy, 'Stop the telescope first'
        for role in self.cameras:
            camera = getattr(system, role)
            assert camera is self._devices[role] and self._get_settings(camera) == self._settings[role], \
                '{}: the settings have changed since it was calibrated. Calibrate again'.format(CAMERAS[role])
        for role, result in self.cameras.items():
            camera = getattr(system, role)
            if result.is_mirrored:  # Is flipped before it is rotated
                if camera.rotate_90 % 2:
                    camera.flip_y = not camera.flip_y
                else:
                    camera.flip_x = not camera.flip_x
            camera.rotation = round(result.rotation, 2)
            camera.plate_scale = round(result.plate_scale / camera.binning, 4)  # Is set without binning
            if role in self._goals:
                self._get_tracker(role).goal_x_y = tuple(float(x) for x in self._goals[role] * result.plate_scale)
        if self.coarse_goal is not None:
            system.coarse_track_thread.goal_x_y = self.coarse_goal

    def _get_tracker(self, role):
        """PRIVATE: The TrackingThread of a camera, None if it has none."""
        return {'coarse_camera': self._system.coarse_track_thread,
                'fine_camera': self._system.fine_track_thread}.get(role)

    # Measuring, in the thread
    def _run(self):
        system, callbacks, started = self._system, {}, []
        logger = system._logger
        try:
            for role, camera in self._devices.items():
                callbacks[role] = lambda image, timestamp, *args, role=role, **kwargs: self._latest.__setitem__(
                    role, (image, timestamp.replace(tzinfo=timestamp.tzinfo or timezone.utc).timestamp()))
                camera.add_event_callback(callbacks[role])
                if not camera.is_running:
                    camera.start()
                    started.append(camera)
            self._measure()
            self.progress = 'Finished'
        except Exception as err:
            self.error = err
            self.cameras, self.coarse_goal = {}, None
            self.progress = 'Stopped' if isinstance(err, _Stopped) else 'Failed'
            logger.warning('Calibration of the cameras failed: ' + str(err), exc_info=not isinstance(err, AssertionError))
        finally:
            try:
                system.mount.stop()
            except Exception as err:
                logger.error('Could not stop the mount after calibration', exc_info=True)
                if self.error is None or isinstance(self.error, _Stopped):
                    self.error = err
            for role, callback in callbacks.items():
                self._devices[role].remove_event_callback(callback)
            for camera in started:
                try:
                    camera.stop()
                except Exception:
                    logger.warning('Could not stop camera', exc_info=True)

    def _measure(self):
        """PRIVATE: Everything between starting and stopping the devices."""
        self.progress = 'Looking for the star'
        self._follow()
        self._sleep(self.settle_time)
        for role, camera in self._devices.items():
            spots = self._look([role])[1][role]
            if not spots:
                self.problems[role] = 'no star in the image'
        self._origin = self._read_offset()[1]
        span = 130.  # arcseconds
        for attempt in range(1, 4):
            roles = [role for role in self._devices if role not in self.cameras and role not in self.problems]
            if not roles:
                break
            results = self._measure_around(span, roles, attempt)
            factors = []
            for role, result in results.items():
                if isinstance(result, str):
                    self.problems[role] = result
                    continue
                shape = self._latest[role][0].shape
                # Far enough to measure the rotation well, without leaving the image
                goal = min(60, .25 * min(shape))
                factor = min(1.1 * goal / max(result.movement, .1), 20, 3600 / span)
                if result.movement < goal and factor > 1.2 and attempt < 3:
                    factors.append(factor)
                    continue
                try:
                    result.check()
                    self.cameras[role] = result
                except AssertionError as err:
                    self.problems[role] = str(err)
            if factors:
                span *= max(factors)
        self.progress = 'Going back to the star'
        self._move(np.zeros(2), np.cos(np.radians(self._system.get_alt_az_of_target()[0][0])), max(span / 5, self.speed))
        assert self.cameras, '\n'.join('{}: {}'.format(CAMERAS[role], text) for role, text in self.problems.items())
        for role in self.cameras:
            tracker = self._get_tracker(role)
            if tracker is not None:
                goal = np.array(tracker.goal_x_y, dtype=float) / self._devices[role].plate_scale
                self._goals[role] = goal * [-1, 1] if self.cameras[role].is_mirrored else goal
        coarse, fine = self.cameras.get('coarse_camera'), self.cameras.get('fine_camera')
        if coarse is not None and fine is not None:
            spot = coarse.get_spot(fine.get_offset(self._goals['fine_camera']))
            self.coarse_goal = tuple(float(x) for x in spot * coarse.plate_scale)
        for role, result in self.cameras.items():
            self._system._logger.info(
                '{}: rotation {:.2f} degrees, plate scale {:.3f} arcsec/pixel, {}mirrored; the star moved {:.0f} pixels, '
                'residual {:.2f}'.format(CAMERAS[role], result.rotation, result.plate_scale,
                                         '' if result.is_mirrored else 'not ', result.movement, result.residual))
        self._system._logger.info('Coarse goal: ' + str(self.coarse_goal))
        for role, text in self.problems.items():
            self._system._logger.warning('{} not calibrated: {}'.format(CAMERAS[role], text))

    def _measure_around(self, span, roles, attempt):
        """PRIVATE: Stop at places around the star, span arcseconds apart, and measure where it is in the images.

        Returns:
            dict: The CameraCalibration of each role, or as text why there is none."""
        star, rates = self._system.get_alt_az_of_target()
        cos_alt = np.cos(np.radians(star[0]))
        direction = np.where(rates[::-1] < 0, -1, 1)  # As the star moves, so that following it never turns the gears back
        places = _PLACES * direction * span
        self._check_limits(places, cos_alt)
        data = {role: ([], []) for role in roles}  # Offsets and spots
        lost = {}
        for i, place in enumerate(places):
            self.progress = 'Measuring, place {} of {}{}'.format(
                max(i, 1), len(places) - 1, ', with larger moves' if attempt > 1 else '')
            self._move(place, cos_alt, max(span / 5, self.speed))
            if i == 0:
                continue
            self._sleep(self.settle_time)
            readings, spots = self._look([role for role in roles if role not in lost])
            times, offsets = np.array([t for t, _ in readings]), np.array([offset for _, offset in readings])
            for role, found in spots.items():
                if len(found) < 2:
                    lost[role] = 'the star was lost. It must be bright, and not near the edge of the image'
                for t, spot in found:
                    data[role][0].append([np.interp(t, times, offsets[:, k]) for k in range(2)])
                    data[role][1].append(spot)
            if len(lost) == len(roles):
                break
        return {role: lost[role] if role in lost else CameraCalibration(*data[role]) for role in roles}

    def _check_limits(self, places, cos_alt):
        """PRIVATE: Mount.set_rate_alt_az doesn't check the limits."""
        mount = self._system.mount
        alt, azi = mount.get_alt_az()
        moves = places / 3600
        azis = [mount.degrees_to_n180_180(azi + move / cos_alt) for move in moves[:, 0]]
        for name, values, limits in (('altitude', alt + moves[:, 1], mount.alt_limit), ('azimuth', azis, mount.azi_limit)):
            assert (limits[0] is None or min(values) >= limits[0]) and (limits[1] is None or max(values) <= limits[1]), \
                'The star is too near the {} limit of the mount. Choose another one'.format(name)

    def _get_star(self, times):
        """PRIVATE: numpy.ndarray: (2, N) altitude and azimuth of the star in the mount's axes, at these POSIX times."""
        system = self._system
        vectors = system.target.get_target_itrf_xyz(apy_time(np.asarray(times, dtype=float), format='unix'))
        return np.reshape(system.alignment.get_com_altaz_from_itrf_xyz(vectors), (2, -1))

    def _read_offset(self):
        """PRIVATE: Where the star is relative to where the mount points.

        Returns:
            tuple: The POSIX time, and a numpy.ndarray with (azimuth on the sky, altitude) in arcseconds."""
        before = apy_time.now().unix
        mount = self._system.mount.get_alt_az()
        t = (before + apy_time.now().unix) / 2
        star = self._get_star([t])[:, 0]
        alt, azi = (star - mount + 180) % 360 - 180
        return t, np.array([azi * np.cos(np.radians(star[0])), alt]) * 3600

    def _follow(self, extra=(0, 0)):
        """PRIVATE: Move like the star, plus extra (altitude, azimuth) in degrees per second."""
        self._check_stop()
        rates, max_rate = self._system.get_alt_az_of_target()[1] + extra, self._system.mount.max_rate
        assert np.all(np.abs(rates) <= max_rate), _TOO_SLOW
        self._system.mount.set_rate_alt_az(*(float(rate) for rate in rates))

    def _move(self, place, cos_alt, speed):
        """PRIVATE: Point at a place relative to where the telescope was at the start, (azimuth, altitude) in arcseconds
        on the sky. The speed is in arcseconds per second."""
        distance = place - (self._origin - self._read_offset()[1])
        distance = np.array([distance[1], distance[0] / cos_alt]) / 3600  # Altitude, azimuth axis
        rates, max_rates = self._system.get_alt_az_of_target()[1], np.array(self._system.mount.max_rate)
        free = .9 * max_rates - np.abs(rates)
        assert np.all(free > 0), _TOO_SLOW
        duration = max(np.max(np.abs(distance)) / (speed / 3600), np.max(np.abs(distance) / free), .4)
        self._follow(distance / duration)
        self._sleep(duration)
        self._follow()

    def _look(self, roles):
        """PRIVATE: Find the star in the next images of these cameras, while reading the mount.

        Returns:
            tuple: A list of (time, offset) of the mount, and a dict with a list of (time, spot) for each role."""
        start, begin = apy_time.now().unix, monotonic()
        spots, count, used = {role: [] for role in roles}, dict.fromkeys(roles, 0), {}
        limits = {role: 4 + 3 * self.images_per_place * self._devices[role].exposure_time / 1000 for role in roles}
        readings = [self._read_offset()]
        while True:
            waiting = [role for role in roles
                       if count[role] < self.images_per_place and monotonic() - begin < limits[role]]
            if not waiting:
                break
            for role in waiting:
                image, t = self._latest.get(role, (None, None))
                # The time is the middle of the exposure
                if image is None or t == used.get(role) or t - self._devices[role].exposure_time / 2000 < start:
                    continue
                used[role] = t
                count[role] += 1
                spot = find_spot(image)
                if spot is not None and not _is_near_edge(spot, image.shape):
                    spots[role].append((t, spot))
            self._sleep(.03)
            readings.append(self._read_offset())
        return readings, spots

    def _check_stop(self):
        if self._stop.is_set():
            raise _Stopped('Stopped')
        assert self._system.target.target_object is self._star, 'The target was changed'  # Would be far away

    def _sleep(self, seconds):
        """PRIVATE: Wait, unless stop() is called."""
        end = monotonic() + seconds
        while monotonic() < end:
            self._check_stop()
            sleep(min(.05, max(0, end - monotonic())))
        self._check_stop()
