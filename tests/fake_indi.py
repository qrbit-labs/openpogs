"""A small fake INDI server with a mount and a camera, for tests that don't need INDI installed.

FakeIndiServer listens on a free local port and speaks enough of the INDI protocol for pypogs' INDI drivers:

- FakeMount: a mount whose TELESCOPE_TRACK_RATE sets signed *axis* rates in arcsec/s (TRACK_RATE_RA = azimuth,
  TRACK_RATE_DE = altitude), like the modified Celestron driver. Like INDI's base class, it refuses (with only an
  error message) to reverse a rate while tracking, if refuse_reversal is True. It reports MOUNT_AXES, or
  EQUATORIAL_EOD_COORD with GEOGRAPHIC_COORD if position='equatorial' (an alt-az mount) or 'hadec' (an equatorial
  mount: axes are declination and hour angle).
- FakeCamera: a CCD that takes exposures (one at a time, or back to back in fast mode) and sends FITS images with
  DATE-OBS and EXPTIME, with a bright spot at a known position.
"""

import base64
import io
import socket
from datetime import datetime, timezone
from threading import Thread, Lock, Event
from time import time, sleep
from xml.etree.ElementTree import XMLPullParser
from xml.sax.saxutils import quoteattr, escape

import numpy as np


def _timestamp():
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec='milliseconds')


class Prop:
    def __init__(self, type_, name, elements, perm='rw', rule='OneOfMany', limits=None, state='Idle'):
        self.type, self.name, self.perm, self.rule, self.state = type_, name, perm, rule, state
        self.values = dict(elements)
        self.limits = limits or {}
        self.formats = {}


class FakeDevice:
    def __init__(self, name):
        self.name = name
        self.props = {}
        self.server = None
        self.received = []  # (property, values) of every new*Vector, for checking what the client sent

    def add(self, prop):
        self.props[prop.name] = prop

    def define_xml(self, prop):
        one = {'Number': 'defNumber', 'Switch': 'defSwitch', 'Text': 'defText', 'Light': 'defLight',
               'BLOB': 'defBLOB'}[prop.type]
        parts = []
        for key, value in prop.values.items():
            attrs = ' name={}'.format(quoteattr(key))
            if prop.type == 'Number':
                low, high, step = prop.limits.get(key, (-1e9, 1e9, 0))
                attrs += ' format="%g" min="{}" max="{}" step="{}"'.format(low, high, step)
            text = '' if prop.type == 'BLOB' else escape(str(value))
            parts.append('<{0}{1}>{2}</{0}>'.format(one, attrs, text))
        rule = ' rule="{}"'.format(prop.rule) if prop.type == 'Switch' else ''
        return '<def{0}Vector device={1} name={2} state="{3}" perm="{4}"{5} timestamp="{6}">{7}</def{0}Vector>'.format(
            prop.type, quoteattr(self.name), quoteattr(prop.name), prop.state, prop.perm, rule, _timestamp(),
            ''.join(parts))

    def set(self, name, values=None, state=None):
        """Change a property and send it to the clients."""
        prop = self.props[name]
        if values:
            prop.values.update(values)
        if state:
            prop.state = state
        one = {'Number': 'oneNumber', 'Switch': 'oneSwitch', 'Text': 'oneText', 'Light': 'oneLight',
               'BLOB': 'oneBLOB'}[prop.type]
        parts = []
        for key, value in prop.values.items():
            if prop.type == 'BLOB':
                if not value:
                    continue
                data = base64.b64encode(value).decode('ascii')
                parts.append('<oneBLOB name={} size="{}" format={}>{}</oneBLOB>'.format(
                    quoteattr(key), len(value), quoteattr(prop.formats.get(key, '.fits')), data))
            else:
                parts.append('<{0} name={1}>{2}</{0}>'.format(one, quoteattr(key), escape(str(value))))
        self.server.broadcast('<set{0}Vector device={1} name={2} state="{3}" timestamp="{4}">{5}</set{0}Vector>'.format(
            prop.type, quoteattr(self.name), quoteattr(name), prop.state, _timestamp(), ''.join(parts)),
            blob=prop.type == 'BLOB')

    def message(self, text):
        self.server.broadcast('<message device={} timestamp="{}" message={}/>'.format(
            quoteattr(self.name), _timestamp(), quoteattr(text)))

    def handle_new(self, name, values):
        """Apply a new*Vector from a client. Subclasses override for behaviour."""
        prop = self.props[name]
        if prop.type == 'Switch' and prop.rule == 'OneOfMany':
            for key in prop.values:
                prop.values[key] = 'Off'
        prop.values.update(values)
        self.set(name, state='Ok')


def _connection():
    return Prop('Switch', 'CONNECTION', {'CONNECT': 'Off', 'DISCONNECT': 'On'})


class FakeMount(FakeDevice):
    def __init__(self, name='Fake Mount', position='axes', refuse_reversal=True, poll_period=0.1):
        super().__init__(name)
        self.position = position
        self.refuse_reversal = refuse_reversal
        self.refuse_zero = False  # Also refuse to go through zero while tracking
        self.poll_period = poll_period
        self.lat, self.lon = 37.98, 23.73
        self.axes = np.array([45.0, 120.0])  # (alt, az) degrees
        self.rates = np.zeros(2)  # (alt, az) arcsec/s, as set
        self.last_time = time()
        self.lock = Lock()
        self.history = [(self.last_time, 45.0, 120.0, 0.0, 0.0)]  # (time, alt, az, alt rate, az rate deg/s)
        self.add(_connection())
        self.add(Prop('Switch', 'TELESCOPE_PARK', {'PARK': 'On', 'UNPARK': 'Off'}))
        self.add(Prop('Switch', 'TELESCOPE_TRACK_STATE', {'TRACK_ON': 'Off', 'TRACK_OFF': 'On'}))
        self.add(Prop('Switch', 'TELESCOPE_TRACK_MODE', {'TRACK_SIDEREAL': 'On', 'TRACK_CUSTOM': 'Off'}))
        self.add(Prop('Number', 'TELESCOPE_TRACK_RATE', {'TRACK_RATE_RA': 0.0, 'TRACK_RATE_DE': 0.0},
                      limits={'TRACK_RATE_RA': (-16384, 16384, 0), 'TRACK_RATE_DE': (-16384, 16384, 0)}))
        if position == 'axes':
            self.add(Prop('Number', 'MOUNT_AXES', {'PRIMARY': 120.0, 'SECONDARY': 45.0}, perm='ro'))
        else:
            self.add(Prop('Number', 'EQUATORIAL_EOD_COORD', {'RA': 0.0, 'DEC': 0.0}))
            self.add(Prop('Number', 'GEOGRAPHIC_COORD', {'LAT': self.lat, 'LONG': self.lon, 'ELEV': 100.0}))
        self._stop = Event()
        Thread(target=self._run, daemon=True).start()

    @property
    def tracking(self):
        return self.props['TELESCOPE_TRACK_STATE'].values['TRACK_ON'] == 'On'

    def _advance(self):
        with self.lock:
            now = time()
            if self.tracking:
                self.axes += self.rates / 3600 * (now - self.last_time)
            self.last_time = now

    def _record(self):
        """Note a change of motion (call after _advance), for axes_at()."""
        with self.lock:
            moving = self.rates / 3600 if self.tracking else np.zeros(2)
            self.history = (self.history + [(self.last_time, *self.axes, *moving)])[-5000:]

    def set_axes(self, alt, az):
        """Put the axes somewhere (for setting up tests). The reported position changes at once, as a real driver's
        property definition has the current position."""
        with self.lock:
            self.axes[:] = (alt, az)
            self.last_time = time()
        self._record()
        if self.position == 'axes':
            self.props['MOUNT_AXES'].values.update({'PRIMARY': float(az % 360), 'SECONDARY': float(alt)})
        else:
            self.props['EQUATORIAL_EOD_COORD'].values.update(dict(zip(('RA', 'DEC'), self.radec())))

    def axes_at(self, times):
        """Exact (alt, az) in degrees, shape (N, 2), at times (array of time.time() values) since the last
        set_axes()."""
        times = np.atleast_1d(np.asarray(times, dtype=float))
        with self.lock:
            seg = np.array(self.history)
        i = np.clip(np.searchsorted(seg[:, 0], times, side='right') - 1, 0, None)
        return seg[i, 1:3] + seg[i, 3:5] * (times - seg[i, 0])[:, None]

    def _run(self):
        while not self._stop.wait(self.poll_period):
            if self.server is None:
                continue
            self._advance()
            if self.position == 'axes':
                self.set('MOUNT_AXES', {'PRIMARY': float(self.axes[1] % 360), 'SECONDARY': float(self.axes[0])}, 'Ok')
            else:
                self.set('EQUATORIAL_EOD_COORD', dict(zip(('RA', 'DEC'), self.radec())), 'Ok')

    def radec(self):
        """RA (hours) / Dec of date for the current axes (an alt-az mount at lat/lon), using skyfield's GAST."""
        from openpogs.sim.sky import skyfield_time
        if self.position == 'hadec':
            return float((skyfield_time(time()).gast + (self.lon - self.axes[1]) / 15) % 24), float(self.axes[0])
        alt, az = np.deg2rad(self.axes)
        lat = np.deg2rad(self.lat)
        dec = np.arcsin(np.sin(alt) * np.sin(lat) + np.cos(alt) * np.cos(lat) * np.cos(az))
        ha = np.arctan2(-np.sin(az) * np.cos(alt), np.sin(alt) * np.cos(lat) - np.cos(alt) * np.sin(lat) * np.cos(az))
        gast = skyfield_time(time()).gast
        ra = (gast + self.lon / 15 - np.rad2deg(ha) / 15) % 24
        return float(ra), float(np.rad2deg(dec))

    def handle_new(self, name, values):
        self.received.append((name, dict(values)))
        if name == 'TELESCOPE_TRACK_RATE':
            new = np.array([values.get('TRACK_RATE_DE', 0.0), values.get('TRACK_RATE_RA', 0.0)])
            old = np.array([self.props[name].values['TRACK_RATE_DE'], self.props[name].values['TRACK_RATE_RA']])
            if self.tracking and (self.refuse_reversal and np.any(np.sign(new) * np.sign(old) < 0)
                                  or self.refuse_zero and np.any((new == 0) & (old != 0))):
                self.message('[ERROR] Cannot reverse tracking while tracking is engaged. '
                             'Disengage tracking then try again.')
                return
            self._advance()
            with self.lock:
                self.rates = new
            self._record()
            self.props[name].values.update(values)
            self.set(name, state='Ok')
        elif name == 'TELESCOPE_TRACK_STATE':
            if all(self.props[name].values[key] == value for key, value in values.items()):
                return  # As seen with INDI 2.2.6's OnStep driver: no answer if nothing changes
            self._advance()
            super().handle_new(name, values)
            self._record()
            self.set(name, state='Busy' if self.tracking else 'Idle')
        else:
            super().handle_new(name, values)


class FakeCamera(FakeDevice):
    """A CCD. Each image has background 100 and a bright spot (peak ~1000) at spot_xy (column, row)."""

    def __init__(self, name='Fake CCD', size=(640, 480), fast=True, roworder='TOP-DOWN', bayer=None, planes=1,
                 date_obs=True, readout_time=0.005, upload_time=None, capture_formats=None):
        super().__init__(name)
        self.size = size
        self.roworder, self.bayer, self.planes, self.date_obs = roworder, bayer, planes, date_obs
        self.readout_time = readout_time
        # If set (seconds), fast exposure is refused after the first frame when the exposure is shorter, as INDI's
        # CCD base class does ("Rapid exposure not possible since upload time is ..."), e.g. with ZWO cameras
        self.upload_time = upload_time
        self.spot_xy = (size[0] / 2 + 40.5, size[1] / 2 - 20.5)
        self.exposures = []  # (start posix, exposure s) of every exposure taken
        self.fail_next = 0  # Number of next exposures to fail with Alert
        self.lose_next = 0  # Number of next exposures that never end: stay Busy, no image (seen with a ZWO ASI662MC)
        self.late_image = False  # Send an image after an abort, just before the Alert: it was still on its way
        self._busy = Lock()
        self._abort = Event()
        self.add(_connection())
        self.add(Prop('Number', 'CCD_EXPOSURE', {'CCD_EXPOSURE_VALUE': 0.0},
                      limits={'CCD_EXPOSURE_VALUE': (0.001, 3600, 0)}))
        self.add(Prop('Switch', 'CCD_ABORT_EXPOSURE', {'ABORT': 'Off'}, rule='AtMostOne'))
        self.add(Prop('Number', 'CCD_FRAME', {'X': 0.0, 'Y': 0.0, 'WIDTH': float(size[0]), 'HEIGHT': float(size[1])}))
        self.add(Prop('Number', 'CCD_BINNING', {'HOR_BIN': 1.0, 'VER_BIN': 1.0},
                      limits={'HOR_BIN': (1, 4, 1), 'VER_BIN': (1, 4, 1)}))
        self.add(Prop('Number', 'CCD_INFO', {'CCD_MAX_X': float(size[0]), 'CCD_MAX_Y': float(size[1]),
                                             'CCD_PIXEL_SIZE': 3.75, 'CCD_BITSPERPIXEL': 16.0}, perm='ro'))
        self.add(Prop('Number', 'CCD_GAIN', {'GAIN': 50.0}, limits={'GAIN': (0, 300, 1)}))
        self.add(Prop('Switch', 'UPLOAD_MODE', {'UPLOAD_CLIENT': 'Off', 'UPLOAD_LOCAL': 'On', 'UPLOAD_BOTH': 'Off'}))
        self.add(Prop('Switch', 'CCD_TRANSFER_FORMAT', {'FORMAT_FITS': 'On', 'FORMAT_NATIVE': 'Off'}))
        if capture_formats:  # e.g. ('ASI_IMG_RAW8', 'ASI_IMG_RAW16'), the first one selected
            self.add(Prop('Switch', 'CCD_CAPTURE_FORMAT',
                          {f: 'On' if i == 0 else 'Off' for i, f in enumerate(capture_formats)}))
        if fast:
            self.add(Prop('Switch', 'CCD_FAST_TOGGLE', {'INDI_ENABLED': 'Off', 'INDI_DISABLED': 'On'}))
            self.add(Prop('Number', 'CCD_FAST_COUNT', {'FRAMES': 1.0}, limits={'FRAMES': (0, 1e6, 1)}))
        self.add(Prop('BLOB', 'CCD1', {'CCD1': b''}, perm='ro'))

    def image(self):
        frame = self.props['CCD_FRAME'].values
        b = int(self.props['CCD_BINNING'].values['HOR_BIN'])
        w, h = int(frame['WIDTH']) // b, int(frame['HEIGHT']) // b
        rows, cols = np.mgrid[:h, :w] + 0.5
        x = (self.spot_xy[0] - frame['X']) / b
        y = (self.spot_xy[1] - frame['Y']) / b
        data = 100 + 1000 * np.exp(-((cols - x) ** 2 + (rows - y) ** 2) / (2 * 1.5 ** 2))
        return data.astype(np.uint16)

    def fits(self, start, exposure):
        from astropy.io import fits
        data = self.image()
        header = fits.Header()
        if self.date_obs:
            header['DATE-OBS'] = datetime.fromtimestamp(start, timezone.utc).replace(tzinfo=None).isoformat(
                timespec='milliseconds')
        header['EXPTIME'] = exposure
        header['ROWORDER'] = self.roworder
        if self.roworder == 'BOTTOM-UP':
            data = data[::-1]
        if self.bayer:
            header['BAYERPAT'] = self.bayer
        if self.planes == 3:
            data = np.stack([data // 3] * 3)
        buffer = io.BytesIO()
        fits.PrimaryHDU(data=data, header=header).writeto(buffer)
        return buffer.getvalue()

    def _expose(self, exposure):
        """Take exposures (one, or FRAMES in fast mode) in a thread."""
        with self._busy:
            self._abort.clear()
            fast = 'CCD_FAST_TOGGLE' in self.props and self.props['CCD_FAST_TOGGLE'].values['INDI_ENABLED'] == 'On'
            count = int(self.props['CCD_FAST_COUNT'].values['FRAMES']) if fast else 1
            for _ in range(max(1, count)):
                start = time()
                self.set('CCD_EXPOSURE', {'CCD_EXPOSURE_VALUE': exposure}, 'Busy')
                if self._abort.wait(exposure):
                    if self.late_image:
                        sleep(0.05)
                        self.props['CCD1'].values['CCD1'] = self.fits(start, exposure)
                        self.props['CCD1'].formats['CCD1'] = '.fits'
                        self.set('CCD1', state='Ok')
                    self.set('CCD_EXPOSURE', {'CCD_EXPOSURE_VALUE': 0.0}, 'Alert')
                    return
                if self.lose_next:
                    self.lose_next -= 1
                    return  # Stays Busy, no image, no error
                if self.fail_next:
                    self.fail_next -= 1
                    self.set('CCD_EXPOSURE', {'CCD_EXPOSURE_VALUE': 0.0}, 'Alert')
                    return
                sleep(self.readout_time)
                self.exposures.append((start, exposure))
                self.props['CCD1'].values['CCD1'] = self.fits(start, exposure)
                self.props['CCD1'].formats['CCD1'] = '.fits'
                self.set('CCD1', state='Ok')
                if fast:
                    self.props['CCD_FAST_COUNT'].values['FRAMES'] -= 1
                    self.set('CCD_FAST_COUNT', state='Ok')
                self.set('CCD_EXPOSURE', {'CCD_EXPOSURE_VALUE': 0.0}, 'Ok')
                if fast and self.upload_time is not None and exposure < self.upload_time and count > 1:
                    self.message('[ERROR] Rapid exposure not possible since upload time is {:.2f} seconds while '
                                 'exposure time is {:.2f} seconds.'.format(self.upload_time, exposure))
                    self.set('CCD_EXPOSURE', {'CCD_EXPOSURE_VALUE': 0.0}, 'Alert')
                    self.props['CCD_FAST_COUNT'].values['FRAMES'] = 1.0
                    self.set('CCD_FAST_COUNT', state='Idle')
                    return

    def handle_new(self, name, values):
        self.received.append((name, dict(values)))
        if name == 'CCD_EXPOSURE':
            Thread(target=self._expose, args=(float(values['CCD_EXPOSURE_VALUE']),), daemon=True).start()
        elif name == 'CCD_ABORT_EXPOSURE':
            self._abort.set()
            self.set(name, {'ABORT': 'Off'}, 'Ok')
        elif name == 'CCD_FRAME':
            new = dict(self.props[name].values, **values)
            if new['X'] + new['WIDTH'] > self.size[0] or new['Y'] + new['HEIGHT'] > self.size[1]:
                self.message('[ERROR] Invalid frame requested')
                self.set(name, state='Alert')
                return
            super().handle_new(name, values)
        else:
            super().handle_new(name, values)


class FakeIndiServer:
    """Serves FakeDevices on 127.0.0.1 at a free port (self.port)."""

    def __init__(self, *devices):
        self.devices = {d.name: d for d in devices}
        for d in devices:
            d.server = self
        self._listener = socket.socket()
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(('127.0.0.1', 0))
        self._listener.listen()
        self.port = self._listener.getsockname()[1]
        self._clients = []  # (socket, wants_blobs dict device -> bool)
        self._lock = Lock()
        self._closed = False
        Thread(target=self._accept, daemon=True).start()

    def close(self):
        self._closed = True
        try:
            self._listener.shutdown(socket.SHUT_RDWR)  # Wakes up the accept() thread
        except OSError:
            pass
        self._listener.close()
        with self._lock:
            for sock, _ in self._clients:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                sock.close()
            self._clients = []
        for d in self.devices.values():
            if hasattr(d, '_stop'):
                d._stop.set()

    def broadcast(self, xml, blob=False):
        with self._lock:
            for sock, blobs in list(self._clients):
                if blob and not blobs.get('*'):
                    continue
                try:
                    sock.sendall(xml.encode('utf-8'))
                except OSError:
                    pass

    def _accept(self):
        while not self._closed:
            try:
                sock, _ = self._listener.accept()
            except OSError:
                return
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            entry = (sock, {})
            with self._lock:
                self._clients.append(entry)
            Thread(target=self._serve, args=entry, daemon=True).start()

    def _serve(self, sock, blobs):
        parser = XMLPullParser(events=('start', 'end'))
        parser.feed('<stream>')
        depth = 0
        try:
            while True:
                data = sock.recv(65536)
                if not data:
                    return
                parser.feed(data)
                for event, element in parser.read_events():
                    depth += 1 if event == 'start' else -1
                    if event == 'end' and depth == 1:
                        self._handle(sock, blobs, element)
        except OSError:
            return

    def _handle(self, sock, blobs, element):
        tag = element.tag
        if tag == 'getProperties':
            for device in self.devices.values():
                for prop in device.props.values():
                    sock.sendall(device.define_xml(prop).encode('utf-8'))
        elif tag == 'enableBLOB':
            blobs['*'] = (element.text or '').strip() in ('Also', 'Only')
        elif tag.startswith('new') and tag.endswith('Vector'):
            device = self.devices.get(element.get('device'))
            if device is None:
                return
            values = {}
            for child in element:
                text = (child.text or '').strip()
                values[child.get('name')] = float(text) if tag == 'newNumberVector' else text
            device.handle_new(element.get('name'), values)
