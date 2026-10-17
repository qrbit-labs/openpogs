"""A software stand-in for FLIR's PySpin module with one camera, for tests.

FakePySpin is installed as sys.modules['PySpin']. It keeps the camera's GenICam nodes in a dictionary, enforces
their ranges like a camera does, and records every call the driver makes in `log`, so two drivers can be compared
call by call.
"""

import sys
import types
from threading import Timer

import numpy as np


class SpinnakerException(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


class ImageEventHandler:
    def __init__(self):
        pass


SENSOR = (2048, 1536)


class _Node:
    def __init__(self, cam, name):
        self.cam = cam
        self.name = name


class _Ptr:
    """CFloatPtr, CIntegerPtr, CBooleanPtr and CEnumerationPtr all behave the same here."""
    def __init__(self, node):
        self.cam = node.cam
        self.name = node.name

    def GetValue(self):
        self.cam.log.append(('get', self.name))
        return self.cam.value(self.name)

    def SetValue(self, value):
        self.cam.log.append(('set', self.name, value))
        self.cam.set_value(self.name, value)

    # Enumerations
    def GetCurrentEntry(self):
        self.cam.log.append(('get', self.name))
        name = self.cam.value(self.name)
        return types.SimpleNamespace(GetDisplayName=lambda: name)

    def GetEntryByName(self, entry):
        return types.SimpleNamespace(GetValue=lambda: entry)

    def SetIntValue(self, value):
        self.cam.log.append(('set', self.name, value))
        self.cam.set_value(self.name, value)


class _Image:
    def __init__(self, data):
        self.data = data
        self.released = False

    def GetData(self):
        return self.data.ravel()

    def GetHeight(self):
        return self.data.shape[0]

    def GetWidth(self):
        return self.data.shape[1]

    def Release(self):
        self.released = True


class FakeCamera:
    def __init__(self, module, serial):
        self.module = module
        self.serial = serial
        self.log = module.log
        self.initialized = False
        self.streaming = False
        self.handler = None
        self.nodes = {'AcquisitionFrameRateEnable': True, 'AcquisitionFrameRate': 10.0,
                      'FrameRateHz_Min': 1.0, 'FrameRateHz_Max': 100.0,
                      'GainAuto': 'Off', 'Gain': 0.0, 'GainDB_Min': 0.0, 'GainDB_Max': 40.0,
                      'ExposureAuto': 'Continuous', 'ExposureTime': 10000.0,
                      'ExposureTime_FloatMin': 10.0, 'ExposureTime_FloatMax': 1e6,
                      'BinningHorizontal': 1, 'BinningVertical': 1, 'Width': SENSOR[0], 'Height': SENSOR[1],
                      'OffsetX': 0, 'OffsetY': 0, 'GammaEnable': True, 'PixelFormat': None,
                      'AcquisitionMode': None, 'StreamBufferHandlingMode': None}
        self.not_writable = set()
        # Attribute-style nodes used by the driver
        self.PixelFormat = _Ptr(_Node(self, 'PixelFormat'))
        self.AcquisitionMode = _Ptr(_Node(self, 'AcquisitionMode'))
        self.TLStream = types.SimpleNamespace(StreamBufferHandlingMode=_Ptr(_Node(self, 'StreamBufferHandlingMode')))

    def value(self, name):
        binning = self.nodes['BinningHorizontal']
        if name == 'WidthMax':
            return SENSOR[0] // binning
        if name == 'HeightMax':
            return SENSOR[1] // binning
        return self.nodes[name]

    def set_value(self, name, value):
        if name in self.not_writable:
            raise SpinnakerException('Spinnaker: AccessException: node ' + name + ' not writable')
        limits = {'AcquisitionFrameRate': ('FrameRateHz_Min', 'FrameRateHz_Max'),
                  'Gain': ('GainDB_Min', 'GainDB_Max'),
                  'ExposureTime': ('ExposureTime_FloatMin', 'ExposureTime_FloatMax'),
                  'Width': (None, 'WidthMax'), 'Height': (None, 'HeightMax'),
                  'OffsetX': (None, 'WidthMax'), 'OffsetY': (None, 'HeightMax')}
        if name in limits:
            low, high = limits[name]
            if (low and value < self.value(low)) or value > self.value(high) or value < 0:
                raise SpinnakerException('Spinnaker: OutOfRangeException: ' + name + '=' + str(value))
        if name.startswith('Binning') and value not in (1, 2, 4):
            raise SpinnakerException('Spinnaker: OutOfRangeException: ' + name + '=' + str(value))
        self.nodes[name] = value

    # Camera methods
    def _call(self, name):
        self.log.append(('call', name))

    def IsValid(self):
        self._call('IsValid')
        return True

    def IsInitialized(self):
        self._call('IsInitialized')
        return self.initialized

    def Init(self):
        self._call('Init')
        self.initialized = True

    def DeInit(self):
        self._call('DeInit')
        self.initialized = False

    def GetNodeMap(self):
        return types.SimpleNamespace(GetNode=lambda name: _Node(self, name))

    def RegisterEventHandler(self, handler):
        self._call('RegisterEventHandler')
        self.handler = handler

    def UnregisterEventHandler(self, handler):
        self._call('UnregisterEventHandler')
        assert handler is self.handler
        self.handler = None

    def IsStreaming(self):
        return self.streaming

    def BeginAcquisition(self):
        self._call('BeginAcquisition')
        if self.streaming:
            raise SpinnakerException('Spinnaker: already streaming')
        self.streaming = True
        if self.module.image_on_start:
            Timer(0.02, self.send_image).start()

    def EndAcquisition(self):
        self._call('EndAcquisition')
        self.streaming = False

    def send_image(self, data=None):
        """Deliver one image to the registered handler, like the SDK does from its own thread."""
        if self.handler is None:  # Acquisition was stopped before the image arrived
            return None
        if data is None:
            data = np.arange(12, dtype=np.uint16).reshape(3, 4)
        img = _Image(data)
        self.handler.OnImageEvent(img)
        return img


class FakePySpin(types.ModuleType):
    PixelFormat_Mono16 = 'Mono16'
    AcquisitionMode_Continuous = 'Continuous'
    StreamBufferHandlingMode_NewestOnly = 'NewestOnly'
    SpinnakerException = SpinnakerException
    ImageEventHandler = ImageEventHandler
    CFloatPtr = CIntegerPtr = CBooleanPtr = CEnumerationPtr = _Ptr

    def __init__(self, serials=('123',)):
        super().__init__('PySpin')
        self.log = []
        self.image_on_start = True
        self.cameras = {s: FakeCamera(self, s) for s in serials}
        module = self

        class System:
            in_use = False
            @staticmethod
            def GetInstance():
                return system
        class _System:
            def GetCameras(self):
                return _CamList()
            def IsInUse(self):
                return False
            def ReleaseInstance(self):
                module.log.append(('call', 'ReleaseInstance'))
        class _CamList:
            def GetSize(self):
                return len(module.cameras)
            def GetBySerial(self, serial):
                module.log.append(('call', 'GetBySerial', serial))
                return module.cameras.get(serial, _Invalid())
            def Clear(self):
                pass
        class _Invalid:
            def IsValid(self):
                return False
        system = _System()
        self.System = System

    def IsAvailable(self, ptr):
        self.log.append(('IsAvailable', ptr.name))
        return True

    def IsWritable(self, ptr):
        self.log.append(('IsWritable', ptr.name))
        return ptr.name not in ptr.cam.not_writable


def install(serials=('123',)):
    """Create a FakePySpin and install it as sys.modules['PySpin']. Returns it; remove with uninstall()."""
    fake = FakePySpin(serials)
    sys.modules['PySpin'] = fake
    return fake


def uninstall():
    sys.modules.pop('PySpin', None)
