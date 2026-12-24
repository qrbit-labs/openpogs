"""Common device interfaces
==========================

:class:`Mount` and :class:`Camera` define what the rest of pypogs (the control loop, tracking threads, alignment and
GUI) can use from a device. Each hardware backend is a subclass that implements a small set of private methods, and
registers itself under a *model* name::

    class MyMount(Mount, model='mymount'):
        def _check_identity(self, identity): ...
        def _connect(self): ...
        def _disconnect(self): ...
        def _get_alt_az(self): ...
        def _set_rate_alt_az(self, alt, azi): ...

Creating the base class with a model name returns an instance of the registered subclass, so devices are created
the same way whatever their backend::

    mount = openpogs.Mount(model='celestron', identity='/dev/ttyUSB0')
    camera = openpogs.Camera(model='ptgrey', identity='18285284')

The base classes hold everything that does not depend on the hardware: names, logging, settings such as rate and
position limits, the slew controller, image flips and rotation, event callbacks and image caching.

See ARCHITECTURE.md for the design.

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
from abc import ABC, abstractmethod
from pathlib import Path
import logging
from time import sleep, time as timestamp
from threading import Thread, Event

# External imports:
import numpy as np


def _get_logger(name, debug_folder):
    """PRIVATE: Get the named logger, adding console (INFO) and file (DEBUG) handlers the first time."""
    logger = logging.getLogger(name)
    if not logger.hasHandlers():
        logger.setLevel(logging.DEBUG)
        ch = logging.StreamHandler()
        ch.setLevel(logging.INFO)
        fh = logging.FileHandler(debug_folder / 'openpogs.txt')
        fh.setLevel(logging.DEBUG)
        formatter = logging.Formatter('%(asctime)s:%(name)s-%(levelname)s: %(message)s')
        fh.setFormatter(formatter)
        ch.setFormatter(formatter)
        logger.addHandler(fh)
        logger.addHandler(ch)
    return logger


class _Device(ABC):
    """PRIVATE: Behaviour shared by all device types: driver registry, name, identity, logging and lifecycle.

    Subclasses for a device type (Mount, Camera) define ``_drivers = {}``, ``_logger_name`` and ``_default_name``.
    Driver subclasses pass ``model='name'`` in the class statement to register themselves.
    """
    _drivers = None
    _logger_name = 'openpogs.hardware'
    _default_name = 'UnnamedDevice'
    model = None
    """str: The model name of this driver (read only). Determines the hardware interface used."""

    def __init_subclass__(cls, model=None, **kwargs):
        super().__init_subclass__(**kwargs)
        if model is not None:
            model = model.lower()
            assert model not in cls._drivers, 'Model already registered: ' + model
            cls.model = model
            cls._drivers[model] = cls

    def __new__(cls, model=None, *args, **kwargs):
        if cls._drivers is not None and cls.model is None:
            # Created through the device type (e.g. Mount(model='celestron')): pick the driver class
            cls = cls.get_driver(model)
        return super().__new__(cls)

    @classmethod
    def get_driver(cls, model):
        """Get the driver class registered for a model name.

        Args:
            model (str): The model name, e.g. 'celestron'.

        Returns:
            type: The driver class.
        """
        if model is None:
            raise ValueError('A model must be given. Supported: ' + str(cls.supported_models()))
        try:
            return cls._drivers[str(model).lower()]
        except KeyError:
            raise ValueError('Model type not recognised: ' + str(model) + '. Supported: '
                             + str(cls.supported_models())) from None

    @classmethod
    def supported_models(cls):
        """tuple of str: The model names that can be used for this device type."""
        return tuple(cls._drivers)

    @classmethod
    def find_devices(cls, server=''):
        """Find devices that can be used with this driver, e.g. ``Mount.get_driver('indi').find_devices()``. Only asks
        for their names: nothing is connected, moved or changed. Can take a few seconds.

        Args:
            server (str): Where to look, as 'host' or 'host:port', for drivers that use a server. Default is the usual
                place.

        Returns:
            list of str: The identities that were found. Empty if there are none, or if this driver can't search.

        Raises:
            AssertionError: If it wasn't possible to search, saying why.
        """
        return []

    def __init__(self, model=None, identity=None, name=None, auto_init=True, debug_folder=None):
        """Create the device. See the class documentation."""
        # Logger setup
        self._debug_folder = None
        if debug_folder is None:
            self.debug_folder = Path(__file__).parent.parent / 'debug'
        else:
            self.debug_folder = debug_folder
        self._logger = _get_logger(self._logger_name, self.debug_folder)
        self._name = self._default_name
        self._identity = None
        self._is_init = False
        self._log_debug('Creating instance. Constructor input: Model:' + str(model) + ' ID:' + str(identity)
                        + ' Name:' + str(name) + ' AutoInit:' + str(auto_init))
        if model is not None and str(model).lower() != self.model:
            raise ValueError('Model ' + str(model) + ' does not match driver ' + str(self.model))
        if name is not None:
            self.name = name
        if identity is not None:
            self.identity = identity
        if auto_init and identity is not None:
            self._log_debug('Trying to auto-initialise')
            self.initialize()
        # Try to get Python to clean up the object properly
        import atexit, weakref
        atexit.register(weakref.ref(self.__del__))
        self._log_info('Instance created with model: ' + str(self.model) + '.')

    def __del__(self):
        """Destructor, release the hardware."""
        try:
            if self.is_init:
                self.deinitialize()
        except Exception:
            pass

    def __repr__(self):
        return '<{} model={!r} identity={!r} name={!r}>'.format(type(self).__name__, self.model, self.identity,
                                                               self.name)

    # Loggers with added names
    def _log_debug(self, msg, **kwargs):
        self._logger.debug(self.name + ': ' + msg, **kwargs)
    def _log_info(self, msg, **kwargs):
        self._logger.info(self.name + ': ' + msg, **kwargs)
    def _log_warning(self, msg, **kwargs):
        self._logger.warning(self.name + ': ' + msg, **kwargs)
    def _log_error(self, msg, **kwargs):
        self._logger.error(self.name + ': ' + msg, **kwargs)
    def _log_exception(self, msg, **kwargs):
        self._logger.exception(self.name + ': ' + msg, **kwargs)

    @property
    def debug_folder(self):
        """pathlib.Path: Get or set the path for debug logging. Will create folder if not existing."""
        return self._debug_folder
    @debug_folder.setter
    def debug_folder(self, path):
        # Do not do logging in here! This will be called before the logger is set up
        path = Path(path)
        if path.is_file():
            path = path.parent
        if not path.is_dir():
            path.mkdir(parents=True)
        self._debug_folder = path

    @property
    def name(self):
        """str: Get or set the name."""
        return self._name
    @name.setter
    def name(self, name):
        self._name = str(name)
        self._log_debug('Name set to ' + self._name)

    @property
    def identity(self):
        """Get or set the string (or other value) identifying the specific device. Its meaning depends on the
        model, see the driver's documentation.

        Must be set before initialising the device and may not be changed for an initialised device. Setting it
        checks that the device can be found.
        """
        return self._identity
    @identity.setter
    def identity(self, identity):
        self._log_debug('Setting identity to: ' + str(identity))
        assert not self.is_init, 'Can not change already initialised device'
        self._identity = self._check_identity(identity)
        self._log_debug('Identity set to: ' + str(self._identity))

    @property
    def is_init(self):
        """bool: True if the device is initialised (and therefore ready to use)."""
        return self._is_init

    def initialize(self):
        """Initialise (make ready to use) the device. The identity must be defined."""
        self._log_debug('Initialising')
        assert not self.is_init, 'Already initialised'
        assert self.identity is not None, 'Must define identity before initialising'
        self._connect()
        self._is_init = True
        self._log_info('Initialised.')

    def deinitialize(self):
        """De-initialise the device and release the hardware."""
        self._log_debug('De-initialising')
        assert self.is_init, 'Not initialised'
        try:
            self._before_disconnect()
        except Exception:
            self._log_debug('Failed to stop before disconnecting', exc_info=True)
        try:
            self._disconnect()
        finally:
            self._is_init = False
        self._log_info('Deinitialised.')

    @property
    def available_properties(self):
        """tuple of str: Get the names of the settings supported by this device (shown and edited by the GUI)."""
        assert self.is_init, 'Device must be initialised'
        return self._common_properties + self._driver_properties

    _common_properties = ()
    _driver_properties = ()
    """tuple of str: Extra settings provided by a driver, appended to available_properties."""

    # Methods implemented by the drivers
    @abstractmethod
    def _check_identity(self, identity):
        """Check that the device given by identity exists and is usable. Return the identity to store (it may be
        normalised, e.g. a port index converted to a port name). Raise AssertionError if the device is not found."""

    @abstractmethod
    def _connect(self):
        """Open the connection to the device given by self.identity and set it up. Raise on failure."""

    @abstractmethod
    def _disconnect(self):
        """Close the connection and release all hardware resources."""

    def _before_disconnect(self):
        """Called by deinitialize() before _disconnect(), to stop any motion or acquisition."""


class Mount(_Device):
    """Control a telescope gimbal mount.

    Create a mount with a *model* (determines the hardware interface, see Mount.supported_models()) and an
    *identity* (identifies the specific device, see the driver). If an identity is given the Mount will be
    initialised immediately (unless auto_init=False is passed). Manually initialise with a call to Mount.initialize();
    release hardware with a call to Mount.deinitialize().

    After the Mount is initialised, the gimbal angles and rates may be read and commanded. Several properties (e.g
    maximum angles and rates) may be set.

    The mount is treated as a two-axis gimbal: an *altitude* (elevation-like) axis and an *azimuth* axis, in degrees.
    For an alt-az mount these are its alt and az axes. pypogs' alignment estimates how the gimbal is oriented, so an
    equatorial mount is described the same way, with the declination axis as "altitude" and the right-ascension
    (hour-angle) axis as "azimuth".

    Args:
        model (str): The model used to determine the hardware control interface, see Mount.supported_models().
        identity (optional): Identifies the device, see the driver documentation.
        name (str, optional): Name for the device.
        auto_init (bool, optional): If identity is given when creating the Mount and auto_init is True (the default),
            Mount.initialize() will be called after creation.
        debug_folder (pathlib.Path, optional): The folder for debug logging. If None (the default)
            the folder *openpogs*/debug will be used/created.

    Example:
        ::

            # Create instance (will auto initialise)
            mount = openpogs.Mount(model='celestron', identity='COM3', name='CPC800')
            # Move to position
            mount.move_to_alt_az(30, 10) #degrees; by default blocks until finished
            # Set gimbal rates
            mount.set_rate_alt_az(0, -1.5) #degrees per second
            # Wait for a while
            time.sleep(2)
            # Stop moving
            mount.stop()
            # Disconnect from the mount
            mount.deinitialize()

    Note:
        The Mount class allows two modes of control for moving to positions. The default is rate_control=True, where
        this class will continuously send rate commands until the desired position is reached. It is possible to use the
        internal motion controller in the mount by passing rate_control=False, if the driver supports it.
    """
    _drivers = {}
    _logger_name = 'openpogs.hardware.Mount'
    _default_name = 'UnnamedMount'
    _common_properties = ('home_alt_az', 'max_rate', 'alt_limit', 'azi_limit')

    _rate_limit = (None, None)
    """tuple of float: The fastest rates (degrees per second) the driver can command for (altitude, azimuth), or None
    if unknown. Drivers set this from the protocol or hardware."""

    slew_update_period = 0.0
    """float: Seconds between rate commands in a rate-controlled move (move_to_alt_az with rate_control=True). 0, as
    in pypogs, sends them as fast as the driver takes them, which suits drivers that wait for the mount's answer.
    Drivers whose rate commands return at once set a period, so a move doesn't flood the mount."""

    def __init__(self, model=None, identity=None, name=None, auto_init=True, debug_folder=None):
        """Create Mount instance. See class documentation."""
        self._max_rate = tuple(4.0 if lim is None else min(4.0, lim) for lim in self._rate_limit)
        self._alt_limit = (-5, 95)  # limit degrees
        self._azi_limit = (None, None)  # limit degrees
        self._home_pos = (0, 0)  # Home position
        # Thread for rate control
        self._control_thread = None
        self._control_thread_stop = True
        # Cache of the state of the mount
        self._state_cache = {'alt': 0.0, 'azi': 0.0, 'alt_rate': 0.0, 'azi_rate': 0.0}
        super().__init__(model, identity, name, auto_init, debug_folder)

    def initialize(self):
        """Initialise (make ready to use) the device. The identity must be defined."""
        super().initialize()
        try:
            self.get_alt_az()  # Get cache to update
        except Exception:
            self._log_debug('Failed to set state cache', exc_info=True)

    def _before_disconnect(self):
        self.stop()

    @property
    def state_cache(self):
        """dict: Get cache with the current state of the Mount. Updates on calls to get_alt_az() and set_rate_alt_az().

        Keys:
            azi: float, alt: float, azi_rate: float, alt_rate: float
        """
        if self.is_init:
            return self._state_cache
        else:
            return None

    @property
    def rate_limit(self):
        """tuple of float: Get the fastest rates (degrees per second) the hardware interface can command for the axes
        (altitude, azimuth). None if unknown. max_rate can not be set above this."""
        return self._rate_limit

    @property
    def home_alt_az(self):
        """tuple of float: Get or set the home position (altitude, azimuth) in degrees. Default (0, 0)"""
        return self._home_pos
    @home_alt_az.setter
    def home_alt_az(self, pos):
        self._log_debug('Got set home pos with: ' + str(pos))
        try:
            pos = tuple([float(x) for x in pos])
            assert len(pos) == 2
        except TypeError:
            pos = (float(pos), float(pos))
        self._home_pos = pos
        self._log_debug('Home pos set to: ' + str(self.home_alt_az))

    @property
    def max_rate(self):
        """tuple of float: Get or set the max slew rate (degrees per second) for the axes (altitude, azimuth).
        Default 4.0 for both, or rate_limit if that is lower.

        If a scalar is set, both axes' rates will be set to this value. Raises ValueError if above rate_limit.
        """
        return self._max_rate
    @max_rate.setter
    def max_rate(self, maxrate):
        self._log_debug('Got set max rate with: ' + str(maxrate))
        try:
            maxrate = tuple([float(x) for x in maxrate])
            assert len(maxrate) == 2
        except TypeError:
            maxrate = (float(maxrate), float(maxrate))
        for rate, limit in zip(maxrate, self._rate_limit):
            if limit is not None and rate > limit:
                raise ValueError('Max rate ' + str(rate) + ' is above the hardware limit ' + str(limit))
        self._max_rate = maxrate
        self._log_debug('Set max to: ' + str(self.max_rate))

    @property
    def alt_limit(self):
        """tuple of float: Get or set the altitude limits (degrees) where the mount can safely move.
            May be set to None. Default (-5, 95). Not enforced when slewing (set_rate) the mount.
        """
        return self._alt_limit
    @alt_limit.setter
    def alt_limit(self, altlim):
        self._alt_limit = self._parse_limit(altlim)
        self._log_debug('Set alt limit to: ' + str(self._alt_limit))

    @property
    def azi_limit(self):
        """tuple of float: Get or set the azimuth limits (degrees) where the mount can safely move.
            May be set to None. Default (None, None). Not enforced when slewing (set_rate) the mount.
        """
        return self._azi_limit
    @azi_limit.setter
    def azi_limit(self, azilim):
        self._azi_limit = self._parse_limit(azilim)
        self._log_debug('Set azi limit to: ' + str(self._azi_limit))

    @staticmethod
    def _parse_limit(limit):
        """PRIVATE: Convert None or a 2-tuple of float/None to a 2-tuple of float/None."""
        if limit is None:
            return (None, None)
        assert isinstance(limit, (tuple, list)) and len(limit) == 2, 'Must be 2-tuple'
        return tuple(float(x) if x is not None else None for x in limit)

    @property
    def is_moving(self):
        """Returns True if the mount is currently moving to a position."""
        assert self.is_init, 'Must be initialised'
        if self._control_thread is not None and self._control_thread.is_alive():
            self._log_debug('Has active control thread')
            return True
        return self._is_slewing()

    def move_to_alt_az(self, alt, azi, block=True, rate_control=True):
        """Move the mount to the given position. Must be initialised.

        Args:
            alt (float): Altitude angle (degrees).
            azi (float): Azimuth angle (degrees).
            block (bool, optional): If True (the default) the call to this method will block until the move is finished.
            rate_control (bool, optional): If True (the default) the rate of the mount will be controlled until position
                is reached, if False the position command will be sent to the mount for execution.
        """
        assert self.is_init, 'Must be initialised'
        assert self._alt_limit[0] is None or alt >= self._alt_limit[0], 'Altitude outside range!'
        assert self._alt_limit[1] is None or alt <= self._alt_limit[1], 'Altitude outside range!'
        assert self._azi_limit[0] is None or azi >= self._azi_limit[0], 'Azimuth outside range!'
        assert self._azi_limit[1] is None or azi <= self._azi_limit[1], 'Azimuth outside range!'
        self._log_debug('Got move command with: alt=' + str(alt) + ' azi=' + str(azi) + ' block=' + str(block)
                        + ' rate_control=' + str(rate_control))
        self.stop()
        alt = self.degrees_to_n180_180(alt)
        azi = self.degrees_to_n180_180(azi)
        if rate_control:  # Use own control thread
            self._log_debug('Starting rate controller')
            Kp = 1.5
            self._control_thread_stop = False
            success = [False]
            def _loop_slew_to(alt, azi, success):
                while not self._control_thread_stop:
                    curr_pos = self.get_alt_az()
                    eAlt = Kp * self.degrees_to_n180_180(alt - curr_pos[0])
                    eAzi = Kp * self.degrees_to_n180_180(azi - curr_pos[1])
                    eAlt = float(np.clip(eAlt, -self._max_rate[0], self._max_rate[0]))
                    eAzi = float(np.clip(eAzi, -self._max_rate[1], self._max_rate[1]))
                    if abs(eAlt) < .001 and abs(eAzi) < .001:
                        self.set_rate_alt_az(0, 0)
                        success[0] = True
                        break
                    else:
                        self.set_rate_alt_az(eAlt, eAzi)
                        if self.slew_update_period > 0:
                            sleep(self.slew_update_period)
                self._control_thread_stop = True
            self._control_thread = Thread(target=_loop_slew_to, args=(alt, azi, success))
            self._control_thread.start()
            if block:
                self._log_debug('Waiting for thread to finish')
                self._control_thread.join()
                assert success[0], 'Failed moving with rate controller'
        else:
            self._log_debug('Sending move command to mount')
            self._move_to_alt_az(alt, azi)
            if block:
                self._log_debug('Waiting for mount to finish')
                self.wait_for_move_to()

    def get_alt_az(self):
        """Get the current alt and azi angles of the mount.

        Returns:
            tuple of float: the (altitude, azimuth) angles of the mount in degrees (-180, 180].
        """
        assert self.is_init, 'Must be initialised'
        alt, azi = self._get_alt_az()
        alt = self.degrees_to_n180_180(alt)
        azi = self.degrees_to_n180_180(azi)
        self._log_debug('Mount position: alt=' + str(alt) + ' azi=' + str(azi))
        self._state_cache['alt'] = alt
        self._state_cache['azi'] = azi
        return (alt, azi)

    def move_home(self, block=True, rate_control=True):
        """Move to the position defined by Mount.home_alt_az.

        Args:
            block (bool, optional): If True (the default) the call to this method will block until the move is finished.
            rate_control (bool, optional): If True (the default) the rate of the mount will be controlled until position
                is reached, if False the position command will be sent to the mount for execution.
        """
        self.move_to_alt_az(*self.home_alt_az, block=block, rate_control=rate_control)

    def set_rate_alt_az(self, alt, azi):
        """Set the mount slew rate. Must be initialised.

        Args:
            alt (float): Altitude rate (degrees per second).
            azi (float): Azimuth rate (degrees per second).

        Raises:
            ValueError: If a rate is above max_rate.
        """
        assert self.is_init, 'Must be initialised'
        self._log_debug('Got rate command. alt=' + str(alt) + ' azi=' + str(azi))
        if abs(alt) > self._max_rate[0] or abs(azi) > self._max_rate[1]:
            raise ValueError('Above maximum speed!')
        self._set_rate_alt_az(float(alt), float(azi))
        self._state_cache['alt_rate'] = alt
        self._state_cache['azi_rate'] = azi

    def stop(self):
        """Stop moving."""
        assert self.is_init, 'Must be initialised'
        if self._control_thread is not None and self._control_thread.is_alive():
            self._log_debug('Stopping control thread')
            self._control_thread_stop = True
            self._control_thread.join()
        self._log_debug('Sending zero rate command')
        self.set_rate_alt_az(0, 0)
        self._log_debug('Stopped mount')

    def wait_for_move_to(self, timeout=120):
        """Wait for mount to finish move.

        Args:
            timeout (int, optional): Maximum time (seconds) to wait before raising TimeoutError. Default 120.
        """
        assert self.is_init, 'Must be initialised'
        t_start = timestamp()
        self._log_debug('Waiting for move to, start time: ' + str(t_start))
        try:
            while timestamp() - t_start < timeout:
                if self.is_moving:
                    sleep(.5)
                else:
                    return
        except KeyboardInterrupt:
            self._log_debug('Waiting interrupted', exc_info=True)

        raise TimeoutError('Waiting for mount move took more than ' + str(timeout) + 'seconds.')

    @staticmethod
    def degrees_to_0_360(number):
        """float: Convert angle (degrees) to range [0, 360)."""
        return float(number) % 360

    @staticmethod
    def degrees_to_n180_180(number):
        """float: Convert angle (degrees) to range (-180, 180]"""
        return 180 - (180 - float(number)) % 360

    # Methods implemented by the drivers
    @abstractmethod
    def _get_alt_az(self):
        """Read the axis angles. Return (altitude, azimuth) in degrees, any range."""

    @abstractmethod
    def _set_rate_alt_az(self, alt, azi):
        """Command the axis rates (altitude, azimuth) in degrees per second. The rates are already checked against
        max_rate. Zero for both means stop."""

    def _move_to_alt_az(self, alt, azi):
        """Optional: start the mount's own move to (altitude, azimuth) in degrees and return without waiting."""
        raise NotImplementedError('This mount does not support moving with its own controller, use rate_control')

    def _is_slewing(self):
        """Optional: return True if the mount's own controller is moving to a position (see _move_to_alt_az)."""
        return False


class Camera(_Device):
    """Control acquisition and receive images from a camera.

    Create a camera with a *model* (determines the hardware interface, see Camera.supported_models()) and an
    *identity* (identifies the specific device, see the driver). If an identity is given the Camera will be
    initialised immediately (unless auto_init=False is passed). Manually initialise with a call to
    Camera.initialize(); release hardware with a call to Camera.deinitialize().

    After the Camera is initialised, acquisition properties (e.g. exposure_time and frame_rate) may be set and images
    received. The Camera also supports event-driven acquisition, see Camera.add_event_callback(), where new images are
    automatically passed on to the desired functions.

    Args:
        model (str): The model used to determine the correct hardware API, see Camera.supported_models().
        identity (str, optional): String identifying the device, see the driver documentation.
        name (str, optional): Name for the device.
        auto_init (bool, optional): If identity is given when creating the Camera and auto_init is True (the
            default), Camera.initialize() will be called after creation.
        debug_folder (pathlib.Path, optional): The folder for debug logging. If None (the default)
            the folder *openpogs*/debug will be used/created.

    Example:
        ::

            # Create instance and set parameters (will auto initialise)
            cam = openpogs.Camera(model='ptgrey', identity='18285284', name='CoarseCam')
            cam.gain = 0 #decibel
            cam.exposure_time = 100 #milliseconds
            cam.frame_rate_auto = True
            # Start acquisition
            cam.start()
            # Wait for a while
            time.sleep(2)
            # Read the latest image
            img = cam.get_latest_image()
            # Stop the acquisition
            cam.stop()
            # Release the hardware
            cam.deinitialize()
    """
    _drivers = {}
    _logger_name = 'openpogs.hardware.Camera'
    _default_name = 'UnnamedCamera'
    _common_properties = ('flip_x', 'flip_y', 'rotate_90', 'plate_scale', 'rotation')

    def __init__(self, model=None, identity=None, name=None, auto_init=True, debug_folder=None):
        """Create Camera instance. See class documentation."""
        self._plate_scale = 1.0
        self._rotation = 0.0
        self._flipX = False
        self._flipY = False
        self._rot90 = 0  # Number of times to rotate by 90 deg, done after flips
        # Callbacks on image event
        self._call_on_image = set()
        self._got_image_event = Event()
        self._image_data = None
        self._image_timestamp = None
        self._imgs_since_start = 0
        super().__init__(model, identity, name, auto_init, debug_folder)

    def _before_disconnect(self):
        if self.is_running:
            self.stop()

    @property
    def flip_x(self):
        """bool: Get or set if the image X-axis should be flipped. Default is False."""
        return self._flipX
    @flip_x.setter
    def flip_x(self, flip):
        self._flipX = bool(flip)
        self._log_debug('_flipX set to: ' + str(self._flipX))

    @property
    def flip_y(self):
        """bool: Get or set if the image Y-axis should be flipped. Default is False."""
        return self._flipY
    @flip_y.setter
    def flip_y(self, flip):
        self._flipY = bool(flip)
        self._log_debug('_flipY set to: ' + str(self._flipY))

    @property
    def rotate_90(self):
        """int: Get or set how many times the image should be rotated by 90 degrees. Applied *after* flip_x and flip_y.
        """
        return self._rot90
    @rotate_90.setter
    def rotate_90(self, k):
        self._rot90 = int(k)
        self._log_debug('rot90 set to: ' + str(self._rot90))

    @property
    def plate_scale(self):
        """float: Get or set the plate scale of the Camera in arcsec per pixel.

        This will not affect anything in this class but is used elsewhere. Set this to the physical pixel plate scale
        *before* any binning. When getting the plate scale it will be scaled by the binning factor. A driver's bayer_bin
        is not binning in this sense: with it, set the plate scale of the combined pixels.
        """
        return self._plate_scale * self.binning
    @plate_scale.setter
    def plate_scale(self, arcsec):
        self._plate_scale = float(arcsec)
        self._log_debug('Plate scale set to: ' + str(self.plate_scale))

    @property
    def rotation(self):
        """float: Get or set the camera rotation relative to the mount's axes in degrees. For a level alt-az mount that
        is relative to the horizon.

        This does not affect the received images, but is used elsewhere. Use rotate_90 first to keep this rotation
        small.
        """
        return self._rotation
    @rotation.setter
    def rotation(self, rot):
        self._rotation = float(rot)
        self._log_debug('Rotation set to: ' + str(self.rotation))

    @property
    def binning(self):
        """int: Number of pixels binned in each dimension (e.g. 2 gives 2x2 binning). Drivers that support binning
        override this with a settable property. Default 1."""
        return 1

    # Acquisition settings implemented by the drivers
    @property
    @abstractmethod
    def exposure_time(self):
        """float: Get or set the exposure time in milliseconds."""

    @property
    @abstractmethod
    def frame_rate(self):
        """float: Get or set the frame rate in Hz."""

    @property
    @abstractmethod
    def size_max(self):
        """tuple of int: Get the maximum readout size (width, height) in pixels."""

    @property
    @abstractmethod
    def size_readout(self):
        """tuple of int: Get or set the readout size (width, height) in pixels, after binning, centred on the sensor.
        Smaller sizes allow faster frame rates."""

    @property
    @abstractmethod
    def is_running(self):
        """bool: True if device is currently acquiring images."""

    # Image delivery
    def add_event_callback(self, method):
        r"""Add a method to be called when a new image shows up.

        The method should have the signature (image, timestamp, \*args, \*\*kwargs) where:

        - image (numpy.ndarray): The image data as a 2D numpy array, after flips and rotation.
        - timestamp (datetime.datetime): Timezone-aware UTC time of the image. See the driver for what point of the
          exposure it marks and how accurate it is; the aim is the middle of the exposure.
        - \*args, \*\*kwargs should be allowed for forward compatibility.

        The callback should *not* be used for computations, make sure the method returns as fast as possible.

        Args:
            method: The method to be called, with signature (image, timestamp, \*args, \*\*kwargs).
        """
        self._log_debug('Adding to callbacks: ' + str(method))
        self._call_on_image.add(method)

    def remove_event_callback(self, method):
        """Remove method from event callbacks."""
        try:
            self._call_on_image.remove(method)
        except KeyError:
            self._log_warning('Could not remove callback', exc_info=True)

    def _new_image(self, image, timestamp):
        """PRIVATE: Called by drivers (from any thread) with each new image as a 2D numpy array and its timezone-aware
        UTC datetime. Applies flips and rotation, caches the image and calls the event callbacks."""
        try:
            if self._flipX:
                image = np.fliplr(image)
            if self._flipY:
                image = np.flipud(image)
            if self._rot90:
                image = np.rot90(image, self._rot90)
        except Exception:
            self._log_warning('Failed to flip/rotate image', exc_info=True)
            image = None
        self._image_timestamp = timestamp
        self._image_data = image
        self._got_image_event.set()
        if image is None:
            return
        self._log_debug('Time: ' + str(timestamp) + ' Size:' + str(image.shape) + ' Type:' + str(image.dtype))
        for func in tuple(self._call_on_image):
            try:
                func(image, timestamp)
            except Exception:
                self._log_warning('Failed image callback', exc_info=True)
        self._imgs_since_start += 1

    def start(self):
        """Start the acquisition. Device must be initialised."""
        assert self.is_init, 'Must initialise first'
        if self.is_running:
            self._log_info('Camera already running, name: ' + self.name)
            return
        self._imgs_since_start = 0
        self._start()
        self._log_info('Acquisition started, name: ' + self.name)

    def stop(self):
        """Stop the acquisition."""
        if not self.is_running:
            self._log_info('Camera was not running, name: ' + self.name)
            return
        self._stop()
        self._image_data = None
        self._image_timestamp = None
        self._got_image_event.clear()
        self._log_info('Acquisition stopped, name: ' + self.name)

    def get_next_image(self, timeout=10):
        """Get the next image to be completed. Camera does not have to be running.

        Args:
            timeout (float): Maximum time (seconds) to wait for the image before raising TimeoutError.

        Returns:
            numpy.ndarray: 2d array with image data.
        """
        assert self.is_init, 'Camera must be initialised'
        if not self.is_running:
            self._log_debug('Camera was not running, start and grab the first image')
            self._got_image_event.clear()
            self.start()
            if not self._got_image_event.wait(timeout):
                raise TimeoutError('Getting image timed out')
            img = self._image_data
            self.stop()
        else:
            self._log_debug('Camera running, grab the first image to show up')
            self._got_image_event.clear()
            if not self._got_image_event.wait(timeout):
                raise TimeoutError('Getting image timed out')
            img = self._image_data
        return img

    def get_new_image(self, timeout=10):
        """Get an image guaranteed to be started *after* calling this method. Camera does not have to be running.

        Args:
            timeout (float): Maximum time (seconds) to wait for the image before raising TimeoutError.

        Returns:
            numpy.ndarray: 2d array with image data.
        """
        assert self.is_init, 'Camera must be initialised'
        if not self.is_running:
            self._log_debug('Camera was not running, start and grab the first image')
            self._got_image_event.clear()
            self.start()
            if not self._got_image_event.wait(timeout):
                raise TimeoutError('Getting image timed out')
            img = self._image_data
            self.stop()
        else:
            self._log_debug('Camera running, grab the second image to show up')
            self._got_image_event.clear()
            if not self._got_image_event.wait(timeout/2):
                raise TimeoutError('Getting image timed out')
            self._got_image_event.clear()
            if not self._got_image_event.wait(timeout/2):
                raise TimeoutError('Getting image timed out')
            img = self._image_data
        return img

    def get_latest_image(self):
        """Get latest image in the cache immediately. Camera must be running.

        Returns:
            numpy.ndarray: 2d array with image data.
        """
        assert self.is_running, 'Camera must be running'
        return self._image_data

    # Methods implemented by the drivers
    @abstractmethod
    def _start(self):
        """Start continuous acquisition. Deliver each image by calling self._new_image(image, timestamp)."""

    @abstractmethod
    def _stop(self):
        """Stop the acquisition."""
