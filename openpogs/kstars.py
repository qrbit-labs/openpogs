"""Targets from KStars
===================

:class:`openpogs.kstars.KStarsServer` shows OpenPOGS to KStars as an INDI mount, so that a target can be chosen on
KStars' sky map: in the menu of the mount "OpenPOGS", pick *Track satellite* for a satellite or *Goto* for a star::

    import openpogs
    from openpogs.kstars import KStarsServer

    system = openpogs.System()
    ...  # Add the mount and cameras, set the location and alignment
    server = KStarsServer(system)
    server.start()

Then connect KStars to host localhost, port 7630. KStars sends the satellite's TLE; OpenPOGS finds the pass and sets it
as its target. Tracking starts when the operator starts it in OpenPOGS, or at once with ``auto_start=True``. KStars'
*Abort* stops OpenPOGS. The mount's position is sent to KStars, which draws it on the sky map.

For *Goto* KStars only sends a position, not what is there. OpenPOGS follows it like a star, which is wrong for a
satellite, and after some minutes for the Moon.

On Linux :meth:`KStarsServer.open_kstars` opens KStars and connects it, which the GUI's *Open KStars* button does.

KStars sends its location and time when it connects. OpenPOGS takes the location if it has none, and otherwise only
compares them (:attr:`KStarsServer.location_distance`, :attr:`KStarsServer.clock_error`). KStars' time is never used for
tracking: its clock can be paused, sped up or set to another date.

The server only defines what OpenPOGS supports (position, stars, satellites, abort), so KStars doesn't offer Sync or
Park for it. It works with every mount OpenPOGS can drive, as it doesn't talk to the mount's driver itself.

INDI has no passwords: whoever can reach the port can move the telescope. The server therefore only accepts
connections from the same computer unless another ``host`` is given.
"""

import ast
import json
import math
import socket
import subprocess
from datetime import datetime, timedelta, timezone
from shutil import which
from threading import Event, Lock, RLock, Thread
from time import monotonic
from xml.etree.ElementTree import XMLPullParser
from xml.sax.saxutils import escape, quoteattr

import numpy as np
from astropy.coordinates import ITRS, TETE, SkyCoord, get_sun
from astropy.time import Time as apy_time
from skyfield import api as sf_api, sgp4lib as sgp4

from .system import _system_data_dir

DEVICE = 'OpenPOGS'
DEFAULT_PORT = 7630
_TELESCOPE_INTERFACE = 1  # INDI::BaseDevice::TELESCOPE_INTERFACE
_SETTLE_TIME = 8  # Seconds a rate-controlled slew needs on top of distance / max rate, as it slows down at the end
_MAX_REQUEST = 1 << 16  # Bytes in one request; a TLE is under 200
_LOCATION_TOLERANCE = .5  # km. A satellite 400 km away is seen .07 degrees off from there
_CLOCK_TOLERANCE = 3  # Seconds. KStars sends whole seconds
_SUN_DISTANCE = 10  # Degrees. A star that is nearer to the Sun is refused
_OPEN_TIMEOUT = 60  # Seconds KStars may take to open
_SEND_TIMEOUT = 2  # Seconds a client may hold up the server, and so an abort, before it is disconnected


def parse_tle(text):
    """Name and (line 1, line 2) from the text of a TLE with or without a name line.

    Raises:
        ValueError: If it isn't a valid TLE.
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        # KStars has no TLE for satellites whose catalogue number doesn't fit in one
        raise ValueError('KStars sent no TLE for this satellite')
    if len(lines) not in (2, 3):
        raise ValueError('Not a TLE: expected 2 or 3 lines, got {}'.format(len(lines)))
    line1, line2 = lines[-2:]
    for number, line in (('1', line1), ('2', line2)):
        if len(line) != 69 or not line.startswith(number + ' '):
            raise ValueError('Line {} of the TLE is not valid'.format(number))
        checksum = sum(int(c) if c.isdigit() else c == '-' for c in line[:68]) % 10
        if line[68] != str(checksum):
            raise ValueError('Line {} of the TLE has a wrong checksum'.format(number))
    if line1[2:7] != line2[2:7]:
        raise ValueError('The lines of the TLE are of different satellites')
    name = lines[0] if len(lines) == 3 else ''
    if name.startswith('0 '):
        name = name[2:]
    return name, (line1, line2)


def find_pass(satellite, location, now, ts, min_alt=10, hours=24):
    """The pass going on now, or the next one.

    Args:
        satellite (skyfield EarthSatellite): The satellite.
        location (tuple of float): Latitude, longitude (degrees) and height (m).
        now (datetime.datetime): Timezone-aware time to search from.
        ts (skyfield Timescale): Timescale to calculate with.
        min_alt (float, optional): The pass is the time the satellite is higher than this (degrees). Default 10.
        hours (float, optional): How far to search. Default 24.

    Returns:
        tuple: Start and end (datetime). The start is None if the satellite is up now, the end is None if it doesn't
        set within the search. Returns None if there is no pass.

    Raises:
        ValueError: If the TLE can't be propagated to these times.
    """
    site = sf_api.wgs84.latlon(location[0], location[1], elevation_m=location[2])
    t0, t1 = ts.from_datetime(now), ts.from_datetime(now + timedelta(hours=hours))
    altitudes = (satellite - site).at(ts.linspace(t0, t1, 2)).altaz()[0].degrees
    if not np.all(np.isfinite(altitudes)):
        raise ValueError('The TLE can not be used for this time; it may be too old')
    times, events = satellite.find_events(site, t0, t1, altitude_degrees=min_alt)
    rises = [t.utc_datetime() for t, event in zip(times, events) if event == 0]
    sets = [t.utc_datetime() for t, event in zip(times, events) if event == 2]
    if altitudes[0] >= min_alt:
        return None, sets[0] if sets else None
    if not rises:
        return None
    return rises[0], next((t for t in sets if t > rises[0]), None)


def _call_kstars(path, method, *args):
    """PRIVATE: Call a method of the running KStars over D-Bus. Raises AssertionError if that fails."""
    interface = 'org.kde.kstars' + path[len('/KStars'):].replace('/', '.')
    command = ['gdbus', 'call', '--session', '--timeout', '10', '--dest', 'org.kde.kstars', '--object-path', path,
               '--method', '{}.{}'.format(interface, method), *(str(arg) for arg in args)]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as err:
        raise AssertionError('KStars does not answer: {}'.format(err)) from None
    assert result.returncode == 0, 'KStars does not answer: ' + result.stderr.strip()
    return result.stdout.strip()


def is_kstars_open():
    """bool: If KStars is open and can be controlled."""
    try:
        _call_kstars('/KStars', 'location')
        return True
    except AssertionError:
        return False


def read_kstars_location():
    """Ask the open KStars for its location. It doesn't have to be connected to OpenPOGS. Only on Linux.

    Returns:
        tuple: Latitude, longitude (degrees), height (m), and the name of the place (str, may be empty).
    """
    answer = _call_kstars('/KStars', 'location')
    try:
        place = json.loads(ast.literal_eval(answer)[0])  # A tuple with one string, as gdbus prints it
        lat, lon, height = (float(place[key]) for key in ('latitude', 'longitude', 'elevation'))
    except (ValueError, SyntaxError, LookupError, TypeError):
        raise AssertionError('KStars gave no location: ' + answer) from None
    assert -90 <= lat <= 90 and -360 <= lon <= 360, 'KStars gave no location: ' + answer
    return lat, (lon + 180) % 360 - 180, height if math.isfinite(height) else 0., str(place.get('name') or '')


def _can_kstars_connect():
    """PRIVATE: bool: If KStars is far enough in starting to connect to an INDI server."""
    try:
        _call_kstars('/KStars/INDI', 'getDevices')
        return True
    except AssertionError:
        return False


def set_kstars_clock(time, utc_offset=0):
    """Set the clock of the open KStars and let it run at normal speed. Only on Linux.

    Args:
        time (datetime.datetime): The time, with its time zone.
        utc_offset (float): Hours from UTC to the local time at KStars' location.
    """
    local = (time.astimezone(timezone.utc) + timedelta(hours=utc_offset, seconds=.5)).timetuple()
    _call_kstars('/KStars', 'setLocalTime', *local[:6])
    _call_kstars('/KStars/SimClock', 'setClockScale', 1.0)
    _call_kstars('/KStars/SimClock', 'start')


class _Property:
    """One INDI property of the server: how to write its definition and updates."""
    def __init__(self, type_, name, label, group, perm, elements, rule=None, state='Idle', limits=None):
        self.type, self.name, self.label, self.group, self.perm = type_, name, label, group, perm
        self.rule, self.state = rule, state
        self.limits = limits or {}  # Of numbers
        self.labels = {key: label for key, (label, _) in elements.items()}
        self.values = {key: value for key, (_, value) in elements.items()}

    def _xml(self, tag, attributes, children):
        attributes = ''.join(' {}={}'.format(k, quoteattr(str(v))) for k, v in attributes.items() if v is not None)
        return '<{0}{1}>{2}</{0}>\n'.format(tag, attributes, children)

    def _text(self, key):
        value = self.values[key]
        return repr(float(value)) if self.type == 'Number' else escape(value)

    def definition(self, timestamp):
        children = ''
        for key, label in self.labels.items():
            attributes = {'name': key, 'label': label}
            if self.type == 'Number':
                low, high = self.limits[key]
                attributes.update(format='%010.6m', min=low, max=high, step=0)
            children += self._xml('def' + self.type, attributes, self._text(key))
        return self._xml('def{}Vector'.format(self.type),
                         {'device': DEVICE, 'name': self.name, 'label': self.label, 'group': self.group,
                          'state': self.state, 'perm': self.perm, 'rule': self.rule, 'timeout': 60,
                          'timestamp': timestamp}, children)

    def update(self, timestamp, message=None):
        children = ''.join(self._xml('one' + self.type, {'name': key}, self._text(key)) for key in self.values)
        return self._xml('set{}Vector'.format(self.type),
                         {'device': DEVICE, 'name': self.name, 'state': self.state, 'timeout': 60,
                          'timestamp': timestamp, 'message': message}, children)


class _Client:
    """A connected INDI client."""
    def __init__(self, sock, address):
        self.socket, self.address = sock, address
        self._lock = Lock()

    def send(self, xml):
        """Send, or disconnect a client that doesn't read, so that it can't hold up the others."""
        try:
            with self._lock:
                self.socket.sendall(xml.encode('utf-8'))
        except OSError:
            self.close()

    def close(self):
        try:
            self.socket.shutdown(socket.SHUT_RDWR)  # Also wakes up the thread reading from it
        except OSError:
            pass


class KStarsServer:
    """An INDI server with one mount, "OpenPOGS", through which KStars sends satellites and stars to track.

    Args:
        system (openpogs.System): The System to control.
        port (int, optional): TCP port. Default 7630. 0 for any free port (see :attr:`port` after :meth:`start`).
        host (str, optional): Address to listen on. Default '127.0.0.1', only this computer. INDI has no passwords:
            use another address only on a network you trust.
        auto_start (bool, optional): If True, *Track satellite* in KStars starts tracking, which moves the mount. If
            False (the default) it only sets the target, and the operator starts tracking in OpenPOGS. The same goes
            for *Goto*.
        min_alt (float, optional): Altitude (degrees) above which a pass is tracked. Default 10.
        max_wait (float, optional): With auto_start, don't start tracking if the pass starts later than this
            (seconds); the target is still set. Default 1800.
        update_period (float, optional): Seconds between updates of the mount's position. Default 0.5.
    """

    def __init__(self, system, port=DEFAULT_PORT, host='127.0.0.1', auto_start=False, min_alt=10, max_wait=1800,
                 update_period=.5):
        self.system, self.host, self.port = system, host, int(port)
        self.auto_start, self.min_alt, self.max_wait = auto_start, min_alt, max_wait
        self.update_period = update_period
        self._logger = system._logger.getChild('kstars')  # Uses the System's log file and console
        self._listener = None
        self._clients = []
        self._threads = []
        self._stop_event = Event()
        self._lock = RLock()  # Held while handling a request and while sending, so that updates stay in order
        self._was_tracking = False
        self._timescale = sf_api.Loader(_system_data_dir, expire=False).timescale()
        self._kstars_location = None  # Latitude, longitude, height
        self._clock_error = None  # Seconds
        self._utc_offset = 0  # Hours
        satellite, main, site = 'Satellite', 'Main Control', 'Site Management'
        self._properties = {p.name: p for p in (
            _Property('Switch', 'CONNECTION', 'Connection', main, 'rw',
                      {'CONNECT': ('Connect', 'On'), 'DISCONNECT': ('Disconnect', 'Off')}, 'OneOfMany', 'Ok'),
            _Property('Text', 'DRIVER_INFO', 'Driver Info', 'General Info', 'ro',
                      {'DRIVER_NAME': ('Name', DEVICE), 'DRIVER_EXEC': ('Exec', 'openpogs'),
                       'DRIVER_VERSION': ('Version', '1.0'),
                       'DRIVER_INTERFACE': ('Interface', str(_TELESCOPE_INTERFACE))}),
            _Property('Switch', 'TELESCOPE_ABORT_MOTION', 'Abort', main, 'rw', {'ABORT': ('Abort', 'Off')},
                      'AtMostOne'),
            _Property('Text', 'SAT_TLE_TEXT', 'Orbit Params', satellite, 'rw', {'TLE': ('TLE', '')}),
            _Property('Text', 'SAT_PASS_WINDOW', 'Pass Window', satellite, 'rw',
                      {'SAT_PASS_WINDOW_START': ('Start UTC', ''), 'SAT_PASS_WINDOW_END': ('End UTC', '')}),
            _Property('Switch', 'SAT_TRACKING_STAT', 'Sat tracking', satellite, 'rw',
                      {'SAT_TRACK': ('Track', 'Off'), 'SAT_HALT': ('Halt', 'On')}, 'OneOfMany'),
            _Property('Number', 'GEOGRAPHIC_COORD', 'Scope Location', site, 'rw',
                      {'LAT': ('Lat (dd:mm:ss)', 0), 'LONG': ('Lon (dd:mm:ss)', 0), 'ELEV': ('Elevation (m)', 0)},
                      limits={'LAT': (-90, 90), 'LONG': (0, 360), 'ELEV': (-500, 10000)}),
            _Property('Text', 'TIME_UTC', 'UTC', site, 'rw',
                      {'UTC': ('UTC Time', ''), 'OFFSET': ('UTC Offset', '')}),
        )}

    # Server
    @property
    def is_running(self):
        """bool: True while the server accepts connections."""
        return self._listener is not None

    @property
    def is_connected(self):
        """bool: True while KStars (or another INDI client) is connected."""
        return bool(self._clients)

    def open_kstars(self):
        """Connect KStars to this server, and open it first if it isn't open. Only on Linux. Takes until KStars is
        open. Raises AssertionError if it doesn't work."""
        assert self.is_running, 'The server for KStars is not running'
        assert which('gdbus') is not None, \
            "Can't control KStars on this computer. In KStars' Device Manager, add localhost with port {}, and " \
            'connect'.format(self.port)
        process = None
        if not is_kstars_open():
            assert which('kstars') is not None, 'KStars is not installed'
            self._logger.info('Opening KStars')
            process = subprocess.Popen(['kstars'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True)  # Stays open after OpenPOGS
        end = monotonic() + _OPEN_TIMEOUT
        while not _can_kstars_connect():  # KStars answers a few seconds before it can connect
            assert process is None or process.poll() is None, 'KStars closed again'
            assert monotonic() < end, 'KStars is not ready. If it shows a question, answer it and try again'
            assert not self._stop_event.wait(.5), 'OpenPOGS was closed'
        if not self.is_connected:
            _call_kstars('/KStars/INDI', 'connect', 'localhost', self.port)
            end = monotonic() + 10
            while not self.is_connected:
                assert monotonic() < end, 'KStars did not connect'
                assert not self._stop_event.wait(.1), 'OpenPOGS was closed'

    # What KStars has set
    @property
    def kstars_location(self):
        """tuple of float or None: Latitude, longitude (degrees) and height (m) that KStars sent when it connected."""
        return self._kstars_location if self.is_connected else None

    @property
    def location_distance(self):
        """float or None: Distance (km) from the location in OpenPOGS to the one in KStars, if that matters."""
        location, alignment = self.kstars_location, self.system.alignment
        if location is None or not alignment.is_located:
            return None
        lat_1, lon_1, lat_2, lon_2 = np.deg2rad((*alignment.get_location_lat_lon_height()[:2], *location[:2]))
        haversine = np.sin((lat_2 - lat_1) / 2)**2 + np.cos(lat_1) * np.cos(lat_2) * np.sin((lon_2 - lon_1) / 2)**2
        distance = float(2 * 6371 * np.arcsin(np.sqrt(min(1, haversine))))
        return distance if distance > _LOCATION_TOLERANCE else None

    @property
    def clock_error(self):
        """float or None: Seconds KStars' clock was ahead when it was last set or connected, if that matters. If it is
        paused or sped up later KStars doesn't tell."""
        error = self._clock_error
        return error if self.is_connected and error is not None and abs(error) > _CLOCK_TOLERANCE else None

    def set_kstars_location(self, location):
        """Correct what is known of KStars' location, as KStars doesn't say when it is changed.

        Args:
            location (tuple of float): Latitude, longitude (degrees) and height (m).
        """
        self._kstars_location = tuple(location)

    def use_kstars_location(self):
        """Take the location from KStars. Must not be tracking. If the mount is aligned to the horizon or the pole
        that is done again for the new location."""
        location, alignment = self.kstars_location, self.system.alignment
        assert location is not None, 'KStars has not sent its location'
        assert not self.system.control_loop_thread.is_running, 'Stop tracking first'
        assert not self.system.is_aligning, 'Wait until the telescope is aligned'
        method = alignment.method
        alignment.set_location_lat_lon(*location)
        if method in ('enu', 'equatorial'):
            alignment.set_alignment(method)
        elif method is None and self.system.mount is not None:
            self.system.use_mount_angles()
        self._logger.info('Location from KStars: {:.4f} N, {:.4f} E, {:.0f} m'.format(*location))

    def correct_kstars_clock(self):
        """Set KStars' clock to the time OpenPOGS uses. Only on Linux."""
        set_kstars_clock(apy_time.now().to_datetime(timezone=timezone.utc), self._utc_offset)

    def start(self):
        """Start the server. Raises OSError if the port is in use."""
        assert not self.is_running, 'Already running'
        self._listener = socket.create_server((self.host, self.port))
        self.port = self._listener.getsockname()[1]
        self._stop_event.clear()
        self._threads = [Thread(target=target, name='KStarsServer-' + name, daemon=True)
                         for target, name in ((self._accept, 'accept'), (self._watch, 'watch'))]
        for thread in self._threads:
            thread.start()
        self._logger.info('KStars can connect to {}:{}'.format(self.host, self.port))

    def stop(self):
        """Stop the server and disconnect the clients. Doesn't stop tracking."""
        if not self.is_running:
            return
        self._stop_event.set()
        try:
            self._listener.shutdown(socket.SHUT_RDWR)  # Wakes up accept() on Linux
        except OSError:
            pass
        self._listener.close()
        for client in list(self._clients):
            client.close()
        for thread in self._threads:
            thread.join(timeout=2)
        self._listener = None

    def _accept(self):
        """PRIVATE: Accept clients (runs in its own thread)."""
        while not self._stop_event.is_set():
            try:
                sock, address = self._listener.accept()
            except OSError:
                if self._stop_event.wait(.1):
                    return
                continue
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(_SEND_TIMEOUT)
            client = _Client(sock, address)
            Thread(target=self._serve, args=(client,), name='KStarsServer-client', daemon=True).start()

    def _serve(self, client):
        """PRIVATE: Read the requests of one client (runs in its own thread)."""
        self._logger.info('INDI client connected from {}'.format(client.address[0]))
        parser = XMLPullParser(events=('start', 'end'))
        parser.feed('<indistream>')
        depth, size = 0, 0
        try:
            while not self._stop_event.is_set():
                try:
                    data = client.socket.recv(4096)
                except TimeoutError:  # Nothing to read; the timeout is for sending
                    continue
                if not data:
                    break
                size += len(data)
                parser.feed(data)
                for event, element in parser.read_events():
                    if event == 'start':
                        depth += 1
                        if depth == 1:
                            root = element
                    else:
                        depth -= 1
                        if depth == 1:  # A complete request
                            self._handle(client, element)
                            root.clear()
                            size = 0
                if size > _MAX_REQUEST:
                    self._logger.warning('Disconnecting an INDI client: request too long')
                    break
        except OSError:
            pass
        except Exception:
            self._logger.warning('Disconnecting an INDI client: bad request', exc_info=True)
        finally:
            with self._lock:
                if client in self._clients:
                    self._clients.remove(client)
                if not self._clients:
                    self._kstars_location = self._clock_error = None
            client.close()
            client.socket.close()
            self._logger.info('INDI client disconnected')

    @staticmethod
    def _timestamp():
        return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')

    def _broadcast(self, xml):
        for client in list(self._clients):
            client.send(xml)

    def _update(self, name, state=None, message=None, **values):
        """PRIVATE: Change a property and tell the clients."""
        with self._lock:
            prop = self._properties[name]
            prop.values.update(values)
            if state is not None:
                prop.state = state
            self._broadcast(prop.update(self._timestamp(), message))

    # Requests
    def _handle(self, client, element):
        """PRIVATE: Handle one request."""
        if element.get('device') not in (None, DEVICE):
            return
        name = element.get('name')
        with self._lock:
            if element.tag == 'getProperties':
                if client not in self._clients:
                    self._clients.append(client)
                if self.system.alignment.is_located:
                    lat, lon, height = self.system.alignment.get_location_lat_lon_height()
                    self._properties['GEOGRAPHIC_COORD'].values.update(LAT=lat, LONG=lon % 360, ELEV=height)
                for prop in self._properties.values():
                    if name in (None, prop.name):
                        client.send(prop.definition(self._timestamp()))
                return
            prop = self._properties.get(name)
            if prop is None or element.tag != 'new{}Vector'.format(prop.type) or prop.perm == 'ro':
                return
            values = {child.get('name'): (child.text or '').strip() for child in element
                      if child.get('name') in prop.values}
            try:
                getattr(self, '_on_' + name.lower())(values)
            except Exception as err:
                if not isinstance(err, (AssertionError, ValueError)):
                    self._logger.warning('Request failed', exc_info=True)
                self._logger.warning('Refused {} from KStars: {}'.format(name, err))
                self._update(name, 'Alert', str(err) or type(err).__name__)

    def _on_connection(self, values):
        # The device is there for as long as OpenPOGS runs
        self._update('CONNECTION', 'Ok')

    def _on_geographic_coord(self, values):
        lat, lon, height = (float(values.get(key, 'nan')) for key in ('LAT', 'LONG', 'ELEV'))
        assert -90 <= lat <= 90 and -360 <= lon <= 360, 'Not a location'
        self._kstars_location = lat, (lon + 180) % 360 - 180, height if math.isfinite(height) else 0.
        if not self.system.alignment.is_located:
            self.use_kstars_location()
        self._update('GEOGRAPHIC_COORD', 'Ok', LAT=lat, LONG=lon % 360, ELEV=self._kstars_location[2])

    def _on_time_utc(self, values):
        time = datetime.fromisoformat(values['UTC'])
        if time.tzinfo is None:
            time = time.replace(tzinfo=timezone.utc)
        self._clock_error = (time - apy_time.now().to_datetime(timezone=timezone.utc)).total_seconds()
        self._utc_offset = float(values.get('OFFSET') or 0)
        self._update('TIME_UTC', 'Ok', **values)

    def _on_on_coord_set(self, values):
        self._update('ON_COORD_SET', 'Ok')  # There is only one choice

    def _on_equatorial_eod_coord(self, values):
        """PRIVATE: KStars' Goto: set a position between the stars as the target, and start tracking if auto_start."""
        system = self.system
        ra, dec = (float(values.get(key, 'nan')) for key in ('RA', 'DEC'))
        assert 0 <= ra <= 24 and -90 <= dec <= 90, 'Not a position'
        assert system.alignment.is_located, 'Set the location in OpenPOGS first'
        assert not system.is_busy, 'OpenPOGS is busy. Abort first'
        time = apy_time.now()
        star, sun = SkyCoord(ra * 15, dec, unit='deg', frame=TETE(obstime=time)).icrs, get_sun(time)  # Is sent of date
        altitude, sun_altitude = (float(system.alignment.get_enu_altaz_from_itrf_xyz(
            np.array(body.transform_to(ITRS(obstime=time)).cartesian.xyz.value))[0]) for body in (star, sun))
        assert altitude > 0, 'This position is below the horizon now'
        assert sun_altitude < -1 or star.transform_to(sun.frame).separation(sun).deg > _SUN_DISTANCE, 'Too near the Sun'
        system.target.set_target_from_ra_dec(star.ra.deg, star.dec.deg)

        # Goto is also in the menu of satellites, planets and the Moon, and looks the same here
        position = 'RA {}h {:02d}m, Dec {:+.1f}'.format(*divmod(round(ra * 60) % 1440, 60), dec)
        system.target.name = 'Fixed position ' + position
        message = 'Target: a fixed position in the sky, ' + position
        if self.auto_start:
            now = time.to_datetime(timezone=timezone.utc)
            system.target.start_time = apy_time(now + timedelta(seconds=self._slew_time(now)))
            system.start_tracking()  # KStars is told by _watch
        else:
            message += '. Start tracking in OpenPOGS'
        self._logger.info(message)
        self._update('EQUATORIAL_EOD_COORD', 'Busy' if self.auto_start else 'Idle', message)

    def _on_telescope_abort_motion(self, values):
        if values.get('ABORT') == 'On':
            self._abort()
        self._update('TELESCOPE_ABORT_MOTION', 'Ok', ABORT='Off')

    def _abort(self):
        self._logger.info('Abort from KStars')
        self.system.stop()
        self._was_tracking = False
        self._update('SAT_TRACKING_STAT', 'Idle', 'Stopped', SAT_TRACK='Off', SAT_HALT='On')

    def _on_sat_tle_text(self, values):
        name, tle = parse_tle(values.get('TLE', ''))
        # Only used when tracking is asked for, so this doesn't disturb a satellite being tracked
        self._update('SAT_TLE_TEXT', 'Ok', TLE='\n'.join(((name,) if name else ()) + tle))

    def _on_sat_pass_window(self, values):
        # KStars always sends the next minute. It has to be accepted, or KStars doesn't go on, but the pass is found
        # from the TLE.
        self._update('SAT_PASS_WINDOW', 'Ok', **values)

    def _on_sat_tracking_stat(self, values):
        if values.get('SAT_TRACK') == 'On':
            self._track()
        elif values.get('SAT_HALT') == 'On':
            self._abort()

    def _track(self):
        """PRIVATE: Set the satellite as the target and start tracking it if auto_start."""
        system = self.system
        name, tle = parse_tle(self._properties['SAT_TLE_TEXT'].values['TLE'])
        assert system.alignment.is_located, 'Set the location in OpenPOGS first'
        assert not system.control_loop_thread.is_running, 'OpenPOGS is already tracking. Abort first'
        assert not system.is_aligning, 'OpenPOGS is busy. Abort first'
        now = apy_time.now().to_datetime(timezone=timezone.utc)
        satellite = sgp4.EarthSatellite(*tle, name=name, ts=self._timescale)
        name = name or 'satellite {}'.format(satellite.model.satnum)
        found = find_pass(satellite, system.alignment.get_location_lat_lon_height(), now, self._timescale,
                          self.min_alt)
        assert found is not None, '{} does not rise above {:g} degrees in the next 24 hours'.format(name, self.min_alt)
        start, end = found
        system.target.set_target_from_tle(tle, *(None if t is None else apy_time(t) for t in found))
        system.target.name = name

        message = 'Target {}: '.format(name)
        message += 'up now' if start is None else 'rises at {:%H:%M:%S} UTC'.format(start)
        if end is not None:
            message += ', sets at {:%H:%M:%S} UTC'.format(end)
        age = abs((now - satellite.epoch.utc_datetime()).total_seconds()) / 86400
        if age > 3:
            message += '. Its TLE is {:.0f} days old: update the TLEs in KStars'.format(age)
        if not self.auto_start:
            started, message = False, message + '. Start tracking in OpenPOGS'
        elif start is not None and (start - now).total_seconds() > self.max_wait:
            started, message = False, message + '. Too early to start: start tracking in OpenPOGS'
        else:
            # The control loop slews to where the target is at the start time and waits there. For a satellite that is
            # up already, that must be where it will be once the mount gets there, not where it is now.
            earliest = now + timedelta(seconds=self._slew_time(now))
            if start is None or start < earliest:
                assert end is None or earliest < end, '{} sets before the mount can reach it'.format(name)
                system.target.start_time = apy_time(earliest)
            system.start_tracking()
            started = self._was_tracking = True
        self._logger.info(message)
        self._update('SAT_TRACKING_STAT', 'Busy' if started else 'Ok', message,
                     SAT_TRACK='On' if started else 'Off', SAT_HALT='Off' if started else 'On')

    def _slew_time(self, now):
        """PRIVATE: Seconds until the mount can be at the target, which moves on while the mount slews."""
        mount = self.system.mount
        assert mount is not None and mount.is_init, 'No mount in OpenPOGS'
        position, seconds = np.array(mount.get_alt_az()), 0
        for _ in range(10):
            target = self.system.get_alt_az_of_target(apy_time(now + timedelta(seconds=seconds)))[0]
            distance = np.abs((target - position + 180) % 360 - 180)
            seconds = float(np.max(distance / mount.max_rate)) + _SETTLE_TIME
        return seconds

    # Status
    def get_ra_dec(self):
        """tuple of float: Where the mount points, as right ascension (hours) and declination (degrees) of date. None
        if it isn't known: no mount, or no location or alignment."""
        mount, alignment = self.system.mount, self.system.alignment
        if mount is None or not mount.is_init or not alignment.is_located or not alignment.is_aligned:
            return None
        now = apy_time.now()
        if self.system.control_loop_thread.is_running:
            # The control loop reads the position all the time. Don't add traffic to the mount
            com = mount.state_cache['alt'], mount.state_cache['azi']
        else:
            com = mount.get_alt_az()
        x, y, z = alignment.get_itrf_xyz_from_mnt_altaz(alignment.get_mnt_altaz_from_com_altaz(com))
        sidereal_time = self._timescale.from_astropy(now).gast
        return ((sidereal_time + math.degrees(math.atan2(y, x)) / 15) % 24,
                math.degrees(math.asin(max(-1, min(1, z)))))

    def _watch(self):
        """PRIVATE: Send the position and the end of tracking to the clients (runs in its own thread)."""
        failed = False
        while not self._stop_event.wait(self.update_period):
            try:
                position = self.get_ra_dec() if self._clients else None
                failed = False
            except Exception:
                if not failed:  # Once, not at every update
                    self._logger.warning("Failed to read the mount's position", exc_info=True)
                failed, position = True, None
            with self._lock:
                tracking = self.system.control_loop_thread.is_running
                if tracking != self._was_tracking:
                    # Started or stopped in OpenPOGS, or the pass is over
                    self._was_tracking = tracking
                    self._update('SAT_TRACKING_STAT', 'Busy' if tracking else 'Idle',
                                 'Tracking started' if tracking else 'Tracking ended',
                                 SAT_TRACK='On' if tracking else 'Off', SAT_HALT='Off' if tracking else 'On')
                self._update_position(position, tracking)

    def _update_position(self, position, tracking):
        """PRIVATE: Send the position. The property is only defined once a position is known, and with it Goto."""
        name = 'EQUATORIAL_EOD_COORD'
        prop = self._properties.get(name)
        if position is None:
            if prop is not None and prop.state != 'Alert':
                self._update(name, 'Alert')
            return
        ra, dec = position
        if prop is None:
            prop = _Property('Number', name, 'Eq. Coordinates', 'Main Control', 'rw',
                             {'RA': ('RA (hh:mm:ss)', ra), 'DEC': ('DEC (dd:mm:ss)', dec)},
                             limits={'RA': (0, 24), 'DEC': (-90, 90)})
            self._properties[name] = prop
            self._broadcast(prop.definition(self._timestamp()))
            # KStars offers Goto for TRACK, and would offer Sync for SYNC
            prop = _Property('Switch', 'ON_COORD_SET', 'On Set', 'Main Control', 'rw', {'TRACK': ('Track', 'On')},
                             'OneOfMany')
            self._properties[prop.name] = prop
            self._broadcast(prop.definition(self._timestamp()))
        self._update(name, 'Busy' if tracking else 'Idle', RA=ra, DEC=dec)
