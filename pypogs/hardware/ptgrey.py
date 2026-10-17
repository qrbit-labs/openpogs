"""FLIR (Point Grey) camera driver
=================================

Model 'ptgrey': FLIR (formerly Point Grey) machine vision cameras. Requires the Spinnaker SDK and PySpin, see the
installation instructions. Tested with Blackfly S USB3 model BFS-U3-31S4M.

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
from datetime import datetime, timezone

# Internal imports:
from .base import Camera


class PtGreyCamera(Camera, model='ptgrey'):
    """FLIR/Point Grey machine vision cameras using the Spinnaker SDK and PySpin.

    The identity is the camera's serial number *as a string*.

    The camera is set to 16-bit monochrome, gamma off, continuous acquisition, keeping only the newest image.
    Image timestamps are the computer's UTC clock when the image arrives (end of readout and transfer), not
    corrected to the middle of the exposure.

    See the Camera class for the common interface.
    """
    _driver_properties = ('binning', 'size_readout', 'frame_rate_auto', 'frame_rate', 'gain_auto', 'gain',
                          'exposure_time_auto', 'exposure_time')

    def __init__(self, *args, **kwargs):
        self._ptgrey_camera = None
        self._ptgrey_camlist = None
        self._ptgrey_system = None
        self._ptgrey_event_handler = None
        super().__init__(*args, **kwargs)

    def _ptgrey_release(self):
        """PRIVATE: Release Point Grey hardware resources."""
        self._log_debug('PointGrey hardware release called')
        if self._ptgrey_camera is not None:
            self._log_debug('Deleting PtGrey camera object')
            del(self._ptgrey_camera)  # Preferred over =None according to PtGrey
            self._ptgrey_camera = None
        if self._ptgrey_camlist is not None:
            self._log_debug('Clearing and deleting PtGrey camlist')
            self._ptgrey_camlist.Clear()
            del(self._ptgrey_camlist)
            self._ptgrey_camlist = None
        if self._ptgrey_system is not None:
            self._log_debug('Has PtGrey system. Is in use? ' + str(self._ptgrey_system.IsInUse()))
            if not self._ptgrey_system.IsInUse():
                self._log_debug('Not in use, releasing and deleting')
                self._ptgrey_system.ReleaseInstance()
                del(self._ptgrey_system)
                self._ptgrey_system = None
        self._log_debug('Hardware released')

    def _check_identity(self, identity):
        identity = str(identity)
        import PySpin
        if not self._ptgrey_system:
            self._ptgrey_system = PySpin.System.GetInstance()  # Get singleton
        self._ptgrey_camlist = self._ptgrey_system.GetCameras()
        self._log_debug('Got cam list, size:' + str(self._ptgrey_camlist.GetSize()))
        self._ptgrey_camera = self._ptgrey_camlist.GetBySerial(identity)
        valid = self._ptgrey_camera.IsValid()
        self._log_debug('Got object, valid: ' + str(valid))
        in_use = valid and self._ptgrey_camera.IsInitialized()
        del(self._ptgrey_camera)
        self._ptgrey_camera = None
        self._ptgrey_camlist.Clear()
        if not valid:
            raise AssertionError('The camera was not found')
        if in_use:
            raise RuntimeError('The camera is already in use')
        return identity

    def _connect(self):
        import PySpin
        if self._ptgrey_camera is not None:
            raise RuntimeError('There is already a camera object here')
        if not self._ptgrey_system:
            self._ptgrey_system = PySpin.System.GetInstance()  # Get singleton
        if self._ptgrey_camlist:  # Clear old list and get fresh one
            self._ptgrey_camlist.Clear()
            del(self._ptgrey_camlist)
        self._ptgrey_camlist = self._ptgrey_system.GetCameras()
        self._log_debug('Getting pyspin object and initialising')
        self._ptgrey_camera = self._ptgrey_camlist.GetBySerial(self.identity)
        self._ptgrey_camera.Init()
        # BASIC SETUP
        self._log_debug('Setting pixel format to mono16')
        self._ptgrey_camera.PixelFormat.SetValue(PySpin.PixelFormat_Mono16)
        self._log_debug('Setting gamma off')
        nodemap = self._ptgrey_camera.GetNodeMap()
        PySpin.CBooleanPtr(nodemap.GetNode('GammaEnable')).SetValue(False)
        self._log_debug('Setting acquisition mode to continuous')
        self._ptgrey_camera.AcquisitionMode.SetIntValue(PySpin.AcquisitionMode_Continuous)
        self._log_debug('Setting stream mode to newest only')
        self._ptgrey_camera.TLStream.StreamBufferHandlingMode.SetIntValue(
                                                                    PySpin.StreamBufferHandlingMode_NewestOnly)

        class PtGreyEventHandler(PySpin.ImageEventHandler):
            """Barebones event handler for ptgrey, just pass along the image to the Camera class."""
            def __init__(self, parent):
                super().__init__()
                self.parent = parent

            def OnImageEvent(self, img_ptr):
                """Read out the image and a timestamp, reshape to array, pass to parent"""
                timestamp = datetime.now(timezone.utc)
                img = None
                try:
                    img = img_ptr.GetData().reshape((img_ptr.GetHeight(), img_ptr.GetWidth()))
                except Exception:
                    self.parent._log_warning('Failed to unpack image', exc_info=True)
                finally:
                    img_ptr.Release()
                self.parent._new_image(img, timestamp)

        self._ptgrey_event_handler = PtGreyEventHandler(self)
        self._ptgrey_camera.RegisterEventHandler(self._ptgrey_event_handler)
        self._log_debug('Registered ptgrey image event handler')

    def _disconnect(self):
        try:
            self._ptgrey_camera.UnregisterEventHandler(self._ptgrey_event_handler)
            self._log_debug('Unregistered event handler')
        except Exception:
            self._log_exception('Failed to unregister event handler')
        try:
            self._ptgrey_camera.DeInit()
            del(self._ptgrey_camera)
            self._ptgrey_camera = None
            self._log_debug('Deinitialised PtGrey camera object and deleted')
        except Exception:
            self._log_exception('Failed to close task')
        self._log_debug('Trying to release PtGrey hardware resources')
        self._ptgrey_release()

    # Helpers for GenICam nodes
    def _get_node(self, ptr_type, name):
        """PRIVATE: Get a PySpin node pointer of the given type (e.g. 'CFloatPtr') by name."""
        assert self.is_init, 'Camera must be initialised'
        import PySpin
        return getattr(PySpin, ptr_type)(self._ptgrey_camera.GetNodeMap().GetNode(name))

    def _read_node(self, ptr_type, name):
        """PRIVATE: Read the value of a node. Raise RuntimeError if not available."""
        import PySpin
        node = self._get_node(ptr_type, name)
        if not PySpin.IsAvailable(node):
            self._log_debug('Node not available: ' + name)
            raise RuntimeError('Unable to read from camera')
        return node.GetValue()

    def _write_node(self, ptr_type, name, value, limit_name):
        """PRIVATE: Write the value of a node. Raise RuntimeError if not writable, AssertionError if out of range."""
        import PySpin
        node = self._get_node(ptr_type, name)
        if not PySpin.IsAvailable(node) or not PySpin.IsWritable(node):
            self._log_debug('Node ' + name + ' not available or not writable. Available:'
                            + str(PySpin.IsAvailable(node)) + ' Writable:' + str(PySpin.IsWritable(node)))
            raise RuntimeError('Unable to command camera')
        try:
            node.SetValue(value)
        except PySpin.SpinnakerException as e:
            if 'OutOfRangeException' in e.message:
                raise AssertionError('The commanded value is outside the allowed range. See ' + limit_name)
            else:
                raise

    def _read_auto(self, name):
        """PRIVATE: Read an auto mode enumeration node ('GainAuto', 'ExposureAuto') as bool."""
        import PySpin
        node = self._get_node('CEnumerationPtr', name)
        if not PySpin.IsAvailable(node):
            self._log_debug('Node not available: ' + name)
            raise RuntimeError('Unable to read from camera')
        val = node.GetCurrentEntry().GetDisplayName().lower()
        self._log_debug('Node ' + name + ' value: ' + str(val))
        if val == 'off':
            return False
        elif val == 'continuous':
            return True
        else:
            raise RuntimeError('Unknow response from camera')

    def _write_auto(self, name, auto):
        """PRIVATE: Write an auto mode enumeration node ('GainAuto', 'ExposureAuto') from bool."""
        import PySpin
        set_to = 'Continuous' if auto else 'Off'
        node = self._get_node('CEnumerationPtr', name)
        if not PySpin.IsAvailable(node) or not PySpin.IsWritable(node):
            self._log_debug('Node ' + name + ' not available or not writable. Available:'
                            + str(PySpin.IsAvailable(node)) + ' Writable:' + str(PySpin.IsWritable(node)))
            raise RuntimeError('Unable to command camera')
        self._log_debug('Setting ' + name + ' to: ' + set_to)
        node.SetIntValue(node.GetEntryByName(set_to).GetValue())

    @property
    def frame_rate_auto(self):
        """bool: Get or set automatic frame rate. If True camera will run as fast as possible."""
        return not self._read_node('CBooleanPtr', 'AcquisitionFrameRateEnable')
    @frame_rate_auto.setter
    def frame_rate_auto(self, auto):
        import PySpin
        node = self._get_node('CBooleanPtr', 'AcquisitionFrameRateEnable')
        if not PySpin.IsAvailable(node) or not PySpin.IsWritable(node):
            raise RuntimeError('Unable to command camera')
        node.SetValue(not bool(auto))

    @property
    def frame_rate_limit(self):
        """tuple of float: Get the minimum and maximum frame rate in Hz supported."""
        return (self._read_node('CFloatPtr', 'FrameRateHz_Min'), self._read_node('CFloatPtr', 'FrameRateHz_Max'))

    @property
    def frame_rate(self):
        """float: Get or set the camera frame rate in Hz. Will set auto frame rate to False."""
        return self._read_node('CFloatPtr', 'AcquisitionFrameRate')
    @frame_rate.setter
    def frame_rate(self, frame_rate_hz):
        frame_rate_hz = float(frame_rate_hz)
        if self.frame_rate_auto:
            self._log_debug('Frame rate is set to auto. Command auto off')
            self.frame_rate_auto = False
        self._write_node('CFloatPtr', 'AcquisitionFrameRate', frame_rate_hz, 'frame_rate_limit')

    @property
    def gain_auto(self):
        """bool: Get or set automatic gain. If True the gain will be continuously updated."""
        return self._read_auto('GainAuto')
    @gain_auto.setter
    def gain_auto(self, auto):
        self._write_auto('GainAuto', bool(auto))

    @property
    def gain_limit(self):
        """tuple of float: Get the minimum and maximum gain in dB supported."""
        return (self._read_node('CFloatPtr', 'GainDB_Min'), self._read_node('CFloatPtr', 'GainDB_Max'))

    @property
    def gain(self):
        """float: Get or set the camera gain in dB. Will set auto gain to False."""
        return self._read_node('CFloatPtr', 'Gain')
    @gain.setter
    def gain(self, gain_db):
        gain_db = float(gain_db)
        if self.gain_auto:
            self._log_debug('Gain is set to auto. Command auto off')
            self.gain_auto = False
        self._write_node('CFloatPtr', 'Gain', gain_db, 'gain_limit')

    @property
    def exposure_time_auto(self):
        """bool: Get or set automatic exposure time. If True the exposure time will be continuously updated."""
        return self._read_auto('ExposureAuto')
    @exposure_time_auto.setter
    def exposure_time_auto(self, auto):
        self._write_auto('ExposureAuto', bool(auto))

    @property
    def exposure_time_limit(self):
        """tuple of float: Get the minimum and maximum expsure time in ms supported."""
        return (self._read_node('CFloatPtr', 'ExposureTime_FloatMin') / 1000,
                self._read_node('CFloatPtr', 'ExposureTime_FloatMax') / 1000)

    @property
    def exposure_time(self):
        """float: Get or set the camera expsure time in ms. Will set auto exposure time to False."""
        return self._read_node('CFloatPtr', 'ExposureTime') / 1000  # microseconds used in PtGrey
    @exposure_time.setter
    def exposure_time(self, exposure_ms):
        exposure_ms = float(exposure_ms)
        if self.exposure_time_auto:
            self._log_debug('Exposure time is set to auto. Command auto off')
            self.exposure_time_auto = False
        self._write_node('CFloatPtr', 'ExposureTime', exposure_ms * 1000, 'exposure_time_limit')

    @property
    def binning(self):
        """int: Number of pixels to bin in each dimension (e.g. 2 gives 2x2 binning). Bins by summing.

        Setting will stop and restart camera if running. Will scale size_readout to show the same sensor area.
        """
        import PySpin
        try:
            val_horiz = self._get_node('CIntegerPtr', 'BinningHorizontal').GetValue()
            val_vert = self._get_node('CIntegerPtr', 'BinningVertical').GetValue()
            if val_horiz != val_vert:
                self._log_warning('Horzontal and vertical binning is not equal.')
            return val_horiz
        except PySpin.SpinnakerException:
            self._log_warning('Failed to read', exc_info=True)
    @binning.setter
    def binning(self, binning):
        import PySpin
        binning = int(binning)
        was_running = self.is_running
        if was_running:
            self._log_debug('Camera is running, stop it and restart immediately after.')
            self.stop()
        initial_size = self.size_readout
        initial_bin = self.binning
        try:
            self._get_node('CIntegerPtr', 'BinningHorizontal').SetValue(binning)
            self._get_node('CIntegerPtr', 'BinningVertical').SetValue(binning)
        except PySpin.SpinnakerException as e:
            self._log_debug('Failure setting', exc_info=True)
            if 'OutOfRangeException' in e.message:
                raise ValueError('Commanded value not allowed.')
            elif 'AccessException' in e.message:
                raise AssertionError('Not allowed to change binning now.')
            else:
                raise
        new_bin = self.binning
        bin_scaling = new_bin / initial_bin
        new_size = [round(sz / bin_scaling) for sz in initial_size]
        self._log_debug('New binning and new size to set: ' + str(new_bin) + ' ,' + str(new_size))
        try:
            self.size_readout = new_size
        except Exception:
            self._log_warning('Failed to scale readout after binning change', exc_info=True)
        if was_running:
            try:
                self.start()
            except Exception:
                self._log_debug('Failed to restart: ', exc_info=True)

    @property
    def size_max(self):
        """tuple of int: Get the maximum allowed readout size (width, height) in pixels."""
        return (self._get_node('CIntegerPtr', 'WidthMax').GetValue(),
                self._get_node('CIntegerPtr', 'HeightMax').GetValue())

    @property
    def size_readout(self):
        """tuple of int: Get or set the number of pixels read out (width, height). Will automatically center.

        This applies after binning, i.e. this is the size the output image will be.

        Setting will stop and restart camera if running.
        """
        return (self._get_node('CIntegerPtr', 'Width').GetValue(),
                self._get_node('CIntegerPtr', 'Height').GetValue())
    @size_readout.setter
    def size_readout(self, size):
        import PySpin
        self._log_debug('Got set readout with: ' + str(size))
        if isinstance(size, (int, float)): size = (size, size)
        size = tuple([int(x) for x in size])
        was_running = self.is_running
        if was_running:
            self._log_debug('Camera is running, stop it and restart immediately after.')
            self.stop()
        node_offs_x = self._get_node('CIntegerPtr', 'OffsetX')
        node_offs_y = self._get_node('CIntegerPtr', 'OffsetY')
        node_width = self._get_node('CIntegerPtr', 'Width')
        node_height = self._get_node('CIntegerPtr', 'Height')
        try:
            node_offs_x.SetValue(0)
            node_offs_y.SetValue(0)
            node_width.SetValue(size[0])
            node_height.SetValue(size[1])
        except PySpin.SpinnakerException as e:
            self._log_debug('Failure setting', exc_info=True)
            if 'OutOfRangeException' in e.message:
                raise ValueError('Commanded value not allowed.')
            elif 'AccessException' in e.message:
                raise AssertionError('Not allowed to change readout now.')
            else:
                raise
        self._log_debug('Read max size and set offsets to center.')
        try:
            max_size = self.size_max
            actual_w = node_width.GetValue()  # Read what we set before to be sure
            actual_h = node_height.GetValue()
            node_offs_x.SetValue(round((max_size[0] - actual_w) / 2))
            node_offs_y.SetValue(round((max_size[1] - actual_h) / 2))
        except PySpin.SpinnakerException:
            self._log_warning('Failure centering readout', exc_info=True)
        if was_running:
            try:
                self.start()
            except Exception:
                self._log_debug('Failed to restart: ', exc_info=True)

    @property
    def is_init(self):
        """bool: True if the device is initialised (asks the SDK, as pypogs did)."""
        return self._ptgrey_camera is not None and self._ptgrey_camera.IsInitialized()

    @property
    def is_running(self):
        """bool: True if device is currently acquiring data."""
        return self.is_init and self._ptgrey_camera is not None and self._ptgrey_camera.IsStreaming()

    def _start(self):
        import PySpin
        try:
            self._ptgrey_camera.BeginAcquisition()
        except PySpin.SpinnakerException as e:
            self._log_debug('Could not start:', exc_info=True)
            if 'already streaming' in e.message:
                self._log_warning('The camera was already streaming...')
            else:
                raise RuntimeError('Failed to start camera acquisition') from e

    def _stop(self):
        try:
            self._ptgrey_camera.EndAcquisition()
        except Exception:
            self._log_debug('Could not stop:', exc_info=True)
            raise RuntimeError('Failed to stop camera acquisition')
