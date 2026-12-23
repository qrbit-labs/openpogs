"""Tests of the plain-words status (openpogs.status) and of the GUI's window. The window tests need a display and are
skipped without one."""

import logging
import tempfile
import time
import tkinter as tk
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from astropy.time import Time

import openpogs
from openpogs import gui
from openpogs.sim.clock import clock
from openpogs.status import StatusWatcher, format_duration, get_status, highest_altitude

logging.disable(logging.WARNING)  # Keep test output readable

LOCATION = (37.98, 23.73, 100)
PASS_TIME = datetime(2026, 10, 17, 7, 35, 0, tzinfo=timezone.utc)  # 30 s before a 58 degree culmination
TLE = ('1 25544U 98067A   26290.50000000  .00010000  00000+0  18000-3 0  9990',
       '2 25544  51.6400 120.0000 0004000  90.0000 270.0000 15.50000000400000')
NO_STATE = {'mode': None, 'ct_rmse': None, 'ft_rmse': None}


def wait_until(condition, timeout=5):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if condition():
            return True
        time.sleep(.02)
    return False


class SystemTestCase(unittest.TestCase):
    """A System in a temporary folder, at the time of a pass."""
    def setUp(self):
        clock.set_time(PASS_TIME)
        self.addCleanup(clock.reset)
        patch = clock.patch_astropy()
        patch.__enter__()
        self.addCleanup(patch.__exit__, None, None, None)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.system = openpogs.System(data_folder=self.folder, debug_folder=self.folder)
        self.addCleanup(self.system.deinitialize)

    def make_ready(self):
        self.system.add_mount(model='sim', identity='mount')
        self.system.alignment.set_location_lat_lon(*LOCATION)
        self.system.alignment.set_alignment_enu()

    def set_target(self, start=None, end=None):
        """Set the satellite, with start and end in seconds from the time of the pass."""
        times = (None if t is None else Time(PASS_TIME + timedelta(seconds=t)) for t in (start, end))
        self.system.target.set_target_from_tle(TLE, *times)
        self.system.target.name = 'ISS'

    def assertStatus(self, text, level, can_start, kstars=None):
        status = get_status(self.system, kstars)
        self.assertIn(text, status.text)
        self.assertEqual((status.level, status.can_start), (level, can_start), status.text)


class TestStatus(SystemTestCase):
    def test_format_duration(self):
        for seconds, text in ((-3, '0:00'), (9.6, '0:10'), (250, '4:10'), (3850, '1:04:10')):
            self.assertEqual(format_duration(seconds), text)

    def test_setup_steps(self):
        self.assertStatus('No mount', 'todo', False)
        mount = self.system.add_mount(model='sim', identity='mount')
        self.assertStatus('No location', 'todo', False)
        self.system.alignment.set_location_lat_lon(*LOCATION)
        self.assertStatus('not aligned', 'todo', False)
        self.system.alignment.set_alignment_enu()
        self.assertStatus('Choose a target', 'todo', False)
        self.assertNotIn('KStars', get_status(self.system).text)
        self.assertStatus('Track satellite', 'todo', False, kstars=object())
        mount.deinitialize()
        self.assertStatus('The mount is not ready', 'todo', False)

    def test_before_and_after_pass(self):
        self.make_ready()
        self.set_target(250, 400)
        self.assertStatus('ISS arrives in 4:', 'ready', True)
        self.set_target(-10, 100)
        self.assertStatus('ISS is up for another 1:', 'ready', True)
        self.set_target(-100, -10)
        self.assertStatus('is over', 'todo', False)
        self.set_target()
        self.assertStatus('ISS is up. Click Start', 'ready', True)
        clock.set_time(PASS_TIME + timedelta(minutes=40))
        self.assertStatus('below the horizon', 'ready', True)

    def test_while_tracking(self):
        self.make_ready()
        self.set_target(60, 200)
        loop = self.system.control_loop_thread
        with mock.patch.object(type(loop), 'is_running', True):
            loop._state_cache = dict(NO_STATE)
            self.assertStatus('In position. ISS arrives in', 'busy', False)
            loop._slewing_to_start = True
            self.assertStatus('Moving the telescope', 'busy', False)
            loop._slewing_to_start = False
            loop._state_cache = dict(NO_STATE, mode='OL')
            self.assertStatus('Following the predicted path of ISS', 'busy', False)
            self.assertNotIn('coarse', get_status(self.system).text)  # There is no coarse camera
            loop._state_cache = dict(NO_STATE, mode='CCL', ct_rmse=12.34)
            self.assertStatus('coarse camera, 12.3″ off', 'locked', False)
            loop._state_cache = dict(NO_STATE, mode='CTFSP', ct_rmse=12.34)
            self.assertStatus('spiral', 'busy', False)
            loop._state_cache = dict(NO_STATE, mode='FCL', ct_rmse=12.34)  # No fine error yet
            self.assertEqual(get_status(self.system).text, 'Tracking ISS with the fine camera')

    def test_highest_altitude(self):
        self.make_ready()
        self.assertIsNone(highest_altitude(self.system))
        self.set_target()
        self.assertIsNone(highest_altitude(self.system))
        self.set_target(-100, 200)
        self.assertAlmostEqual(highest_altitude(self.system), 58, delta=1)

    def test_name_is_of_current_target(self):
        self.set_target()
        self.assertEqual(self.system.target.name, 'ISS')
        self.system.target.set_target_from_ra_dec(10, 20)
        self.assertIsNone(self.system.target.name)


class TestStatusWatcher(SystemTestCase):
    def setUp(self):
        super().setUp()
        self.make_ready()
        self.set_target(60, 200)
        self.mount, self.watcher = self.system.mount, StatusWatcher(self.system)

    def test_moving(self):
        self.mount.move_to_alt_az(40, 90, block=False)
        self.watcher.read_mount()
        status = self.watcher.get_status()
        self.assertEqual((status.text, status.can_start), ('The telescope is moving', False))
        self.mount.stop()
        self.watcher.read_mount()
        self.assertTrue(self.watcher.get_status().can_start)

    def test_reads_position(self):
        self.mount.set_position(30, 40)
        self.watcher.start()
        self.addCleanup(self.watcher.stop)
        self.assertTrue(wait_until(lambda: abs(self.mount.state_cache['alt'] - 30) < .01))

    def test_mount_does_not_answer(self):
        with mock.patch.object(type(self.mount), '_get_alt_az', side_effect=AssertionError('no reply')):
            failures = self.watcher.read_mount()
            self.assertEqual(self.watcher.get_status().level, 'ready')  # Once is not a failure
            self.watcher.read_mount(failures)
        self.assertEqual(self.watcher.get_status().text, 'The mount does not answer: no reply')
        self.system.clear_mount()
        self.assertIn('No mount', self.watcher.get_status().text)

    def test_leaves_mount_alone_while_tracking_or_aligning(self):
        with mock.patch.object(self.mount, 'get_alt_az') as read:
            with mock.patch.object(type(self.system.control_loop_thread), 'is_running', True):
                self.watcher.read_mount()
            with mock.patch.object(type(self.system), 'is_aligning', True):
                self.watcher.read_mount()
                self.assertIn('Aligning on the stars', self.watcher.get_status().text)
        read.assert_not_called()


class TestFailedTracking(SystemTestCase):
    def test_error_is_shown_and_mount_stopped(self):
        self.make_ready()
        self.set_target()
        self.system.mount.set_position(*self.system.get_alt_az_of_target()[0])
        loop = self.system.control_loop_thread
        with mock.patch.object(type(self.system.mount), 'set_rate_alt_az',
                               side_effect=[AssertionError('Mount is gone')] + [None] * 9), \
                mock.patch.object(self.system.mount, 'stop', wraps=self.system.mount.stop) as stop, \
                mock.patch('threading.excepthook'):
            self.system.start_tracking()
            self.assertTrue(wait_until(lambda: not loop.is_running))
        self.assertEqual(str(loop.error), 'Mount is gone')
        self.assertEqual(stop.call_count, 2)
        self.assertStatus('Tracking stopped: Mount is gone', 'error', True)
        self.set_target(60, 200)  # Another target: the error is not about this one
        self.assertStatus('ISS arrives in', 'ready', True)

    def test_new_tracking_does_not_show_old_mode(self):
        self.make_ready()
        self.set_target(60, 200)
        loop = self.system.control_loop_thread
        loop._state_cache = dict(NO_STATE, mode='FCL')
        self.system.start_tracking()
        try:
            self.assertIsNone(loop.state_cache['mode'])
        finally:
            self.system.stop()


class TestWindow(SystemTestCase):
    def setUp(self):
        super().setUp()
        try:
            tk.Tk().destroy()
        except tk.TclError as err:
            self.skipTest('No display: {}'.format(err))

    def open(self, kstars=None):
        with mock.patch.object(tk.Tk, 'mainloop'):
            window = openpogs.GUI(self.system, 50, debug_folder=self.folder, kstars=kstars)
        self.addCleanup(window.__del__)
        window.root.update()
        return window

    def test_start_button_follows_status(self):
        window = self.open()
        button, message = window.tracking_control_frame.start_button, window.message_frame.message_label
        self.assertTrue(button.instate(['disabled']))
        self.assertIn('No mount', message['text'])
        self.assertEqual(window.hardware_frame.mount_button['text'], 'Mount\n(None)')
        self.make_ready()
        self.set_target(250, 400)
        self.assertTrue(wait_until(lambda: window.root.update() or (button.instate(['!disabled'])
                                                                    and 'ISS arrives in' in message['text'])))
        self.assertEqual(window.hardware_frame.mount_button['text'], 'Mount\n(Ready)')
        self.assertIn('Arrives in', window.target_frame.status_label['text'])
        self.assertIn('Highest', window.target_frame.status_label['text'])

    def test_kstars_connection(self):
        kstars = SimpleNamespace(is_connected=False, kstars_location=None, location_distance=None, clock_error=None)
        window = self.open(kstars)
        self.assertEqual(window.kstars_frame.button['text'], 'Open KStars')
        kstars.is_connected = True
        window.message_frame.update()
        self.assertEqual(window.kstars_frame.button['text'], 'KStars connected')

    def test_details_and_advanced_are_hidden_until_opened(self):
        window = self.open()
        for frame, content in ((window.status_frame.details_frame, window.status_frame.status_label),
                               (window.advanced_frame, window.control_prop_frame)):
            self.assertFalse(content.winfo_ismapped())
            frame.button.invoke()
            window.root.update()
            self.assertTrue(content.winfo_ismapped())
            frame.button.invoke()
            window.root.update()
            self.assertFalse(content.winfo_ismapped())
        window.status_frame.details_frame.button.invoke()
        window.advanced_frame.button.invoke()  # Closes the other one
        window.root.update()
        self.assertFalse(window.status_frame.status_label.winfo_ismapped())
        self.assertTrue(window.control_prop_frame.winfo_ismapped())

    def test_auto_camera(self):
        self.make_ready()
        coarse = self.system.add_coarse_camera(model='sim', identity='coarse')
        fine = self.system.add_fine_camera(model='sim', identity='fine')
        live = self.open().live_frame
        live.stop()
        self.assertEqual(live.shown_camera, gui.NONE)
        self.assertFalse(coarse.is_running or fine.is_running)  # The window doesn't start cameras by itself
        loop = self.system.control_loop_thread
        with mock.patch.object(type(coarse), 'is_running', True), mock.patch.object(type(loop), 'is_running', True):
            def shown(mode):
                loop._state_cache = dict(NO_STATE, mode=mode)
                live.shown_camera = live._auto_camera()
                return live.shown_camera
            self.assertEqual(shown('OL'), gui.COARSE_CCL)
            self.assertEqual(shown('FCL'), gui.FINE_FCL)
            self.assertEqual(shown('CCL'), gui.FINE_FCL)  # Lost for a moment
            live._last_fine_time -= 4
            self.assertEqual(shown('CCL'), gui.COARSE_CCL)
            live.add_offset_variable.set(True)
            self.assertEqual(shown('FCL'), gui.COARSE_CCL)  # Doesn't change under the operator's next click
        live.camera_variable.set(gui.FINE_FCL)
        live.update()
        self.assertEqual(live.shown_camera, gui.FINE_FCL)


if __name__ == '__main__':
    unittest.main()
