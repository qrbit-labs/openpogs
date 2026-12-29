"""What OpenPOGS is doing, in plain words
======================================

:func:`get_status` says what a System is doing and what the operator can do next. The GUI shows it at the top of its
window. It only reads the System: it doesn't change tracking or talk to the hardware. :class:`StatusWatcher` adds what only
the mount knows: if it answers, and if it is moving.
"""

from collections import namedtuple
from threading import Event, Thread

import numpy as np
from astropy import units as apy_unit
from astropy.time import Time as apy_time

from .pointing import get_view_radius

DEG = chr(176)  # Degree (unicode) character

MODE_NAMES = {
    'OL': 'Predicted orbit (OL)',
    'CCL': 'Coarse camera (CCL)',
    'CTFSP': 'Spiral search (CTFSP)',
    'FCL': 'Fine camera (FCL)',
}

Status = namedtuple('Status', 'text level can_start')
Status.__doc__ = """What a System is doing.

- text (str): One sentence, and what to do next if something is needed.
- level (str): 'todo' (the operator has to do something), 'ready', 'busy', 'locked' (tracking on a camera) or 'error'.
- can_start (bool): True if Start Tracking makes sense now.
"""


def format_duration(seconds):
    """str: Minutes and seconds, with hours if there are any, e.g. '4:10' or '1:04:10'."""
    minutes, seconds = divmod(max(0, int(round(seconds))), 60)
    hours, minutes = divmod(minutes, 60)
    return '{}:{:02d}:{:02d}'.format(hours, minutes, seconds) if hours else '{}:{:02d}'.format(minutes, seconds)


def format_angle(degrees):
    """str: Degrees, or arcminutes if it is less than one, e.g. '1.7°' or '3′'."""
    return '{:.1f}{}'.format(degrees, DEG) if degrees >= .995 else '{:.0f}\u2032'.format(degrees * 60)


AlignmentState = namedtuple('AlignmentState', 'text level')
AlignmentState.__doc__ = """How well the telescope is aligned.

- text (str): In a few words, e.g. 'Checked: 3′ off at Vega'.
- level (str): 'none' (not aligned), 'unsure' (not checked, or just good enough), 'good' or 'bad' (targets may be outside
  the coarse camera's view).
"""


def get_alignment_state(system):
    """AlignmentState: How well the telescope is aligned, as far as is known. Only a star that wasn't used to align it can
    make it 'good'."""
    alignment = system.alignment
    if not alignment.is_aligned:
        return AlignmentState('Not aligned', 'none')
    if alignment.check is None:
        return AlignmentState({'objects': 'Corrected. Check one more star',
                               'observations': 'Aligned on the stars. Check one'}.get(alignment.method, 'Not checked'),
                              'unsure')
    name, error = alignment.check
    text, radius = '{} off at {}'.format(format_angle(error.total), name), get_view_radius(system) or .5
    if error.total > radius:
        return AlignmentState(text, 'bad')
    if name in alignment.fitted_objects:
        return AlignmentState('Corrected. Check another star than ' + ' or '.join(alignment.fitted_objects), 'unsure')
    return AlignmentState('Checked: ' + text, 'good' if error.total < radius / 2 else 'unsure')


def alignment_warning(system):
    """str or None: What to know about the alignment before tracking."""
    alignment = system.alignment
    if get_alignment_state(system).level == 'bad':
        return 'The alignment is {} off: correct it in Setup'.format(format_angle(alignment.check[1].total))
    if alignment.check is None and alignment.method in ('enu', 'equatorial'):
        return 'Alignment not checked'
    return None


def target_name(target):
    """str: Name of the target, or its catalogue number or coordinates if it has no name."""
    return target.name or target.get_short_string()


def tracking_error(state):
    """float or None: RMS error (arcseconds) in the camera used for tracking, from ControlLoopThread.state_cache."""
    return state[{'CCL': 'ct_rmse', 'CTFSP': 'ct_rmse', 'FCL': 'ft_rmse'}[state['mode']]] \
        if state['mode'] in ('CCL', 'CTFSP', 'FCL') else None


def seconds_until(time):
    """float or None: Seconds from now to an astropy Time, negative if it has passed. None if time is None."""
    return None if time is None else (time - apy_time.now()).sec


def highest_altitude(system):
    """float or None: Highest altitude (degrees) of the target from its start time, or now, to its end time. None if it
    has no end time or the location isn't set."""
    target = system.target
    end = target.end_time
    if not target.has_target or end is None or not system.alignment.is_located:
        return None
    start = target.start_time or apy_time.now()
    duration = (end - start).sec
    if not 0 < duration < 86400:
        return None
    times = start + np.linspace(0, duration, 181) * apy_unit.s
    altaz = system.alignment.get_enu_altaz_from_itrf_xyz(system.get_itrf_direction_of_target(times))
    return float(np.max(altaz[0]))


def _altitude_now(system):
    altaz = system.alignment.get_enu_altaz_from_itrf_xyz(system.get_itrf_direction_of_target())
    return float(altaz[0])


def _problem(system):
    """str or None: What has to be set up before a target can be tracked."""
    if system.mount is None:
        return 'No mount. Click Setup and profiles to load a profile or connect one'
    for device, name in ((system.mount, 'mount'), (system.coarse_camera, 'coarse camera'),
                         (system.star_camera, 'star camera'), (system.fine_camera, 'fine camera'),
                         (system.receiver, 'receiver')):
        if device is not None and not device.is_init:
            return 'The {} is not ready. Check it, then connect it in Setup'.format(name)
    if not system.alignment.is_located:
        return 'No location. Click Setup and profiles to set it'
    if not system.alignment.is_aligned:
        return 'The telescope is not aligned. Click Setup and profiles to align it'
    return None


def _tracking_status(system, name):
    """Status: While the control loop runs."""
    loop = system.control_loop_thread
    state = loop.state_cache
    mode = state['mode']
    if mode is None:
        wait = seconds_until(system.target.start_time)
        if loop.is_slewing_to_start:
            text = 'Moving the telescope to where {} will be'.format(name)
        elif wait is not None and wait > 0:
            text = 'In position. {} arrives in {}'.format(name, format_duration(wait))
        else:
            text = 'Starting to track {}'.format(name)
        return Status(text, 'busy', False)
    error = tracking_error(state)
    error = '' if error is None else ', {:.1f}″ off'.format(error)
    if mode == 'CCL':
        return Status('Tracking {} with the coarse camera{}'.format(name, error), 'locked', False)
    if mode == 'FCL':
        return Status('Tracking {} with the fine camera{}'.format(name, error), 'locked', False)
    if mode == 'CTFSP':
        return Status('Searching for {} with the fine camera, in a spiral'.format(name), 'busy', False)
    text = 'Following the predicted path of {}'.format(name)
    if system.coarse_track_thread is not None and loop.CCL_enable:
        text += ', looking for it in the coarse camera'
    return Status(text, 'busy', False)


def get_status(system, kstars=None, is_moving=False, mount_error=None):
    """What a System is doing and what the operator can do next.

    Args:
        system (openpogs.System): The System.
        kstars (openpogs.kstars.KStarsServer, optional): The server for KStars, if there is one.
        is_moving (bool, optional): If the mount is moving to a position. Tracking can't start then.
        mount_error (str, optional): Why the position of the mount can't be read, if it can't.

    Returns:
        Status
    """
    target, loop = system.target, system.control_loop_thread
    if loop.is_running:
        return _tracking_status(system, target_name(target))
    if system.is_calibrating:
        return Status('Calibrating the cameras. The telescope makes small moves', 'busy', False)
    if system.is_aligning:
        return Status('Aligning on the stars. The telescope moves across the sky', 'busy', False)
    if mount_error is not None:
        return Status('The mount does not answer: {}'.format(mount_error), 'error', False)
    if is_moving:
        return Status('The telescope is moving', 'busy', False)
    problem = _problem(system)
    if loop.error is not None:
        return Status('Tracking stopped: {}'.format(str(loop.error) or type(loop.error).__name__), 'error',
                      problem is None and target.has_target)
    if problem is not None:
        return Status(problem, 'todo', False)
    warning = alignment_warning(system)
    warning = '' if warning is None else '. ' + warning
    if not target.has_target:
        text = 'Ready. Choose a target: click Set Target'
        if kstars is not None:
            text += ', or right-click a satellite (Track satellite) or star (Goto) in KStars'
        return Status(text + warning, 'todo', False)
    name = target_name(target)
    start, end = seconds_until(target.start_time), seconds_until(target.end_time)
    if end is not None and end <= 0:
        return Status('The pass of {} is over. Choose another target'.format(name), 'todo', False)
    if start is not None and start > 0:
        return Status('{} arrives in {}. Click Start Tracking'.format(name, format_duration(start)) + warning,
                      'ready', True)
    if end is None and _altitude_now(system) < 0:
        return Status('{} is below the horizon'.format(name), 'ready', True)
    text = '{} is up'.format(name)
    if end is not None:
        text += ' for another {}'.format(format_duration(end))
    return Status(text + '. Click Start Tracking' + warning, 'ready', True)


class StatusWatcher:
    """Follows a System for a display: reads the mount while nothing else does, in a thread, as a mount that doesn't
    answer can take seconds.

    While tracking or aligning it leaves the mount alone: those read the position themselves, and Mount.state_cache
    has it.

    Args:
        system (openpogs.System): The System.
        kstars (openpogs.kstars.KStarsServer, optional): The server for KStars, if there is one.
        period (float, optional): Seconds between reading the mount. Default 1.
    """
    def __init__(self, system, kstars=None, period=1):
        self.system, self.kstars, self.period = system, kstars, period
        self._read = (None, False, None)  # Mount that was read, if it is moving, why it can't be read
        self._stop_event = Event()
        self._thread = None

    def start(self):
        """Start reading the mount."""
        assert self._thread is None, 'Already running'
        self._stop_event.clear()
        self._thread = Thread(target=self._run, name='StatusWatcher', daemon=True)
        self._thread.start()

    def stop(self):
        """Stop reading the mount. Doesn't wait for a mount that is being read."""
        self._stop_event.set()
        self._thread = None

    def _run(self):
        """PRIVATE: Read the mount until stopped (runs in its own thread)."""
        failures = 0
        while not self._stop_event.is_set():
            failures = self.read_mount(failures)
            self._stop_event.wait(self.period)

    def read_mount(self, failures=0):
        """Read the position of the mount, into Mount.state_cache, and if it is moving.

        Args:
            failures (int, optional): How many times in a row it failed before. One failure alone is not an error.

        Returns:
            int: How many times in a row it failed.
        """
        mount = self.system.mount
        if mount is None or not mount.is_init or self.system.control_loop_thread.is_running or self.system.is_aligning:
            self._read = (None, False, None)
            return 0
        try:
            is_moving = mount.is_moving
            mount.get_alt_az()
        except Exception as err:
            if mount is not self.system.mount or not mount.is_init:  # It was removed meanwhile
                return 0
            if failures > 0:
                self._read = (mount, False, str(err) or type(err).__name__)
            return failures + 1
        self._read = (mount, is_moving, None)
        return 0

    def get_status(self):
        """Status: What the System is doing, see get_status()."""
        mount, is_moving, error = self._read
        if mount is None or mount is not self.system.mount or not mount.is_init:
            is_moving, error = False, None
        return get_status(self.system, self.kstars, is_moving, error)
