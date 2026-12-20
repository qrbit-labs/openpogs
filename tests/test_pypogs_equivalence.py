"""Check that the hardware drivers behave like the original pypogs code.

Each scenario runs twice: once with pypogs' original hardware.py (read from git at REFERENCE_COMMIT) and once with
the current drivers. Both talk to the same simulated hardware (tests/fake_nexstar.py, tests/fake_pyspin.py), and the
test compares everything observable:

- Mount: every byte sent to the mount, and the mount's final position and rates.
- Camera: every command that changes the camera (settings written, Init, BeginAcquisition, ...) in order, and the
  camera's final settings. Pure reads (getting a value, availability and status queries) are left out, because the
  two versions read some values a different number of times or in a different order, with no effect on the camera.
- Return values and exception types of every call, and the images delivered.

Differences made on purpose are tested separately in TestIntendedDifferences, so each one is written down.

These tests are skipped if git or the reference commit is not available (e.g. in a source archive).
"""

import logging
import subprocess
import threading
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import numpy as np

import openpogs
from . import fake_pyspin
from .fake_nexstar import FakeNexStar, fake_comports

# The KAN-13 baseline: pypogs as released by ESA, with only the fixes needed to run on current Python/numpy.
REFERENCE_COMMIT = '11dc4da'
REPO_ROOT = Path(__file__).resolve().parent.parent

logging.disable(logging.INFO)  # Keep test output readable
unittest.TestCase.maxDiff = None


def load_reference_hardware():
    """Load pypogs/hardware.py from REFERENCE_COMMIT as a module, or return None if not possible."""
    try:
        source = subprocess.run(['git', '-C', str(REPO_ROOT), 'show', REFERENCE_COMMIT + ':pypogs/hardware.py'],
                                capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    module = types.ModuleType('pypogs_reference_hardware')
    module.__file__ = str(REPO_ROOT / 'openpogs' / 'hardware.py')  # Same debug folder as openpogs
    exec(compile(source, REFERENCE_COMMIT + ':pypogs/hardware.py', 'exec'), module.__dict__)
    return module


reference = load_reference_hardware()
OLD = types.SimpleNamespace(Mount=reference.Mount, Camera=reference.Camera) if reference else None
NEW = types.SimpleNamespace(Mount=openpogs.Mount, Camera=openpogs.Camera)


@contextmanager
def quiet_thread_errors():
    """The original code lets exceptions escape in worker threads; don't print their tracebacks."""
    hook = threading.excepthook
    threading.excepthook = lambda args: None
    try:
        yield
    finally:
        threading.excepthook = hook


def outcome(func):
    """Run func and return ('ok', value) or ('error', exception type name)."""
    try:
        value = func()
    except Exception as err:
        return ('error', type(err).__name__)
    if isinstance(value, np.ndarray):
        value = ('array', value.shape, value.tolist())
    return ('ok', value)


class Recorder:
    """Collects a trace of (label, outcome) and device traffic for one run."""
    def __init__(self):
        self.trace = []

    def __call__(self, label, func):
        self.trace.append((label, outcome(func)))


@unittest.skipIf(reference is None, 'reference pypogs code not available from git')
class TestMountEquivalence(unittest.TestCase):
    """The Celestron mount: compare serial bytes, return values and errors."""

    def run_both(self, scenario, alt=10.0, azi=20.0):
        results = []
        for impl in (OLD, NEW):
            FakeNexStar.reset(alt=alt, azi=azi)
            rec = Recorder()
            with mock.patch('serial.Serial', FakeNexStar), \
                    mock.patch('serial.tools.list_ports.comports', fake_comports), quiet_thread_errors():
                scenario(impl.Mount, rec)
            results.append((bytes(FakeNexStar.written), rec.trace,
                            (FakeNexStar.alt, FakeNexStar.azi, dict(FakeNexStar.rate))))
        (old_bytes, old_trace, old_state), (new_bytes, new_trace, new_state) = results
        self.assertEqual(new_trace, old_trace)
        self.assertEqual(new_bytes, old_bytes)
        self.assertEqual(new_state, old_state)
        self.assertTrue(old_bytes or scenario.__name__ == 'no_traffic')
        return old_trace

    def test_connect_rates_stop(self):
        def scenario(Mount, rec):
            m = Mount(model='celestron', identity=0)
            rec('identity', lambda: m.identity)
            rec('is_init', lambda: m.is_init)
            rec('state', lambda: dict(m.state_cache))
            rec('position', m.get_alt_az)
            for rates in ((1.25, -2.5), (-0.001, 3.99), (0, 0), (4.0, -4.0), (1e-5, -1e-5), (-3.3, 0.7), (0.12345, -2.71828)):
                rec('rate ' + str(rates), lambda: m.set_rate_alt_az(*rates))
                rec('state', lambda: dict(m.state_cache))
            rec('rate too fast', lambda: m.set_rate_alt_az(4.01, 0))
            rec('rate too fast', lambda: m.set_rate_alt_az(-4.5, 0))
            rec('is_moving', lambda: m.is_moving)
            rec('stop', m.stop)
            rec('deinitialize', m.deinitialize)
            rec('is_init', lambda: m.is_init)
            rec('state', lambda: m.state_cache)
        self.run_both(scenario)

    def test_positions_and_wrapping(self):
        def scenario(Mount, rec):
            m = Mount(model='celestron', identity='/dev/ttyFAKE0')
            for alt, azi in ((0, 0), (-5, 190), (89.9999, 359.9999), (180, 180), (45.123456, -170), (370, -720)):
                FakeNexStar.alt, FakeNexStar.azi = alt, azi
                rec('position ' + str((alt, azi)), m.get_alt_az)
            m.zero_altitude = 90
            rec('zero 90', m.get_alt_az)
            m.zero_altitude = -2.5
            rec('zero -2.5', m.get_alt_az)
            m.deinitialize()
        self.run_both(scenario)

    def test_goto_with_mount_controller(self):
        def scenario(Mount, rec):
            m = Mount(model='celestron', identity=0)
            m.zero_altitude = 5
            for alt, azi in ((30, -40), (0, 0), (85, 179.5), (-4, -180)):
                rec('goto ' + str((alt, azi)), lambda: m.move_to_alt_az(alt, azi, rate_control=False))
                rec('position', m.get_alt_az)
            m.home_alt_az = (12, 34)
            rec('home', lambda: m.move_home(rate_control=False))
            rec('position', m.get_alt_az)
            rec('wait', m.wait_for_move_to)
            m.deinitialize()
        self.run_both(scenario)

    def test_rate_controlled_slews(self):
        def scenario(Mount, rec):
            m = Mount(model='celestron', identity=0)
            for alt, azi in ((15, -5), (-3, 170), (60, -175), (60, -175)):
                rec('slew ' + str((alt, azi)), lambda: m.move_to_alt_az(alt, azi))
                rec('position', m.get_alt_az)
                rec('state', lambda: dict(m.state_cache))
            m.max_rate = 1.5
            rec('slow slew', lambda: m.move_to_alt_az(20, 30))
            rec('position', m.get_alt_az)
            rec('home', m.move_home)
            rec('position', m.get_alt_az)
            m.deinitialize()
        trace = self.run_both(scenario)
        self.assertEqual(trace[0], ('slew (15, -5)', ('ok', None)))

    def test_non_blocking_slew_then_stop(self):
        def scenario(Mount, rec):
            m = Mount(model='celestron', identity=0)
            FakeNexStar.step_time = 0  # Mount doesn't move, so the slew never finishes on its own
            rec('slew', lambda: m.move_to_alt_az(40, 40, block=False))
            rec('is_moving', lambda: m.is_moving)
            rec('stop', m.stop)
            rec('is_moving', lambda: m.is_moving)
            m.deinitialize()
        # Only compare the trace and the end state: the number of commands sent before stop() depends on timing
        for impl in (OLD, NEW):
            FakeNexStar.reset()
            rec = Recorder()
            with mock.patch('serial.Serial', FakeNexStar), \
                    mock.patch('serial.tools.list_ports.comports', fake_comports):
                scenario(impl.Mount, rec)
            self.assertEqual(rec.trace, [('slew', ('ok', None)), ('is_moving', ('ok', True)),
                                         ('stop', ('ok', None)), ('is_moving', ('ok', False))])
            self.assertTrue(bytes(FakeNexStar.written).endswith(bytes([80, 3, 17, 6, 0, 0, 0, 0,
                                                                        80, 3, 16, 6, 0, 0, 0, 0])))

    def test_settings(self):
        def scenario(Mount, rec):
            m = Mount(model='celestron', identity=0)
            for name in ('home_alt_az', 'max_rate', 'alt_limit', 'azi_limit', 'zero_altitude'):
                rec('default ' + name, lambda: getattr(m, name))
            rec('properties', lambda: sorted(m.available_properties))
            for name, value in (('home_alt_az', 7), ('home_alt_az', [1, '2']), ('max_rate', 2),
                                ('max_rate', (1, 3.5)), ('alt_limit', (0, None)), ('alt_limit', None),
                                ('alt_limit', 5), ('azi_limit', [-90, 90]), ('azi_limit', (None, 1)),
                                ('zero_altitude', '3.5')):
                rec('set ' + name + ' ' + repr(value), lambda: setattr(m, name, value))
                rec('get ' + name, lambda: getattr(m, name))
            rec('rate within max', lambda: m.set_rate_alt_az(0.9, 0.9))
            rec('alt rate above max', lambda: m.set_rate_alt_az(1.1, 0))
            m.alt_limit = (10, 80)
            m.azi_limit = (-90, 90)
            for alt, azi in ((5, 0), (85, 0), (20, -100), (20, 100)):
                rec('slew outside limits ' + str((alt, azi)), lambda: m.move_to_alt_az(alt, azi))
            m.deinitialize()
        self.run_both(scenario)

    def test_connection_errors(self):
        def scenario(Mount, rec):
            rec('bad port', lambda: Mount(model='celestron', identity='/dev/ttyNONE'))
            rec('bad index', lambda: Mount(model='celestron', identity=5))
            rec('bad identity type', lambda: Mount(model='celestron', identity=1.5))
            m = Mount(model='celestron', identity=0)
            rec('change identity', lambda: setattr(m, 'identity', 0))
            rec('initialise twice', m.initialize)
            FakeNexStar.silent = True
            rec('rate, no answer', lambda: m.set_rate_alt_az(1, 1))
            rec('goto, no answer', lambda: m.move_to_alt_az(1, 1, rate_control=False))
            FakeNexStar.silent = False
            rec('position, answering again', m.get_alt_az)
            m.deinitialize()
            rec('not initialised', m.get_alt_az)
            rec('deinitialise twice', m.deinitialize)
        self.run_both(scenario)


@unittest.skipIf(reference is None, 'reference pypogs code not available from git')
class TestCameraEquivalence(unittest.TestCase):
    """The Point Grey camera: compare the PySpin calls, return values, errors and delivered images."""

    READS = {'get', 'IsAvailable', 'IsWritable', ('call', 'IsInitialized'), ('call', 'IsValid')}

    def run_both(self, scenario):
        results = []
        for impl in (OLD, NEW):
            fake = fake_pyspin.install()
            self.addCleanup(fake_pyspin.uninstall)
            rec = Recorder()
            with quiet_thread_errors():
                scenario(impl.Camera, rec, fake)
            commands = [entry for entry in fake.log if entry[0] not in self.READS and entry[:2] not in self.READS]
            nodes = {serial: dict(cam.nodes) for serial, cam in fake.cameras.items()}
            results.append((commands, nodes, rec.trace))
        (old_commands, old_nodes, old_trace), (new_commands, new_nodes, new_trace) = results
        self.assertEqual(new_trace, old_trace)
        self.assertEqual(new_commands, old_commands)
        self.assertEqual(new_nodes, old_nodes)
        self.assertTrue(any(entry[0] == 'set' for entry in old_commands))
        return old_trace

    def test_connect_and_settings(self):
        def scenario(Camera, rec, fake):
            c = Camera(model='ptgrey', identity=123, name='Cam')
            rec('identity', lambda: c.identity)
            rec('is_init', lambda: c.is_init)
            rec('properties', lambda: sorted(c.available_properties))
            for name in ('flip_x', 'flip_y', 'rotate_90', 'plate_scale', 'rotation', 'binning', 'size_readout',
                         'frame_rate_auto', 'frame_rate', 'gain_auto', 'gain', 'exposure_time_auto',
                         'exposure_time', 'frame_rate_limit', 'gain_limit', 'exposure_time_limit', 'size_max'):
                rec('get ' + name, lambda: getattr(c, name))
            for name, value in (('frame_rate_auto', False), ('frame_rate', 25), ('frame_rate', 500),
                                ('frame_rate_auto', True), ('frame_rate', '12.5'),
                                ('gain_auto', True), ('gain', 6), ('gain', 99),
                                ('exposure_time_auto', False), ('exposure_time', 0.5), ('exposure_time', 5000),
                                ('exposure_time_auto', True), ('exposure_time', 20),
                                ('plate_scale', 2.5), ('rotation', -3), ('flip_x', 1), ('flip_y', 0),
                                ('rotate_90', 3.0)):
                rec('set ' + name + ' ' + repr(value), lambda: setattr(c, name, value))
                rec('get ' + name, lambda: getattr(c, name))
            fake.cameras['123'].not_writable.add('Gain')
            rec('gain not writable', lambda: setattr(c, 'gain', 1))
            c.deinitialize()
            rec('is_init', lambda: c.is_init)
        self.run_both(scenario)

    def test_binning_and_readout(self):
        def scenario(Camera, rec, fake):
            c = Camera(model='ptgrey', identity='123')
            c.plate_scale = 1.5
            for size in ((1024, 768), 512, (1001, 767), (4000, 10)):
                rec('readout ' + str(size), lambda: setattr(c, 'size_readout', size))
                rec('readout', lambda: c.size_readout)
                rec('offsets', lambda: (fake.cameras['123'].nodes['OffsetX'], fake.cameras['123'].nodes['OffsetY']))
            c.size_readout = (1024, 768)
            for binning in (2, 4, 3, 1):
                rec('binning ' + str(binning), lambda: setattr(c, 'binning', binning))
                rec('binning', lambda: c.binning)
                rec('readout', lambda: c.size_readout)
                rec('plate scale', lambda: c.plate_scale)
            c.start()
            rec('binning while running', lambda: setattr(c, 'binning', 2))
            rec('still running', lambda: c.is_running)
            c.stop()
            c.deinitialize()
        self.run_both(scenario)

    def test_acquisition_and_images(self):
        def scenario(Camera, rec, fake):
            fake.image_on_start = False  # Images are sent by the test
            c = Camera(model='ptgrey', identity='123')
            cam = fake.cameras['123']
            images = []
            callback = lambda image, timestamp, *args, **kwargs: images.append(image.copy())
            c.add_event_callback(callback)
            rec('latest, not running', c.get_latest_image)
            rec('start', c.start)
            rec('running', lambda: c.is_running)
            rec('start again', c.start)
            raw = np.arange(12, dtype=np.uint16).reshape(3, 4)
            for flip_x, flip_y, rot in ((False, False, 0), (True, False, 0), (False, True, 1), (True, True, 3)):
                c.flip_x, c.flip_y, c.rotate_90 = flip_x, flip_y, rot
                img = cam.send_image(raw)
                rec('released', lambda: img.released)
                rec('latest', c.get_latest_image)
            rec('callback images', lambda: [i.tolist() for i in images])
            c.remove_event_callback(callback)
            logging.disable(logging.WARNING)  # Both versions log the failed removal as a warning
            rec('remove again', lambda: c.remove_event_callback(callback))
            logging.disable(logging.INFO)
            cam.send_image(raw)
            rec('callback count', lambda: len(images))
            rec('stop', c.stop)
            rec('running', lambda: c.is_running)
            rec('stop again', c.stop)
            fake.image_on_start = True
            rec('next image, not running', lambda: c.get_next_image(timeout=2))
            rec('running', lambda: c.is_running)
            c.deinitialize()
        self.run_both(scenario)

    def test_connection_errors(self):
        def scenario(Camera, rec, fake):
            rec('unknown serial', lambda: Camera(model='ptgrey', identity='999'))
            c = Camera(model='ptgrey', identity='123')
            rec('second user of the same camera', lambda: Camera(model='ptgrey', identity='123'))
            rec('change identity', lambda: setattr(c, 'identity', '123'))
            rec('initialise twice', c.initialize)
            c.deinitialize()
            rec('deinitialise twice', c.deinitialize)
            rec('not initialised', lambda: c.exposure_time)
        self.run_both(scenario)


@unittest.skipIf(reference is None, 'reference pypogs code not available from git')
class TestIntendedDifferences(unittest.TestCase):
    """Each deliberate change, showing the original behaviour and the new one."""

    def setUp(self):
        FakeNexStar.reset()
        for p in (mock.patch('serial.Serial', FakeNexStar),
                  mock.patch('serial.tools.list_ports.comports', fake_comports)):
            p.start()
            self.addCleanup(p.stop)

    def test_azimuth_rate_checked_against_azimuth_max_rate(self):
        for impl, expected in ((OLD, ('error', 'ValueError')), (NEW, ('ok', None))):
            m = impl.Mount(model='celestron', identity=0)
            m.max_rate = (1, 3)
            self.assertEqual(outcome(lambda: m.set_rate_alt_az(0, 2)), expected)
            m.deinitialize()

    def test_azi_limit_can_be_cleared(self):
        for impl, expected in ((OLD, ('error', 'AssertionError')), (NEW, ('ok', None))):
            m = impl.Mount(model='celestron', identity=0)
            self.assertEqual(outcome(lambda: setattr(m, 'azi_limit', None)), expected)
            self.assertEqual(m.azi_limit, (None, None))
            m.deinitialize()

    def test_mount_auto_init_false(self):
        for impl, expected in ((OLD, True), (NEW, False)):
            m = impl.Mount(model='celestron', identity=0, auto_init=False)
            self.assertEqual(m.is_init, expected)
            if m.is_init:
                m.deinitialize()

    def test_rate_limit(self):
        # pypogs allowed max_rate above the 16-bit protocol limit, and the rate then wrapped around
        old = OLD.Mount(model='celestron', identity=0)
        old.max_rate = 5
        FakeNexStar.written = bytearray()
        old.set_rate_alt_az(4.6, 0)
        self.assertLess(FakeNexStar.rate[17], 0.1)  # 4.6 deg/s became 0.0125 deg/s
        old.deinitialize()
        new = NEW.Mount(model='celestron', identity=0)
        with self.assertRaises(ValueError):
            new.max_rate = 5
        new.deinitialize()

    def test_mount_property_order(self):
        old = OLD.Mount(model='celestron', identity=0)
        new = NEW.Mount(model='celestron', identity=0)
        self.assertEqual(old.available_properties[0], 'zero_altitude')
        self.assertEqual(new.available_properties[-1], 'zero_altitude')
        self.assertEqual(sorted(old.available_properties), sorted(new.available_properties))
        old.deinitialize()
        new.deinitialize()

    def test_mount_not_answering(self):
        # pypogs: reading the position failed with TypeError (the alignment routine only catches AssertionError),
        # and is_moving answered True, so waiting for a move ran into its timeout. Now both raise AssertionError.
        for impl, expected in ((OLD, (('error', 'TypeError'), ('ok', True))),
                               (NEW, (('error', 'AssertionError'), ('error', 'AssertionError')))):
            FakeNexStar.reset()
            m = impl.Mount(model='celestron', identity=0)
            FakeNexStar.silent = True
            with quiet_thread_errors():
                self.assertEqual((outcome(m.get_alt_az), outcome(lambda: m.is_moving)), expected)
            FakeNexStar.silent = False
            m.deinitialize()

    def test_unknown_model(self):
        for impl, expected in ((OLD, ('error', 'AssertionError')), (NEW, ('error', 'ValueError'))):
            self.assertEqual(outcome(lambda: impl.Mount(model='nexstar', identity=0)), expected)
            self.assertEqual(outcome(lambda: impl.Camera(model='zwo', identity='1')), expected)

    def test_model_is_required(self):
        old = OLD.Camera(model=None)  # An empty camera, unusable until a model is set
        self.assertIsNone(old.model)
        with self.assertRaisesRegex(ValueError, 'model must be given'):
            NEW.Camera(model=None)

    def test_image_timestamps_are_timezone_aware(self):
        stamps = {}
        for label, impl in (('old', OLD), ('new', NEW)):
            fake = fake_pyspin.install()
            self.addCleanup(fake_pyspin.uninstall)
            fake.image_on_start = False
            c = impl.Camera(model='ptgrey', identity='123')
            c.add_event_callback(lambda image, timestamp: stamps.__setitem__(label, timestamp))
            c.start()
            fake.cameras['123'].send_image()
            c.stop()
            c.deinitialize()
        self.assertIsNone(stamps['old'].tzinfo)
        self.assertEqual(stamps['new'].utcoffset().total_seconds(), 0)


if __name__ == '__main__':
    unittest.main()
