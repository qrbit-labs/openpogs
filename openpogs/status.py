"""What OpenPOGS is doing, in plain words
======================================

:func:`get_status` says what a System is doing and what the operator can do next. The GUI shows it at the top of its
window. It only reads the System: nothing here changes tracking or talks to the hardware.
"""

from collections import namedtuple

import numpy as np
from astropy import units as apy_unit
from astropy.time import Time as apy_time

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
        return 'No mount. Click Mount to add one'
    for device, name in ((system.mount, 'mount'), (system.star_camera, 'star camera'),
                         (system.coarse_camera, 'coarse camera'), (system.fine_camera, 'fine camera'),
                         (system.receiver, 'receiver')):
        if device is not None and not device.is_init:
            return 'The {} is not ready. Check it, then click Initialize All'.format(name)
    if not system.alignment.is_located:
        return 'No location. Click Set Location'
    if not system.alignment.is_aligned:
        return 'The telescope is not aligned. Click Set Alignment'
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


def get_status(system, kstars=None):
    """What a System is doing and what the operator can do next.

    Args:
        system (openpogs.System): The System.
        kstars (openpogs.kstars.KStarsServer, optional): The server for KStars, if there is one.

    Returns:
        Status
    """
    target, loop = system.target, system.control_loop_thread
    if loop.is_running:
        return _tracking_status(system, target_name(target))
    problem = _problem(system)
    if loop.error is not None:
        return Status('Tracking stopped: {}'.format(str(loop.error) or type(loop.error).__name__), 'error',
                      problem is None and target.has_target)
    if problem is not None:
        return Status(problem, 'todo', False)
    if not target.has_target:
        text = 'Ready. Choose a target: click Set Manual'
        if kstars is not None:
            text += ', or right-click a satellite in KStars and pick Track satellite'
        return Status(text, 'todo', False)
    name = target_name(target)
    start, end = seconds_until(target.start_time), seconds_until(target.end_time)
    if end is not None and end <= 0:
        return Status('The pass of {} is over. Choose another target'.format(name), 'todo', False)
    if start is not None and start > 0:
        return Status('{} arrives in {}. Click Start Tracking'.format(name, format_duration(start)), 'ready', True)
    if end is None and _altitude_now(system) < 0:
        return Status('{} is below the horizon'.format(name), 'ready', True)
    text = '{} is up'.format(name)
    if end is not None:
        text += ' for another {}'.format(format_duration(end))
    return Status(text + '. Click Start Tracking', 'ready', True)
