"""Minimal INDI client
====================

A small, thread-based client for the INDI protocol (XML over TCP, https://www.indilib.org), used by the INDI mount and
camera drivers. Standard library only.

The client keeps a copy of every property the server defines, updates it as the server sends changes, and lets the
caller send new values and wait for the result::

    client = IndiClient('localhost', 7624)
    client.connect()
    client.wait_for_property('CCD Simulator', 'CONNECTION')
    client.set_and_wait('CCD Simulator', 'CONNECTION', {'CONNECT': 'On'})
    exposure = client.get('CCD Simulator', 'CCD_EXPOSURE')
    print(exposure.state, exposure['CCD_EXPOSURE_VALUE'])

Callbacks (add_callback) run in the client's reader thread and must return quickly.

Protocol reference: INDI white paper, protocol version 1.7 (Elwood Downey, 2003-2013).
"""

import base64
import logging
import socket
import zlib
from datetime import datetime, timezone
from time import time, sleep
from threading import Thread, Lock, Condition
from xml.etree.ElementTree import XMLPullParser
from xml.sax.saxutils import quoteattr, escape

_VECTOR_TYPES = ('Number', 'Switch', 'Text', 'Light', 'BLOB')
_QUICKACK = getattr(socket, 'TCP_QUICKACK', None)  # Linux only


def parse_number(text):
    """Parse an INDI number, which may be sexagesimal ('-12:30:15.5', '12 30 15'), to float."""
    text = text.strip()
    if ':' in text or (' ' in text and text.count(' ') <= 2):
        parts = text.replace(':', ' ').split()
        negative = parts[0].startswith('-')
        value = 0.0
        for i, part in enumerate(parts):
            value += abs(float(part)) / 60 ** i
        return -value if negative else value
    return float(text)


def parse_timestamp(text):
    """Parse an INDI timestamp (ISO 8601, UTC, no time zone) to a timezone-aware datetime, or None."""
    if not text:
        return None
    try:
        return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class Vector:
    """One INDI property (vector): its definition and current values.

    Attributes:
        device, name (str): Device and property name.
        type (str): 'Number', 'Switch', 'Text', 'Light' or 'BLOB'.
        state (str): 'Idle', 'Ok', 'Busy' or 'Alert'.
        perm (str): 'ro', 'wo' or 'rw' (Light: 'ro').
        rule (str): For switches: 'OneOfMany', 'AtMostOne' or 'AnyOfMany'.
        label, group (str): Description from the driver.
        timestamp (datetime.datetime): Time the driver gave with the latest update (UTC), or None. Often only to the
            second, and from the driver's computer clock.
        received (float): time.time() when the latest update arrived in this client.
        values (dict): Element name -> value (float for numbers, 'On'/'Off' for switches, str for text and lights,
            bytes for BLOBs).
        limits (dict): For numbers, element name -> (min, max, step).
        formats (dict): For BLOBs, element name -> format string (e.g. '.fits').
        version (int): Increases with every update from the server.
    """
    def __init__(self, device, name, type_):
        self.device, self.name, self.type = device, name, type_
        self.state = 'Idle'
        self.perm = 'ro'
        self.rule = None
        self.label = name
        self.group = ''
        self.timestamp = None
        self.received = None
        self.values = {}
        self.limits = {}
        self.formats = {}
        self.version = 0

    def __getitem__(self, element):
        return self.values[element]

    def __repr__(self):
        return '<Vector {}.{} {} {} {}>'.format(self.device, self.name, self.type, self.state,
                                                {k: (v if not isinstance(v, bytes) else '<{} bytes>'.format(len(v)))
                                                 for k, v in self.values.items()})


class IndiError(RuntimeError):
    """A problem talking to the INDI server or device."""


class IndiClient:
    """Thread-based INDI client.

    Args:
        host (str): INDI server host name. Default 'localhost'.
        port (int): INDI server port. Default 7624.
        timeout (float): Default timeout in seconds for waiting methods.
    """

    def __init__(self, host='localhost', port=7624, timeout=5.0):
        self.host, self.port, self.timeout = host, int(port), float(timeout)
        self._logger = logging.getLogger('openpogs.hardware.indi')
        self._socket = None
        self._send_lock = Lock()
        self._condition = Condition()
        self._vectors = {}  # (device, name) -> Vector
        self._callbacks = {}  # (device, name) -> list of functions
        self._thread = None
        self._closing = False
        self.messages = []  # (timestamp, device, message), latest 100
        self.message_count = 0  # Number of messages received
        self.last_definition = 0.0  # time.time() of the latest property definition

    # Connection
    @property
    def is_connected(self):
        """bool: True while connected to the server."""
        return self._socket is not None and self._thread is not None and self._thread.is_alive()

    def connect(self):
        """Connect to the server and ask for all properties. Raises IndiError if the server can't be reached."""
        if self.is_connected:
            return
        try:
            self._socket = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as err:
            raise IndiError('Can not connect to INDI server {}:{}: {}'.format(self.host, self.port, err)) from None
        self._socket.settimeout(None)
        self._socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._closing = False
        self._thread = Thread(target=self._reader, name='IndiClient-{}:{}'.format(self.host, self.port), daemon=True)
        self._thread.start()
        self._send('<getProperties version="1.7"/>')

    def close(self):
        """Disconnect from the server."""
        self._closing = True
        if self._socket is not None:
            try:
                self._socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self._socket.close()
        if self._thread is not None:
            self._thread.join(timeout=2)
        self._socket = None
        with self._condition:
            self._condition.notify_all()

    def _send(self, xml):
        if self._socket is None:
            raise IndiError('Not connected to the INDI server')
        with self._send_lock:
            try:
                self._socket.sendall(xml.encode('utf-8'))
            except OSError as err:
                raise IndiError('Lost connection to the INDI server: ' + str(err)) from None

    # Reading
    def _reader(self):
        """PRIVATE: Read and parse the XML stream from the server (runs in its own thread)."""
        parser = XMLPullParser(events=('start', 'end'))
        parser.feed('<indistream>')
        depth = 0
        try:
            while not self._closing:
                data = self._socket.recv(1 << 20)
                if not data:
                    break
                if _QUICKACK is not None:
                    # Acknowledge at once: indiserver sends replies in several small writes without TCP_NODELAY,
                    # so a delayed acknowledgement here holds each reply back by 40 ms (Linux resets this flag)
                    self._socket.setsockopt(socket.IPPROTO_TCP, _QUICKACK, 1)
                parser.feed(data)
                for event, element in parser.read_events():
                    if event == 'start':
                        depth += 1
                    else:
                        depth -= 1
                        if depth == 1:  # A complete top-level element
                            try:
                                self._handle(element)
                            except Exception:
                                self._logger.warning('Failed to handle INDI ' + element.tag, exc_info=True)
                            element.clear()
        except OSError:
            pass
        except Exception:
            self._logger.exception('INDI reader stopped')
        finally:
            if not self._closing:
                self._logger.warning('Connection to INDI server {}:{} lost'.format(self.host, self.port))
            with self._condition:
                self._condition.notify_all()

    def _handle(self, element):
        """PRIVATE: Apply one top-level element from the server."""
        tag = element.tag
        device, name = element.get('device'), element.get('name')
        if tag.startswith('def') and tag.endswith('Vector'):
            type_ = tag[3:-6]
            vector = Vector(device, name, type_)
            vector.perm = element.get('perm', 'ro')
            vector.rule = element.get('rule')
            vector.label = element.get('label', name)
            vector.group = element.get('group', '')
            for child in element:
                key = child.get('name')
                if type_ == 'Number':
                    vector.values[key] = parse_number(child.text or '0')
                    vector.limits[key] = tuple(parse_number(child.get(a, '0')) for a in ('min', 'max', 'step'))
                elif type_ == 'BLOB':
                    vector.values[key] = b''
                    vector.formats[key] = ''
                else:
                    vector.values[key] = (child.text or '').strip()
            self._update(vector, element)
            with self._condition:
                self.last_definition = time()
                old = self._vectors.get((device, name))
                if old is not None:
                    vector.version = old.version
                self._vectors[(device, name)] = vector
        elif tag.startswith('set') and tag.endswith('Vector'):
            with self._condition:
                vector = self._vectors.get((device, name))
            if vector is None:
                return
            for child in element:
                key = child.get('name')
                if vector.type == 'Number':
                    vector.values[key] = parse_number(child.text or '0')
                    if child.get('min') is not None:
                        vector.limits[key] = tuple(parse_number(child.get(a, '0')) for a in ('min', 'max', 'step'))
                elif vector.type == 'BLOB':
                    blob = base64.b64decode(''.join((child.text or '').split()))
                    fmt = child.get('format', '')
                    if fmt.endswith('.z'):
                        blob = zlib.decompress(blob)
                        fmt = fmt[:-2]
                    vector.values[key] = blob
                    vector.formats[key] = fmt
                else:
                    vector.values[key] = (child.text or '').strip()
            self._update(vector, element)
        elif tag == 'delProperty':
            with self._condition:
                for key in [k for k in self._vectors if k[0] == device and (name is None or k[1] == name)]:
                    del self._vectors[key]
                self._condition.notify_all()
            return
        elif tag == 'message':
            self._message(element)
            return
        else:
            return
        self._message(element)
        for func in tuple(self._callbacks.get((device, name), ())) + tuple(self._callbacks.get((device, None), ())):
            try:
                func(vector)
            except Exception:
                self._logger.warning('INDI callback failed', exc_info=True)

    def _update(self, vector, element):
        """PRIVATE: Common attributes of def/set vectors; wakes up waiters."""
        if element.get('state'):
            vector.state = element.get('state')
        vector.timestamp = parse_timestamp(element.get('timestamp')) or vector.timestamp
        vector.received = time()
        with self._condition:
            vector.version += 1
            self._condition.notify_all()

    def _message(self, element):
        text = element.get('message')
        if text:
            with self._condition:
                self.messages = (self.messages + [(element.get('timestamp'), element.get('device'), text)])[-100:]
                self.message_count += 1
                self._condition.notify_all()
            self._logger.debug('INDI {}: {}'.format(element.get('device'), text))

    # Reading properties
    def devices(self):
        """list of str: Names of the devices the server has defined."""
        with self._condition:
            return sorted({device for device, _ in self._vectors})

    def properties(self, device):
        """list of str: Names of the properties of a device."""
        with self._condition:
            return sorted(name for d, name in self._vectors if d == device)

    def get(self, device, name):
        """The Vector for a property, or None if not defined."""
        with self._condition:
            return self._vectors.get((device, name))

    def wait_for_property(self, device, name, timeout=None):
        """Wait until a property is defined and return its Vector. Raises IndiError on timeout."""
        timeout = self.timeout if timeout is None else timeout
        with self._condition:
            if not self._condition.wait_for(lambda: (device, name) in self._vectors or not self.is_connected,
                                            timeout):
                raise IndiError('Timed out waiting for INDI property {}.{}'.format(device, name))
            if (device, name) not in self._vectors:
                raise IndiError('Lost connection to the INDI server')
            return self._vectors[(device, name)]

    def wait_for(self, device, name, condition, timeout=None):
        """Wait until condition(vector) is true for a property and return the Vector. Raises IndiError on timeout."""
        timeout = self.timeout if timeout is None else timeout
        vector = self.wait_for_property(device, name, timeout)
        with self._condition:
            def check():
                current = self._vectors.get((device, name))
                return current is not None and condition(current)
            if not self._condition.wait_for(lambda: check() or not self.is_connected, timeout) or not check():
                raise IndiError('Timed out waiting for INDI property {}.{} (state {})'.format(device, name,
                                                                                            vector.state))
            return self._vectors[(device, name)]

    def wait_for_definitions(self, quiet=0.3, timeout=None):
        """Wait until the server has sent no new property definitions for `quiet` seconds (drivers define many
        properties one after the other after connecting), or until timeout."""
        timeout = self.timeout if timeout is None else timeout
        t0 = time()
        while time() - t0 < timeout:
            with self._condition:
                remaining = self.last_definition + quiet - time()
            if remaining <= 0:
                return
            sleep(min(remaining, 0.05))

    def add_callback(self, device, name, func):
        """Call func(vector) whenever the property is defined or updated. name=None for all properties of the
        device. Runs in the reader thread."""
        self._callbacks.setdefault((device, name), []).append(func)

    def remove_callback(self, device, name, func):
        try:
            self._callbacks[(device, name)].remove(func)
        except (KeyError, ValueError):
            pass

    # Writing properties
    def send(self, device, name, values):
        """Send new values for some or all elements of a property. Returns the property's version before sending
        (see set_and_wait)."""
        vector = self.get(device, name)
        if vector is None:
            raise IndiError('Unknown INDI property {}.{}'.format(device, name))
        if vector.type == 'Switch' and vector.rule == 'OneOfMany':
            # Send all switches so the result does not depend on the old state
            on = [k for k, v in values.items() if v == 'On']
            if len(on) == 1:
                values = {k: ('On' if k == on[0] else 'Off') for k in vector.values}
        for key in values:
            if key not in vector.values:
                raise IndiError('Unknown INDI element {}.{}.{}'.format(device, name, key))
        one = {'Number': 'oneNumber', 'Switch': 'oneSwitch', 'Text': 'oneText', 'BLOB': 'oneBLOB'}[vector.type]
        parts = []
        for key, value in values.items():
            text = repr(float(value)) if vector.type == 'Number' else str(value)
            parts.append('<{0} name={1}>{2}</{0}>'.format(one, quoteattr(key), escape(text)))
        with self._condition:
            version = vector.version
            vector.state = 'Busy'  # As drivers do; set_and_wait waits for the answer
        self._send('<new{0}Vector device={1} name={2}>{3}</new{0}Vector>'.format(
            vector.type, quoteattr(device), quoteattr(name), ''.join(parts)))
        return version

    def set_and_wait(self, device, name, values, timeout=None, ok_states=('Ok', 'Idle'), settle=0.0):
        """Send new values and wait until the driver answers with a state in ok_states. Raises IndiError if the
        driver answers Alert or doesn't answer in time. Returns the Vector.

        Busy normally means the driver is still working, so it is waited out. Some properties stay Busy while an
        activity continues (e.g. TELESCOPE_TRACK_STATE while tracking): include 'Busy' in ok_states for those.

        Some drivers send extra updates of a property, e.g. an echo of an earlier change, or Alert followed by Ok.
        With settle > 0 the answer is the property as it is once no update has come for `settle` seconds."""
        timeout = self.timeout if timeout is None else timeout
        version = self.send(device, name, values)
        done = lambda v: v.version > version and (v.state != 'Busy' or 'Busy' in ok_states)
        vector = self.wait_for(device, name, done, timeout)
        while settle > 0:
            seen = vector.version
            try:
                vector = self.wait_for(device, name, lambda v: v.version > seen, settle)
            except IndiError:
                break  # Nothing new for `settle` seconds
            vector = self.wait_for(device, name, done, timeout)
        if vector.state not in ok_states:
            last = [m for m in self.messages if m[1] == device][-1:]
            raise IndiError('INDI {}.{} answered {}{}'.format(device, name, vector.state,
                                                             (': ' + last[0][2]) if last else ''))
        return vector

    def send_and_answer(self, device, name, values, timeout=None):
        """Send new values and wait for the driver's first reaction: an update of the property, or a message from
        the device (drivers often refuse a request with only an error message). Returns (vector, messages) where
        messages is the list of message texts from the device that arrived after sending. Raises IndiError if there
        is neither in time."""
        timeout = self.timeout if timeout is None else timeout
        with self._condition:
            count = self.message_count
        version = self.send(device, name, values)
        def new_messages():
            n = self.message_count - count
            return [m[2] for m in self.messages[-n:] if m[1] == device] if n > 0 else []
        with self._condition:
            if not self._condition.wait_for(
                    lambda: self._vectors[(device, name)].version > version or new_messages()
                    or not self.is_connected, timeout):
                raise IndiError('No answer from INDI {}.{}'.format(device, name))
            return self._vectors[(device, name)], new_messages()

    def enable_blob(self, device, name=None, mode='Also'):
        """Ask the server to send (mode 'Also' or 'Only') or not send ('Never') BLOBs of a device/property."""
        assert mode in ('Never', 'Also', 'Only')
        attr = ' name={}'.format(quoteattr(name)) if name else ''
        self._send('<enableBLOB device={}{}>{}</enableBLOB>'.format(quoteattr(device), attr, mode))
