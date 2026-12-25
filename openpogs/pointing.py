"""Check and correct where the telescope points, with known stars and planets
==========================================================================

A mount's angles are seldom exactly those of the sky: a Celestron hand controller, for example, reports the angles of the
axes without its own corrections. :func:`observe` compares the mount with a star or planet that is centred in the
camera, and Alignment.set_alignment_from_objects() corrects the difference::

    system.use_mount_angles()  # Alt-az or equatorial
    vega = openpogs.pointing.observe(system, 'Vega')  # With Vega in the centre of the fine camera
    print(openpogs.pointing.get_error(system.alignment, vega).total)  # Degrees
    saturn = openpogs.pointing.observe(system, 'Saturn')
    system.alignment.set_alignment_from_objects([vega, saturn])

Nothing here moves the telescope. Directions are without atmospheric refraction, like those of OpenPOGS' targets.
"""

from collections import namedtuple

import numpy as np
from astropy import coordinates as apy_coord
from astropy.time import Time as apy_time

# Right ascension and declination (ICRS, degrees) in 2000: since then they moved 1 arcminute at most. Bright, and without an equally bright star nearby
STARS = {
    'Achernar': (24.4285, -57.2368), 'Aldebaran': (68.9802, 16.5093), 'Alphard': (141.8968, -8.6586),
    'Alphecca': (233.6720, 26.7147), 'Alpheratz': (2.0969, 29.0904), 'Altair': (297.6958, 8.8683),
    'Antares': (247.3519, -26.4320), 'Arcturus': (213.9153, 19.1824), 'Betelgeuse': (88.7929, 7.4071),
    'Canopus': (95.9880, -52.6957), 'Capella': (79.1723, 45.9980), 'Deneb': (310.3580, 45.2803),
    'Denebola': (177.2649, 14.5721), 'Diphda': (10.8974, -17.9866), 'Dubhe': (165.9320, 61.7510),
    'Enif': (326.0465, 9.8750), 'Fomalhaut': (344.4127, -29.6222), 'Hamal': (31.7934, 23.4624),
    'Markab': (346.1902, 15.2053), 'Mirach': (17.4330, 35.6206), 'Mirfak': (51.0807, 49.8612),
    'Polaris': (37.9546, 89.2641), 'Pollux': (116.3290, 28.0262), 'Procyon': (114.8255, 5.2250),
    'Rasalhague': (263.7336, 12.5600), 'Regulus': (152.0930, 11.9672), 'Rigel': (78.6345, -8.2016),
    'Sirius': (101.2872, -16.7161), 'Spica': (201.2983, -11.1613), 'Vega': (279.2347, 38.7837)}
PLANETS = ('Venus', 'Mars', 'Jupiter', 'Saturn')

_MAX_RATE = .05  # deg/s: faster than any star, so the telescope isn't following it

Observation = namedtuple('Observation', 'name direction com_altaz')
Observation.__doc__ = """An object that was centred in the camera.

- name (str): Its name.
- direction (numpy.ndarray): Where it was, ITRF unit vector, shape (3,).
- com_altaz (numpy.ndarray): The mount's (altitude, azimuth) at that time, degrees.
"""

Error = namedtuple('Error', 'altitude azimuth total')
Error.__doc__ = """How far the telescope points from an object, in degrees on the sky: mount minus object for the mount's altitude and
azimuth (times the cosine of the altitude), and the angle between them."""


def get_enu_altaz(names, alignment, time=None):
    """Where stars and planets are, without refraction.

    Args:
        names (list of str): From STARS and PLANETS.
        alignment (openpogs.Alignment): For the location.
        time (astropy.time.Time, optional): Default now.

    Returns:
        numpy.ndarray: Altitude and azimuth (degrees, 0 to 360) of each, shape (2, N).
    """
    time = apy_time.now() if time is None else time
    lat, lon, height = alignment.get_location_lat_lon_height()
    location = apy_coord.EarthLocation.from_geodetic(lat=lat, lon=lon, height=height)
    frame = apy_coord.AltAz(obstime=time, location=location)
    altaz = np.zeros((2, len(names)))
    stars = [i for i, name in enumerate(names) if name in STARS]
    if stars:
        ra, dec = np.transpose([STARS[names[i]] for i in stars])
        position = apy_coord.SkyCoord(ra, dec, unit='deg').transform_to(frame)
        altaz[:, stars] = position.alt.deg, position.az.deg
    for i, name in enumerate(names):
        if name not in STARS:
            assert name in PLANETS, 'Unknown star or planet: {!r}'.format(name)
            position = apy_coord.get_body(name.lower(), time, location, ephemeris='builtin').transform_to(frame)
            altaz[:, i] = position.alt.deg, position.az.deg
    return altaz


def get_visible_objects(alignment, lowest=20, time=None):
    """list of tuple: (name, altitude, azimuth) of the stars and planets above `lowest` degrees, the highest first."""
    names = list(PLANETS) + list(STARS)
    objects = [(name, float(alt), float(az)) for name, alt, az in zip(names, *get_enu_altaz(names, alignment, time))]
    return sorted((item for item in objects if item[1] >= lowest), key=lambda item: -item[1])


def observe(system, name):
    """Read the mount while a star or planet is in the centre of the camera. Doesn't move the telescope.

    Args:
        system (openpogs.System): The System, with a mount and a location. May be tracking the object.
        name (str): From STARS or PLANETS.

    Returns:
        Observation
    """
    mount, loop = system.mount, system.control_loop_thread
    assert mount is not None and mount.is_init, 'Connect the mount first'
    assert system.alignment.is_located, 'Set the location first'
    assert not system.is_aligning, 'Wait until the telescope is aligned'
    if loop.is_running:  # The control loop reads the mount; another command would delay it
        state = dict(mount.state_cache)
        assert max(abs(state.get('alt_rate') or 0), abs(state.get('azi_rate') or 0)) < _MAX_RATE, \
            'The telescope is moving. Wait until it follows the star'
        com, time = (state['alt'], state['azi']), apy_time.now()
    else:
        assert not mount.is_moving, 'The telescope is moving. Wait until it stops'
        before = apy_time.now()
        com = mount.get_alt_az()
        time = before + (apy_time.now() - before) / 2
    altaz = get_enu_altaz([name], system.alignment, time)[:, 0]
    assert altaz[0] > 0, '{} is below the horizon'.format(name)
    return Observation(name, system.alignment.get_itrf_xyz_from_enu_altaz(altaz), np.array(com, dtype=float))


def get_error(alignment, observation):
    """Error: How far the telescope is from an observed object, with the present alignment."""
    return _compare(observation.com_altaz, alignment.get_com_altaz_from_itrf_xyz(observation.direction.copy()))


def _compare(com, expected):
    """PRIVATE: Error: From where the mount is and where it should be, both (altitude, azimuth) in degrees."""
    alt, azi = com[0] - expected[0], (com[1] - expected[1] + 180) % 360 - 180
    a, b = (to_xyz(*angles) for angles in (com, expected))
    total = np.rad2deg(np.arctan2(np.linalg.norm(np.cross(a, b)), a @ b))  # Exact for small angles too
    return Error(float(alt), float(azi * np.cos(np.deg2rad(expected[0]))), float(total))


def to_xyz(alt, azi):
    """numpy.ndarray: Unit vector (east, north, up) of an altitude and azimuth in degrees."""
    alt, azi = np.deg2rad(alt), np.deg2rad(azi)
    return np.array([np.cos(alt) * np.sin(azi), np.cos(alt) * np.cos(azi), np.sin(alt)])


def fit_rotation(observations, reference):
    """Find how the mount stands.

    With one object, the mount's main axis is taken to point nearly where it should (up, or at the pole). So one object
    corrects mostly the azimuth. Two or more also give the tilt.

    Args:
        observations (list of Observation): One or more.
        reference (numpy.ndarray): Matrix from ITRF to the axes of a perfectly aligned mount, shape (3, 3).

    Returns:
        tuple: The matrix from ITRF to the mount's axes, shape (3, 3), and the Error that is left for each observation.
    """
    assert observations, 'Check at least one star or planet first'
    axis = np.array([0., 0., 1.])
    pairs = [(reference @ item.direction, to_xyz(*item.com_altaz), 1) for item in observations]
    # With two objects the axis only has to matter if they are so close together that they don't give the tilt. A weight of
    # 0.1 left 2 arcminutes on a mount with a tilt of 0.5 degrees, both in the field and in the tests
    pairs.append((axis, axis, 1 if len(observations) == 1 else .01))
    # Kabsch's algorithm: the rotation that brings the two sets of directions closest together
    u, _, vt = np.linalg.svd(sum(weight * np.outer(true, mount) for true, mount, weight in pairs))
    rotation = vt.T @ np.diag([1, 1, np.sign(np.linalg.det(vt.T @ u.T))]) @ u.T
    matrix, errors = rotation @ reference, []
    for item in observations:
        x, y, z = matrix @ item.direction
        errors.append(_compare(item.com_altaz, np.rad2deg((np.arcsin(np.clip(z, -1, 1)), np.arctan2(x, y)))))
    return matrix, errors


def get_separation(observations):
    """float: Largest angle between two of the objects, degrees. 0 if there is only one."""
    directions = [item.direction / np.linalg.norm(item.direction) for item in observations]
    return float(np.rad2deg(max(np.arccos(np.clip(a @ b, -1, 1)) for a in directions for b in directions)))


def can_recognise_stars(camera):
    """bool: If System.do_auto_star_alignment() can work with this star camera. The star database needs a wide view: in
    simulated images 13 of 16 were solved with 8 x 6 degrees, 5 with 6 x 4.5, and none with 1.8 x 1.4."""
    width, height = get_view_size(camera)
    return width * height > 45


def get_view_size(camera):
    """tuple of float: Width and height of a camera's view, degrees."""
    scale = camera.plate_scale / 3600 / (2 if getattr(camera, 'bayer_bin', False) else 1)
    return tuple(size * scale for size in camera.size_readout)


def get_view_radius(system):
    """float or None: How far from its centre the coarse camera surely sees a target, degrees: half of its shorter side.
    None if there is no coarse camera or its plate scale isn't known."""
    camera = system.coarse_camera
    try:
        return min(get_view_size(camera)) / 2 or None
    except Exception:  # Not connected
        return None
