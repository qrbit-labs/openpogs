"""Profiles
===========

A profile keeps a setup under a name, e.g. "Roof, 8 inch", so that it can be loaded at once: the location, the
alignment, the devices with their settings, and the tracking settings. The GUI saves and loads them in its Setup window.
In a script::

    profiles = openpogs.profiles.Profiles()
    profiles.save('My telescope', openpogs.profiles.get_profile(system))
    problems = openpogs.profiles.apply_profile(system, profiles.load('My telescope'))

A profile is a dict, stored as one JSON file in the folder *.openpogs/profiles* in the home folder.

An alignment made with stars is not saved: it is lost when the mount is moved or switched off, and an old one would point
the telescope the wrong way. Neither are the goal positions and offsets in the camera images.
"""

import json
import logging
import os
from pathlib import Path

import numpy as np

VERSION = 1
DEVICES = {'mount': 'Mount', 'coarse_camera': 'Coarse camera', 'star_camera': 'Star camera',
           'fine_camera': 'Fine camera', 'receiver': 'Receiver'}
"""dict: Attributes of System with the devices, and what to call them."""

_logger = logging.getLogger('openpogs.profiles')


class Profiles:
    """The saved profiles.

    Args:
        folder (pathlib.Path, optional): Where they are. Default *.openpogs/profiles* in the home folder.
    """
    def __init__(self, folder=None):
        self.folder = Path.home() / '.openpogs' / 'profiles' if folder is None else Path(folder)

    def _path(self, name):
        """PRIVATE: The file of a profile."""
        if not name or name != name.strip() or name.startswith('.') or any(c in '<>:"/\\|?*' or ord(c) < 32 for c in name):
            raise ValueError('{!r} can\'t be the name of a profile. Don\'t use < > : " / \\ | ? * or start with a dot'
                             .format(name))
        return self.folder / (name + '.json')

    def names(self):
        """list of str: The names of the saved profiles."""
        return sorted((path.stem for path in self.folder.glob('*.json')), key=str.lower)

    def load(self, name):
        """dict: Read a profile. Raises ValueError if the file can't be used."""
        try:
            profile = json.loads(self._path(name).read_text(encoding='utf-8'))
        except json.JSONDecodeError as err:
            raise ValueError('The profile {!r} is damaged: {}'.format(name, err)) from None
        if not isinstance(profile, dict) or profile.get('version') != VERSION:
            raise ValueError('The profile {!r} is from another version of OpenPOGS'.format(name))
        return profile

    def save(self, name, profile):
        """Write a profile. Replaces the one with the same name."""
        path = self._path(name)
        text = json.dumps(profile, indent=2, ensure_ascii=False)
        self.folder.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix('.tmp')  # So that the old one stays if writing fails
        temporary.write_text(text, encoding='utf-8')
        os.replace(temporary, path)

    def delete(self, name):
        """Delete a profile."""
        self._path(name).unlink()


def _to_plain(value):
    """PRIVATE: The value of a setting as JSON has it. Raises TypeError if it can't be saved."""
    if isinstance(value, (np.generic, np.ndarray)):
        value = value.tolist()
    if isinstance(value, (tuple, list)):
        return [_to_plain(item) for item in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    raise TypeError('Can not save a {}'.format(type(value).__name__))


def _read(item, name):
    """PRIVATE: The value of a setting, as it has to be set and as JSON has it."""
    value = getattr(item, name)
    if name == 'plate_scale':  # Is set without binning but read with it
        value /= item.binning
    return _to_plain(value)


def _get_settings(item):
    """PRIVATE: dict: The settings that the GUI shows for a device, tracker or control loop."""
    settings = {}
    for name in item.available_properties:
        try:
            settings[name] = _read(item, name)
        except Exception:
            _logger.debug('Setting not saved: ' + name, exc_info=True)
    return settings


def apply_settings(item, settings):
    """list of str: Set those that differ, and return what went wrong."""
    for _ in range(2):  # Setting one can change another, e.g. binning and size_readout
        problems = []
        for name, value in sorted(settings.items(), key=lambda setting: setting[0] != 'equatorial'):  # Changes alt_limit
            if name not in item.available_properties:
                problems.append('there is no setting ' + name)
                continue
            try:
                if _read(item, name) != value:
                    setattr(item, name, tuple(value) if isinstance(value, list) else value)
            except Exception as err:
                _logger.debug('Could not set ' + name, exc_info=True)
                problems.append('{}: {}'.format(name, err or type(err).__name__))
    return problems


def _tracking_items(system):
    """PRIVATE: dict: What has tracking settings."""
    items = {'control_loop': system.control_loop_thread}
    for name, thread in (('coarse_tracker', system.coarse_track_thread), ('fine_tracker', system.fine_track_thread)):
        if thread is not None:
            items[name] = thread.spot_tracker
    return items


def get_profile(system):
    """dict: The setup of a System. Devices that are not connected are left out.

    Args:
        system (openpogs.System): The System.
    """
    alignment = system.alignment
    profile = {'version': VERSION,
               'location': _to_plain(alignment.get_location_lat_lon_height()) if alignment.is_located else None,
               'alignment': alignment.method if alignment.method in ('enu', 'equatorial') else None,
               'devices': {},
               'tracking': {name: _get_settings(item) for name, item in _tracking_items(system).items()}}
    for role in DEVICES:
        device = getattr(system, role)
        if device is None or not device.is_init:
            continue
        if role == 'star_camera' and device is system.coarse_camera:
            profile['devices'][role] = 'coarse_camera'
        else:
            profile['devices'][role] = {'model': device.model, 'identity': _to_plain(device.identity),
                                        'name': device.name, 'settings': _get_settings(device)}
    return profile


def _is_same(device, wanted):
    """PRIVATE: bool: If a device is the one in the profile, and ready."""
    return device is not None and isinstance(wanted, dict) and device.is_init \
        and (device.model, device.identity) == (wanted['model'], wanted['identity'])


def _is_same_location(alignment, location):
    """PRIVATE: bool: If the telescope is at the location (latitude, longitude, height), except for rounding."""
    return alignment.is_located and location is not None \
        and np.allclose(alignment.get_location_lat_lon_height(), location, rtol=0, atol=1e-6)


def apply_profile(system, profile):
    """Set up a System from a profile. Devices that are not in the profile are removed; those that are connected already
    stay connected. Doesn't move the telescope.

    One device that can't be connected doesn't stop the others. The mount's angles are taken as they are, but an
    alignment on the stars stays if the mount and the location are still the same.

    Args:
        system (openpogs.System): The System. Must not be tracking or moving.
        profile (dict): From get_profile() or Profiles.load().

    Returns:
        list of str: What went wrong, empty if nothing did.
    """
    assert not system.control_loop_thread.is_running and not system.is_aligning, \
        'Stop tracking before loading a profile'
    devices, alignment, problems = profile['devices'], system.alignment, []
    is_linked = devices.get('star_camera') == 'coarse_camera'
    is_same_place = _is_same_location(alignment, profile['location'])
    keep_alignment = is_same_place and alignment.method in ('observations', 'objects') \
        and _is_same(system.mount, devices.get('mount'))

    # First disconnect, as a device may be needed again in another place
    if system.star_camera is not None and (system.star_camera is system.coarse_camera) != is_linked:
        system.clear_star_camera()  # If they were the same this disconnects the coarse camera too
    for role in DEVICES:
        if getattr(system, role) is not None and not _is_same(getattr(system, role), devices.get(role)) \
                and not (role == 'star_camera' and is_linked):
            getattr(system, 'clear_' + role)()
    for role, title in DEVICES.items():
        if role not in devices:
            continue
        if role == 'star_camera' and is_linked:
            if system.star_camera is not system.coarse_camera:
                system.add_star_camera_from_coarse()
            continue
        wanted, device = devices[role], getattr(system, role)
        try:
            if device is None:
                device = getattr(system, 'add_' + role)(model=wanted['model'], identity=wanted['identity'],
                                                        name=wanted['name'])
            device.name = wanted['name']
        except Exception as err:
            _logger.debug('Could not connect ' + role, exc_info=True)
            problems.append('{}: {}'.format(title, err or type(err).__name__))
            continue
        problems += ['{}: {}'.format(title, problem) for problem in apply_settings(device, wanted['settings'])]

    if not keep_alignment:
        alignment.clear_alignment()
    if profile['location'] is not None:
        if not is_same_place:
            alignment.set_location_lat_lon(*profile['location'])
        if not keep_alignment and system.mount is not None:
            system.use_mount_angles()
        elif not keep_alignment and profile['alignment'] is not None:
            alignment.set_alignment(profile['alignment'])
    items = _tracking_items(system)
    for name, settings in profile['tracking'].items():
        if name in items:  # Not if its camera could not be connected
            problems += ['Tracking: ' + problem for problem in apply_settings(items[name], settings)]
    return problems
