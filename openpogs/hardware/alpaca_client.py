"""Minimal ASCOM Alpaca client
=============================

A small client for ASCOM Alpaca devices (https://ascom-standards.org/api/), used by the Alpaca mount and camera
drivers. Standard library and numpy only.

Alpaca is HTTP: each device member is a URL, read with GET and called or set with PUT::

    client = AlpacaClient('192.168.1.10', 11111, 'telescope', 0)
    client.put('Connected', Connected=True)
    print(client.get('Altitude'), client.get('Azimuth'))
    client.put('MoveAxis', Axis=0, Rate=1.5)

The connection is kept open between requests (HTTP/1.1 keep-alive) and Nagle's algorithm is off, so a request
costs one network round trip. A client can be used from several threads; requests are sent one at a time.

Errors reported by the device (ErrorNumber in the answer) and failed requests raise AlpacaError.

Camera images are fetched with the binary ImageBytes format (image_array()), or as JSON from devices that don't
offer it.

Protocol reference: ASCOM Alpaca API v1 (https://ascom-standards.org/api/) and the Alpaca ImageBytes specification.
"""

import http.client
import itertools
import json
import logging
import random
import socket
import struct
from threading import Lock
from time import time as system_time
from urllib.parse import urlencode

import numpy as np

DEFAULT_PORT = 11111
DISCOVERY_PORT = 32227

# Alpaca error numbers
NOT_IMPLEMENTED = 0x400
INVALID_VALUE = 0x401
VALUE_NOT_SET = 0x402
NOT_CONNECTED = 0x407
INVALID_WHILE_PARKED = 0x408
INVALID_WHILE_SLAVED = 0x409
INVALID_OPERATION = 0x40B
ACTION_NOT_IMPLEMENTED = 0x40C

# ImageBytes element types
_IMAGE_TYPES = {1: '<i2', 2: '<i4', 3: '<f8', 4: '<f4', 5: '<u8', 6: 'u1', 7: '<i8', 8: '<u2', 9: '<u4'}
_IMAGE_HEADER = struct.Struct('<iiIIiiiiiii')  # 44 bytes, see decode_imagebytes()

_transaction_ids = itertools.count(1)
_transaction_lock = Lock()


def _next_transaction():
    with _transaction_lock:
        return next(_transaction_ids)


class AlpacaError(RuntimeError):
    """A problem talking to an Alpaca device: an error reported by the device (number is its Alpaca error number),
    a request the server refused (status is the HTTP status, e.g. 400 for an unknown member or bad parameter), or a
    failed connection (both None)."""
    def __init__(self, message, number=None, status=None):
        super().__init__(message)
        self.number, self.status = number, status


def parse_identity(identity):
    """Split '[device@]host[:port]' into (device, host, port).

    device is the device number (int) or name (str), default 0. host defaults to localhost, port to 11111.
    """
    identity = str(identity).strip()
    device, _, server = identity.rpartition('@')
    host, _, port = server.rpartition(':') if ':' in server else (server, '', '')
    if host.startswith('[') and host.endswith(']'):  # [IPv6 address]
        host = host[1:-1]
    device = device.strip()
    if device == '':
        device = 0
    elif device.isdigit():
        device = int(device)
    try:
        port = int(port) if port else DEFAULT_PORT
    except ValueError:
        raise ValueError('Alpaca identity must be [device@]host[:port], got ' + identity) from None
    return device, host.strip() or 'localhost', port


def format_value(value):
    """Format a parameter value for an Alpaca request (booleans as true/false)."""
    if isinstance(value, bool) or isinstance(value, np.bool_):
        return 'true' if value else 'false'
    if isinstance(value, float):
        return repr(value)
    return str(value)


class _Connection:
    """PRIVATE: One kept-alive HTTP connection to an Alpaca server, used by one request at a time."""

    def __init__(self, host, port, timeout):
        self.host, self.port, self.timeout = host, port, timeout
        self._conn = None
        self._lock = Lock()

    def request(self, method, path, body=None, headers=None, timeout=None):
        """Send a request and read the answer. Returns (status, content type, body bytes)."""
        headers = dict(headers or {})
        if body is not None:
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
        with self._lock:
            for attempt in (0, 1):
                fresh = self._conn is None
                if fresh:
                    self._open()
                self._conn.timeout = timeout or self.timeout
                if self._conn.sock is not None:
                    self._conn.sock.settimeout(timeout or self.timeout)
                try:
                    self._conn.request(method, path, body=body, headers=headers)
                    response = self._conn.getresponse()
                    data = response.read()
                    if response.getheader('Connection', '').lower() == 'close':
                        self._close()
                    return response.status, response.getheader('Content-Type', ''), data
                except (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError,
                        http.client.CannotSendRequest) as err:
                    # A kept-alive connection the server has closed: try once more on a new one
                    self._close()
                    if fresh or attempt:
                        raise AlpacaError('Connection to {}:{} lost: {}'.format(self.host, self.port, err)) from None
                except (OSError, http.client.HTTPException) as err:
                    self._close()
                    raise AlpacaError('Request to {}:{} failed: {}'.format(self.host, self.port, err)) from None

    def _open(self):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conn.connect()
        except OSError as err:
            raise AlpacaError('Can not connect to Alpaca server {}:{}: {}'.format(self.host, self.port, err)) \
                from None
        conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._conn = conn

    def _close(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
        self._conn = None

    def close(self):
        with self._lock:
            self._close()


class AlpacaClient:
    """Client for one Alpaca device.

    Args:
        host (str): Alpaca server host name or address. Default 'localhost'.
        port (int): Alpaca server port. Default 11111.
        device_type (str): 'telescope', 'camera', ... (lower case, as in the URLs).
        device_number (int): The device number on the server. Default 0.
        timeout (float): Default timeout in seconds for a request.

    Attributes:
        round_trip (float): Seconds the latest request took.
    """

    def __init__(self, host='localhost', port=DEFAULT_PORT, device_type='telescope', device_number=0, timeout=5.0):
        self.host, self.port = host, int(port)
        self.device_type, self.device_number = str(device_type).lower(), int(device_number)
        self.timeout = float(timeout)
        self.client_id = random.randint(1, 2 ** 31 - 1)
        self.round_trip = None
        self._logger = logging.getLogger('openpogs.hardware.alpaca')
        self._connection = _Connection(self.host, self.port, self.timeout)
        self._image_connection = None  # Images on their own connection, so they don't hold up other requests

    def __repr__(self):
        return '<AlpacaClient {}:{} {}/{}>'.format(self.host, self.port, self.device_type, self.device_number)

    @property
    def base_path(self):
        return '/api/v1/{}/{}/'.format(self.device_type, self.device_number)

    def close(self):
        """Close the connections (they are opened again by the next request)."""
        self._connection.close()
        if self._image_connection is not None:
            self._image_connection.close()

    def get(self, member, timeout=None, **params):
        """Read a property or call a GET method. Returns its value."""
        query = self._common_params(params)
        return self._call('GET', member, self.base_path + member.lower() + '?' + urlencode(query), None, timeout)

    def put(self, member, timeout=None, **params):
        """Set a property or call a method. Parameter names are sent as given (Alpaca wants e.g. Axis, Rate).
        Returns the value, if the method has one."""
        body = urlencode(self._common_params(params))
        return self._call('PUT', member, self.base_path + member.lower(), body, timeout)

    def _common_params(self, params):
        query = {key: format_value(value) for key, value in params.items()}
        query['ClientID'] = str(self.client_id)
        query['ClientTransactionID'] = str(_next_transaction())
        return query

    def _call(self, method, member, path, body, timeout):
        t0 = system_time()
        status, _, data = self._connection.request(method, path, body, {'Accept': 'application/json'}, timeout)
        self.round_trip = system_time() - t0
        return self._value(member, status, data)

    def _value(self, member, status, data):
        if status != 200:
            text = data.decode('utf-8', 'replace').strip()[:300]
            raise AlpacaError('{} {}: HTTP {} {}'.format(self.device_type, member, status, text), status=status)
        try:
            answer = json.loads(data)
        except ValueError:
            raise AlpacaError('{} {}: answer is not JSON: {!r}'.format(self.device_type, member, data[:100])) \
                from None
        number = answer.get('ErrorNumber', 0)
        if number:
            raise AlpacaError('{} {}: {} (Alpaca error 0x{:X})'.format(
                self.device_type, member, answer.get('ErrorMessage', ''), number), number)
        return answer.get('Value')

    def image_array(self, timeout=None):
        """Get the latest camera image. Uses ImageBytes if the device offers it, otherwise JSON.

        Returns:
            numpy.ndarray: The image with rows along the first axis: shape (height, width), or (height, width,
            planes) for colour images. The data type is the one the device sent (e.g. uint16).
        """
        if self._image_connection is None:
            self._image_connection = _Connection(self.host, self.port, self.timeout)
        query = urlencode(self._common_params({}))
        t0 = system_time()
        status, content_type, data = self._image_connection.request(
            'GET', self.base_path + 'imagearray?' + query, None,
            {'Accept': 'application/imagebytes, application/json'}, timeout or max(self.timeout, 30))
        self.round_trip = system_time() - t0
        if status == 200 and content_type.split(';')[0].strip().lower() == 'application/imagebytes':
            return decode_imagebytes(data)
        value = self._value('ImageArray', status, data)
        image = np.asarray(value)
        if image.dtype.kind == 'f' and np.all(image == np.round(image)):
            image = image.astype(np.int64)
        if image.dtype.kind == 'i' and image.size and image.min() >= 0 and image.max() <= 65535:
            image = image.astype(np.uint16)
        return to_row_major(image)


def to_row_major(array):
    """Alpaca images are indexed [x][y] (or [x][y][plane]): swap the first two axes to [y][x]."""
    return np.ascontiguousarray(np.swapaxes(array, 0, 1))


def decode_imagebytes(data):
    """Decode an Alpaca ImageBytes message to an image with rows along the first axis (see AlpacaClient.image_array).

    The message is a 44-byte header (little-endian int32: metadata version, error number, client and server
    transaction ids, data start, image element type, transmission element type, rank, dimensions 1-3) followed by
    the elements of the [x][y] (or [x][y][plane]) array, the last index varying fastest. If the error number is not
    0, the data is the UTF-8 error message.
    """
    if len(data) < _IMAGE_HEADER.size:
        raise AlpacaError('ImageBytes message too short ({} bytes)'.format(len(data)))
    (version, error, _, _, start, _, element_type, rank, dim1, dim2, dim3) = _IMAGE_HEADER.unpack_from(data)
    if version != 1:
        raise AlpacaError('Unsupported ImageBytes metadata version {}'.format(version))
    if error:
        raise AlpacaError('ImageArray: {} (Alpaca error 0x{:X})'.format(
            data[start:].decode('utf-8', 'replace'), error), error)
    if element_type not in _IMAGE_TYPES:
        raise AlpacaError('Unsupported ImageBytes element type {}'.format(element_type))
    shape = (dim1, dim2) if rank == 2 else (dim1, dim2, dim3)
    if rank not in (2, 3):
        raise AlpacaError('Unsupported image rank {}'.format(rank))
    dtype = np.dtype(_IMAGE_TYPES[element_type])
    count = int(np.prod(shape))
    if len(data) - start < count * dtype.itemsize:
        raise AlpacaError('ImageBytes message has {} bytes of data, expected {}'.format(
            len(data) - start, count * dtype.itemsize))
    array = np.frombuffer(data, dtype, count, start).reshape(shape)
    return to_row_major(array.astype(dtype.newbyteorder('='), copy=False))


def encode_imagebytes(image, client_transaction=0, server_transaction=0, image_element_type=None):
    """Encode an image with rows along the first axis (shape (height, width) or (height, width, planes)) as an
    Alpaca ImageBytes message. The opposite of decode_imagebytes(), for Alpaca servers."""
    image = np.asarray(image)
    types = {np.dtype(v).newbyteorder('<'): k for k, v in _IMAGE_TYPES.items()}
    dtype = image.dtype.newbyteorder('<') if image.dtype.itemsize > 1 else image.dtype
    if dtype not in types:
        raise ValueError('Image type {} can not be sent as ImageBytes'.format(image.dtype))
    transmission = types[dtype]
    if image_element_type is None:
        image_element_type = 2 if image.dtype.kind in 'iub' else 3  # Int32 or Double, as ImageArray declares
    array = np.swapaxes(image, 0, 1)  # [x][y]
    dims = array.shape + (0,) * (3 - array.ndim)
    header = _IMAGE_HEADER.pack(1, 0, client_transaction & 0xFFFFFFFF, server_transaction & 0xFFFFFFFF,
                                _IMAGE_HEADER.size, image_element_type, transmission, array.ndim, *dims)
    return header + np.ascontiguousarray(array, dtype=dtype).tobytes()


def encode_imagebytes_error(number, message, client_transaction=0, server_transaction=0):
    """An ImageBytes message reporting an error."""
    header = _IMAGE_HEADER.pack(1, number, client_transaction & 0xFFFFFFFF, server_transaction & 0xFFFFFFFF,
                                _IMAGE_HEADER.size, 0, 0, 0, 0, 0, 0)
    return header + str(message).encode('utf-8')


def management(host='localhost', port=DEFAULT_PORT, path='v1/configureddevices', timeout=5.0):
    """Read the server's management API: 'apiversions', 'v1/description' or 'v1/configureddevices'.

    configureddevices returns a list of dicts with DeviceName, DeviceType, DeviceNumber and UniqueID.
    """
    connection = _Connection(host, int(port), timeout)
    try:
        status, _, data = connection.request('GET', '/management/' + path + '?' + urlencode(
            {'ClientID': 1, 'ClientTransactionID': _next_transaction()}), headers={'Accept': 'application/json'})
    finally:
        connection.close()
    if status != 200:
        raise AlpacaError('Management {} on {}:{}: HTTP {}'.format(path, host, port, status), status=status)
    try:
        answer = json.loads(data)
    except ValueError:
        raise AlpacaError('Management {} on {}:{}: answer is not JSON'.format(path, host, port)) from None
    return answer.get('Value')


def find_device(host, port, device_type, device, timeout=5.0):
    """Find a device on a server by number or name (case-insensitive). Returns (number, name).

    Raises AlpacaError (with the server's devices in the message) if it isn't there.
    """
    devices = management(host, port, 'v1/configureddevices', timeout) or []
    same_type = [d for d in devices if str(d.get('DeviceType', '')).lower() == device_type.lower()]
    for d in same_type:
        if (isinstance(device, int) and d.get('DeviceNumber') == device) or \
                (isinstance(device, str) and str(d.get('DeviceName', '')).strip().lower() == device.lower()):
            return int(d['DeviceNumber']), str(d.get('DeviceName', ''))
    raise AlpacaError('No {} {!r} on Alpaca server {}:{}. Devices there: {}'.format(
        device_type, device, host, port,
        ', '.join('{} {} {!r}'.format(d.get('DeviceType'), d.get('DeviceNumber'), d.get('DeviceName'))
                  for d in devices) or 'none'))


def discover(timeout=2.0, port=DISCOVERY_PORT, address='255.255.255.255'):
    """Find Alpaca servers on the local network (UDP broadcast to address). Returns a sorted list of (address,
    port)."""
    found = set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.2)
        sock.sendto(b'alpacadiscovery1', (address, port))
        end = system_time() + timeout
        while system_time() < end:
            try:
                data, (address, _) = sock.recvfrom(1024)
            except socket.timeout:
                continue
            try:
                found.add((address, int(json.loads(data)['AlpacaPort'])))
            except (ValueError, KeyError, TypeError):
                pass
    return sorted(found)
