"""Satellite targets from KStars
=============================

:class:`openpogs.kstars.KStarsServer` shows OpenPOGS to KStars as an INDI mount, so that a satellite can be chosen on
KStars' sky map: right-click it and pick *Track satellite* in the menu of the mount "OpenPOGS"::

    import openpogs
    from openpogs.kstars import KStarsServer

    system = openpogs.System()
    ...  # Add the mount and cameras, set the location and alignment
    server = KStarsServer(system)
    server.start()

Then connect KStars to host localhost, port 7630. KStars sends the satellite's TLE; OpenPOGS finds the pass and sets it
as its target. Tracking starts when the operator starts it in OpenPOGS, or at once with ``auto_start=True``. KStars'
*Abort* stops OpenPOGS. The mount's position is sent to KStars, which draws it on the sky map.

The server only defines what OpenPOGS supports (position, satellite tracking, abort), so KStars doesn't offer GoTo,
Sync or Park for it. It works with every mount OpenPOGS can drive, as it doesn't talk to the mount's driver itself.

INDI has no passwords: whoever can reach the port can move the telescope. The server therefore only accepts
connections from the same computer unless another ``host`` is given.
"""

import math
import socket
from datetime import datetime, timedelta, timezone
from threading import Event, Lock, RLock, Thread
from xml.etree.ElementTree import XMLPullParser
from xml.sax.saxutils import escape, quoteattr

import numpy as np
from astropy.time import Time as apy_time
from skyfield import api as sf_api, sgp4lib as sgp4

from .system import _system_data_dir

DEVICE = 'OpenPOGS'
DEFAULT_PORT = 7630
_TELESCOPE_INTERFACE = 1  # INDI::BaseDevice::TELESCOPE_INTERFACE
_SETTLE_TIME = 8  # Seconds a rate-controlled slew needs on top of distance / max rate, as it slows down at the end
_MAX_REQUEST = 1 << 16  # Bytes in one request; a TLE is under 200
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


class _Property:
    """One INDI property of the server: how to write its definition and updates."""
    def __init__(self, type_, name, label, group, perm, elements, rule=None, state='Idle'):
        self.type, self.name, self.label, self.group, self.perm = type_, name, label, group, perm
        self.rule, self.state = rule, state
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
                attributes.update(format='%010.6m', min=0 if key == 'RA' else -90, max=24 if key == 'RA' else 90, step=0)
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
    """An INDI server with one mount, "OpenPOGS", through which KStars sends satellites to track.

    Args:
        system (openpogs.System): The System to control.
        port (int, optional): TCP port. Default 7630. 0 for any free port (see :attr:`port` after :meth:`start`).
        host (str, optional): Address to listen on. Default '127.0.0.1', only this computer. INDI has no passwords:
            use another address only on a network you trust.
        auto_start (bool, optional): If True, *Track satellite* in KStars starts tracking, which moves the mount. If
            False (the default) it only sets the target, and the operator starts tracking in OpenPOGS.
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
        satellite, main = 'Satellite', 'Main Control'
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
        )}

    # Server
    @property
    def is_running(self):
        """bool: True while the server accepts connections."""
        return self._listener is not None

    @property
    def is_connected(self):
        """bool: True while a client, such as KStars, is connected."""
        return bool(self._clients)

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
        """PRIVATE: Send the position. The property is only defined once a position is known."""
        name = 'EQUATORIAL_EOD_COORD'
        prop = self._properties.get(name)
        if position is None:
            if prop is not None and prop.state != 'Alert':
                self._update(name, 'Alert')
            return
        ra, dec = position
        if prop is None:
            prop = _Property('Number', name, 'Eq. Coordinates', 'Main Control', 'ro',
                             {'RA': ('RA (hh:mm:ss)', ra), 'DEC': ('DEC (dd:mm:ss)', dec)})
            self._properties[name] = prop
            self._broadcast(prop.definition(self._timestamp()))
        self._update(name, 'Busy' if tracking else 'Idle', RA=ra, DEC=dec)
