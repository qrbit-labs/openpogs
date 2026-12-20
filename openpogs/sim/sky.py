"""Simulated sky
===============

Where the satellite and the stars are, as seen by an observer, and how bright they are. Uses Skyfield; knows nothing
about pypogs, so it can be reused on its own.

Times are given as POSIX seconds (float or numpy array). Directions are (altitude, azimuth) in degrees, azimuth from
north towards east, without atmospheric refraction (like pypogs).
"""

from pathlib import Path

import numpy as np
from skyfield.api import load, wgs84, EarthSatellite

_ts = load.timescale(builtin=True)


def skyfield_time(posix):
    """Skyfield Time for POSIX seconds (float or array), UTC."""
    posix = np.asarray(posix, dtype=float)
    # POSIX days are all 86400 s, so split into calendar days and seconds of the day (correct over leap seconds)
    days = np.floor(posix / 86400)
    return _ts.utc(1970, 1, 1 + days, 0, 0, posix - days * 86400)


def flux_from_magnitude(magnitude, zero_point):
    """Electrons per second from a magnitude, given the electrons per second of a magnitude 0 source."""
    return zero_point * 10 ** (-0.4 * np.asarray(magnitude, dtype=float))


class Observer:
    """A place on Earth.

    Args:
        lat (float): Latitude in degrees (north positive).
        lon (float): Longitude in degrees (east positive).
        height (float): Height above the WGS84 ellipsoid in metres.
    """
    def __init__(self, lat, lon, height=0.0):
        self.lat, self.lon, self.height = float(lat), float(lon), float(height)
        self.position = wgs84.latlon(self.lat, self.lon, elevation_m=self.height)

    def alt_az_of_icrs(self, unit_vectors, posix):
        """(alt, az) in degrees, shape (M, 2), of ICRS unit vectors (M, 3) at time posix (scalar)."""
        local = np.asarray(unit_vectors) @ self.position.rotation_at(skyfield_time(posix)).T  # x north, y east, z up
        alt = np.rad2deg(np.arcsin(np.clip(local[:, 2], -1, 1)))
        az = np.rad2deg(np.arctan2(local[:, 1], local[:, 0])) % 360
        return np.stack((alt, az), axis=-1)

    def radec_of(self, alt_az, posix):
        """ICRS unit vector of the direction (alt, az) in degrees at time posix (scalar)."""
        t = skyfield_time(posix)
        ra, dec, _ = self.position.at(t).from_altaz(alt_degrees=alt_az[0], az_degrees=alt_az[1]).radec()
        return _unit(ra.radians, dec.radians)


def _unit(ra, dec):
    return np.stack((np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)), axis=-1)


class Satellite:
    """A satellite from a TLE.

    Args:
        tle: Either a skyfield EarthSatellite, or the two TLE lines (tuple, or string with a newline).
        magnitude (float): Apparent magnitude (constant). Typical LEO satellites are 2 to 6; the ISS about -2.
        time_offset (float): Seconds added to the time when computing the position, to simulate an error along the
            orbit (the usual TLE error): a positive value puts the satellite ahead of its predicted position.
    """
    def __init__(self, tle, magnitude=4.0, time_offset=0.0):
        if isinstance(tle, EarthSatellite):
            self.satellite = tle
        else:
            if isinstance(tle, str):
                tle = tle.strip().splitlines()
            self.satellite = EarthSatellite(tle[-2].strip(), tle[-1].strip(), ts=_ts)
        self.magnitude = float(magnitude)
        self.time_offset = float(time_offset)

    def alt_az(self, observer, posix):
        """(alt, az) in degrees at times posix (array (N,)), shape (N, 2)."""
        t = skyfield_time(np.atleast_1d(posix) + self.time_offset)
        alt, az, _ = (self.satellite - observer.position).at(t).altaz()
        return np.stack((alt.degrees, az.degrees), axis=-1)


class StarCatalog:
    """A list of stars with ICRS positions and magnitudes.

    Args:
        ra, dec (numpy.ndarray): Right ascension and declination in degrees.
        magnitude (numpy.ndarray): Apparent magnitudes.
    """
    def __init__(self, ra, dec, magnitude):
        self.ra = np.asarray(ra, dtype=float)
        self.dec = np.asarray(dec, dtype=float)
        self.magnitude = np.asarray(magnitude, dtype=float)
        self._unit = _unit(np.deg2rad(self.ra), np.deg2rad(self.dec))

    def __len__(self):
        return self.ra.size

    @classmethod
    def from_tetra3(cls, path=None):
        """Load the stars of a tetra3 database (default: tetra3's default_database.npz next to the tetra3 package).

        The default database has 8416 stars to magnitude 7, thinned to about 20 per 12 degree field.
        """
        if path is None:
            import tetra3
            path = Path(tetra3.__file__).parent / 'default_database.npz'
        with np.load(path) as data:
            table = data['star_table']
        return cls(np.rad2deg(table[:, 0]), np.rad2deg(table[:, 1]), table[:, 5])

    @classmethod
    def random(cls, density, magnitude_range=(8.0, 12.0), seed=0):
        """Random stars over the whole sky.

        Args:
            density (float): Stars per square degree.
            magnitude_range (tuple): Magnitudes are uniform in this range.
            seed (int): Random seed (same seed, same stars).
        """
        rng = np.random.default_rng(seed)
        n = rng.poisson(density * 41253)
        ra = rng.uniform(0, 360, n)
        dec = np.rad2deg(np.arcsin(rng.uniform(-1, 1, n)))
        return cls(ra, dec, rng.uniform(*magnitude_range, n))

    def __add__(self, other):
        return StarCatalog(np.concatenate((self.ra, other.ra)), np.concatenate((self.dec, other.dec)),
                           np.concatenate((self.magnitude, other.magnitude)))

    def near(self, unit_vector, radius):
        """Index array of the stars within radius (degrees) of a direction (ICRS unit vector)."""
        return np.nonzero(self._unit @ unit_vector > np.cos(np.deg2rad(radius)))[0]

    def alt_az(self, observer, posix, index=None):
        """(alt, az) in degrees of the stars (or the subset index) at times posix (array (N,)), shape (M, N, 2).

        Positions are computed at the first and last time and interpolated linearly in between, which is accurate
        to well under an arcsecond over an exposure. Precession, nutation and Earth rotation are included; annual
        aberration (up to 20 arcsec, about the same for all stars in a field) is not, because it would need a
        planetary ephemeris.
        """
        posix = np.atleast_1d(np.asarray(posix, dtype=float))
        index = np.arange(len(self)) if index is None else np.asarray(index)
        if index.size == 0:
            return np.zeros((0, posix.size, 2))
        ends = []
        for p in (posix.min(), posix.max()):
            ends.append(observer.alt_az_of_icrs(self._unit[index], p))  # (M, 2)
        if posix.max() == posix.min():
            return np.repeat(ends[0][:, None, :], posix.size, axis=1)
        f = ((posix - posix.min()) / (posix.max() - posix.min()))[None, :, None]
        d_az = (ends[1][:, 1] - ends[0][:, 1] + 180) % 360 - 180
        end = np.stack((ends[1][:, 0], ends[0][:, 1] + d_az), axis=-1)
        return ends[0][:, None, :] + f * (end - ends[0])[:, None, :]
