"""Celestron NexStar mount driver
================================

Model 'celestron': Celestron, Orion and SkyWatcher mounts through the hand controller, using the NexStar serial
protocol. Requires pyserial. Tested with Celestron model CPC800.

License:
    Copyright 2019 the European Space Agency

    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at

        https://www.apache.org/licenses/LICENSE-2.0

    Unless required by applicable law or agreed to in writing, software
    distributed under the License is distributed on an "AS IS" BASIS,
    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
    See the License for the specific language governing permissions and
    limitations under the License.
"""

# Standard imports:
from threading import Thread, Lock

# External imports:
import serial

# Internal imports:
from .base import Mount

# The variable-rate command takes the rate in units of 1/4 arcsec per second as a 16-bit number
_RATE_UNITS_PER_DEGREE = 3600 * 4
_MAX_RATE_UNITS = 0xFFFF


class CelestronMount(Mount, model='celestron'):
    """Celestron NexStar and Orion/SkyWatcher SynScan (all the same) hand controller communication over serial.

    The identity can either be a string with the serial port (e.g. 'COM3' on Windows or '/dev/ttyUSB0' on Linux) or an
    int with the index in the list of available ports to use (e.g. identity=0 if only one serial device is connected).

    Sidereal tracking is switched off when initialising. Positions are read from the mount's encoders ('z' command)
    and rates are commanded with the variable-rate passthrough command, whose limit is 65535/4 arcsec/s (about
    4.55 degrees/s).

    See the Mount class for the common interface.
    """
    _driver_properties = ('zero_altitude',)
    _rate_limit = (_MAX_RATE_UNITS / _RATE_UNITS_PER_DEGREE,) * 2

    def __init__(self, *args, **kwargs):
        self._alt_zero = 0  # Amount to subtract from alt.
        self._cel_serial_port = None
        self._cel_lock = Lock()  # One command/response exchange at a time
        super().__init__(*args, **kwargs)

    @property
    def zero_altitude(self):
        """float: Get or set the zero altitude angle (degrees). Default 0.

        Normally the mount is initialised with the telescope level. In this case zero_altitude is 0. However, if the
        mount is e.g. initialised with the telescope pointing straight up, zero_altitude must be set to +90.
        """
        return self._alt_zero
    @zero_altitude.setter
    def zero_altitude(self, angle):
        self._alt_zero = float(angle)
        self._log_debug('Alt zero set to: ' + str(self._alt_zero))

    @staticmethod
    def list_available_ports():
        """List the available serial port names and descriptions.

        Returns:
            list of tuple: (device, description) for each available serial port (see serial.tools.list_ports).
        """
        import serial.tools.list_ports as ports
        port_list = ports.comports()
        return [(x.device, x.description) for x in port_list] if len(port_list) > 0 else []

    @classmethod
    def find_devices(cls, server=''):
        """list of str: The serial ports of this computer. They are not opened, so any device can be behind them. Linux
        also lists built-in ports that don't exist, without a description: those are left out."""
        return sorted(port for port, description in cls.list_available_ports() if description != 'n/a')

    def _check_identity(self, identity):
        assert isinstance(identity, (str, int)), 'Identity must be a string or an int'
        if isinstance(identity, int):
            self._log_debug('Got int instance, finding open ports')
            ports = self.list_available_ports()
            self._log_debug('Found ports: ' + str(ports))
            try:
                identity = ports[identity][0]
            except IndexError:
                raise AssertionError('No serial port for index: ' + str(identity)) from None
        self._log_debug('Try to open ' + identity + ' and check model')
        try:
            with serial.Serial(identity, 9600, parity=serial.PARITY_NONE, stopbits=serial.STOPBITS_ONE,
                               timeout=3.5, write_timeout=3.5) as ser:
                ser.write(b'm')
                ser.flush()
                r = ser.read(2)
                self._log_debug('Got response: ' + str(r))
                assert len(r) == 2 and r[1] == ord('#'), 'Did not get the expected response from the device'
        except serial.SerialException:
            self._log_debug('Failed to open port', exc_info=True)
            raise AssertionError('Failed to open the serial port named: ' + str(identity)) from None
        return identity

    def _connect(self):
        try:
            self._cel_serial_port = serial.Serial(self.identity, 9600, parity=serial.PARITY_NONE,
                                                  stopbits=serial.STOPBITS_ONE, timeout=3.5, write_timeout=3.5)
        except serial.SerialException:
            self._log_debug('Failed to open', exc_info=True)
            raise RuntimeError('Failed to connect to the mount during initialisation') from None
        try:
            self._log_debug('Sending model check')
            r = self._cel_exchange(lambda: (self._cel_send_text_command('m'), self._cel_serial_port.read(2))[1])
            self._log_debug('Got response: ' + str(r))
            assert len(r) == 2 and r[1] == ord('#'), 'Did not get the expected response during initialisation'
            self._log_debug('Ensure sidereal tracking is off.')
            self._cel_tracking_off()
        except BaseException:
            self._cel_serial_port.close()
            self._cel_serial_port = None
            raise

    def _disconnect(self):
        self._log_debug('Closing and deleting serial port')
        self._cel_serial_port.close()
        self._cel_serial_port = None

    def _get_alt_az(self):
        def _get_alt_az():
            self._cel_send_text_command('z')  # Get precise AZM-ALT
            # The command returns ASCII encoded text of HEX values!
            res = self._cel_read_to_eol().decode('ASCII')
            r2 = res.split(',')
            return int(r2[1], 16), int(r2[0], 16)
        alt_raw, azi_raw = self._cel_exchange(_get_alt_az)
        alt = float(alt_raw) / 2**32 * 360 + self._alt_zero
        azi = float(azi_raw) / 2**32 * 360
        self._log_debug('Mount returned: alt=' + str(alt_raw) + ' azi=' + str(azi_raw))
        return (alt, azi)

    def _set_rate_alt_az(self, alt, azi):
        def _set_rate_alt_az():
            # Device 17 is the altitude motor, 16 the azimuth motor; message 6 is positive, 7 negative rate
            for device, rate_deg in ((17, alt), (16, azi)):
                rate = int(round(rate_deg * _RATE_UNITS_PER_DEGREE))
                direction = 6 if rate >= 0 else 7
                rate = min(abs(rate), _MAX_RATE_UNITS)
                self._cel_send_bytes_command([ord('P'), 3, device, direction, rate >> 8 & 0xFF, rate & 0xFF, 0, 0])
                assert self._cel_check_ack(), 'Mount did not acknowledge!'
        self._cel_exchange(_set_rate_alt_az)

    def _move_to_alt_az(self, alt, azi):
        # TODO check alt zero correct
        altRaw = int(self.degrees_to_0_360(alt - self._alt_zero) / 360 * 2**32) & 0xFFFFFF00
        aziRaw = int(self.degrees_to_0_360(azi) / 360 * 2**32) & 0xFFFFFF00
        command = 'b' + '{0:08X}'.format(aziRaw) + ',' + '{0:08X}'.format(altRaw)
        def _move_to_alt_az():
            self._cel_send_text_command(command)
            assert self._cel_check_ack(), 'Mount did not acknowledge'
        self._cel_exchange(_move_to_alt_az)

    def _is_slewing(self):
        def _is_moving_to():
            self._cel_send_text_command('L')
            return self._cel_read_to_eol()
        ret = self._cel_exchange(_is_moving_to)
        self._log_debug('Mount returned: ' + str(ret))
        return not ret == b'0'

    def _cel_tracking_off(self):
        """PRIVATE: Disable sidereal tracking on celestron mount."""
        def _set_tracking_off():
            self._cel_send_bytes_command([ord('T'), 0])
            assert self._cel_check_ack(), 'Mount did not acknowledge!'
        self._cel_exchange(_set_tracking_off)

    def _cel_exchange(self, func):
        """PRIVATE: Run one command/response exchange with the mount and return its result.

        The exchange runs in its own thread (as in pypogs) so that a KeyboardInterrupt in the caller can not leave a
        half-read response on the serial line, and under a lock so that exchanges from different threads (control
        loop, GUI) do not interleave. Failures are raised in the caller as AssertionError (as in pypogs, where the
        alignment routine catches it), chained to the original exception.
        """
        result = [None, None]
        def _run():
            try:
                with self._cel_lock:
                    result[0] = func()
            except BaseException as err:
                result[1] = err
        t = Thread(target=_run)
        t.start()
        t.join()
        if result[1] is not None:
            raise AssertionError('Failed communicating with mount') from result[1]
        return result[0]

    def _cel_send_text_command(self, command):
        """PRIVATE: Encode and send str to mount."""
        self._cel_serial_port.write(command.encode('ASCII'))
        self._cel_serial_port.flush()  # Push out data

    def _cel_send_bytes_command(self, command):
        """PRIVATE: Send bytes to mount."""
        self._cel_serial_port.write(bytes(command))
        self._cel_serial_port.flush()  # Push out data

    def _cel_check_ack(self):
        """PRIVATE: Read one byte and check that it is the ack #."""
        b = self._cel_serial_port.read()
        return int.from_bytes(b, 'big') == ord('#')

    def _cel_read_to_eol(self):
        """PRIVATE: Read response to the EOL # character. Return bytes."""
        response = b''
        while True:
            r = self._cel_serial_port.read()
            if r == b'':  # If we didn't get anything/timeout
                raise RuntimeError('No response from mount!')
            elif int.from_bytes(r, 'big') == ord('#'):
                self._log_debug('Read from mount: ' + str(response))
                return response
            else:
                response += r
