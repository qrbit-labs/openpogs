"""Tests of the plain-words status (openpogs.status) and of the GUI's window. The window tests need a display and are
skipped without one."""

import gc
import logging
import tempfile
import time
import tkinter as tk
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from astropy.time import Time

import openpogs
from openpogs import error_graph, gui, settings_form
from openpogs.error_graph import get_lines, get_scale
from openpogs.sim.clock import clock
from openpogs.gui import format_azimuth
from openpogs.status import Status, StatusWatcher, format_duration, get_status, highest_altitude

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


class WindowTestCase(SystemTestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        # Else a thread of a later test may delete what is left of the windows, and Tkinter waits a second for each
        # variable that is deleted outside the main thread
        gc.collect()

    def setUp(self):
        super().setUp()
        gc.collect()  # The window of the previous test
        try:
            tk.Tk().destroy()
        except tk.TclError as err:
            self.skipTest('No display: {}'.format(err))

    def open(self, kstars=None):
        with mock.patch.object(tk.Tk, 'mainloop'):
            window = openpogs.GUI(self.system, 50, debug_folder=self.folder, kstars=kstars,
                                  profile_folder=self.folder / 'profiles')
        self.addCleanup(window.__del__)
        window.root.update()
        return window


class TestWindow(WindowTestCase):
    def test_start_button_follows_status(self):
        window = self.open()
        button, message = window.tracking_control_frame.start_button, window.message_frame.message_label
        self.assertTrue(button.instate(['disabled']))
        self.assertIn('No mount', message['text'])
        self.assertEqual(window.hardware_frame.buttons['mount']['text'], 'Mount\nNot connected')
        self.make_ready()
        self.set_target(250, 400)
        self.assertTrue(wait_until(lambda: window.root.update() or (button.instate(['!disabled'])
                                                                    and 'ISS arrives in' in message['text'])))
        self.assertEqual(window.hardware_frame.buttons['mount']['text'], 'Mount\nConnected')
        self.assertEqual(window.readout_frame.names[1]['text'], 'Arrives in')
        self.assertIn('Highest', window.target_frame.status_label['text'])

    def test_stop_button_is_red_only_if_something_moves(self):
        window = self.open()
        frame = window.tracking_control_frame
        loop = type(self.system.control_loop_thread)

        def shown(level, is_running=False, text=''):
            status = Status(text, level, False)
            with mock.patch.object(window.watcher, 'get_status', return_value=status), \
                    mock.patch.object(loop, 'is_running', is_running):
                frame._show()
            self.assertTrue(frame.stop_button.instate(['!disabled']))
            return frame.stop_button['text'], str(frame.stop_button['style'])
        idle, stop = 'idle.TButton', 'stop.TButton'
        self.assertEqual(shown('todo'), ('Stop', idle))
        self.assertEqual(shown('ready'), ('Stop', idle))
        self.assertEqual(shown('busy'), ('Stop', stop))  # Moving to a position, or aligning
        self.assertEqual(shown('locked', is_running=True), ('Stop Tracking', stop))
        with mock.patch.object(loop, 'error', AssertionError('No camera')):
            self.assertEqual(shown('error', text=get_status(self.system).text), ('Stop', idle))
        self.assertEqual(shown('error', text=get_status(self.system, mount_error='No reply').text), ('Stop', stop))
        with mock.patch.object(window.watcher, 'get_status', side_effect=RuntimeError):
            frame._show()
        self.assertEqual(str(frame.stop_button['style']), stop)

    def test_readout(self):
        self.make_ready()
        self.set_target(250, 400)
        window = self.open()
        frame = window.readout_frame
        frame.update()
        self.assertEqual([label['text'] for label in frame.names], ['', 'Arrives in'])  # No error if not tracking
        self.assertRegex(frame.values[1]['text'], r'^4:\d\d$')
        loop, state = self.system.control_loop_thread, {'mode': 'FCL'}
        self.system.target.clear_start_end_time()
        frame.update()
        self.assertEqual([label['text'] for label in frame.names + frame.values], [''] * 4)
        with mock.patch.object(type(loop), 'is_running', True):
            frame.update()
            self.assertEqual([label['text'] for label in frame.values], ['\u2013', 'No end'])
        self.set_target(-10, 100)
        with mock.patch.object(type(loop), 'is_running', True), mock.patch('openpogs.gui.tracking_error') as error, \
                mock.patch.object(type(loop), 'state_cache', state):
            error.return_value = 2.34
            frame.update()
            self.assertEqual((frame.names[1]['text'], frame.values[0]['text']), ('Time left', '2.3\u2033'))
            green = str(frame.values[0]['foreground'])
            state['mode'] = 'OL'  # On the predicted path: the camera doesn't confirm the error
            frame.update()
            self.assertNotEqual(str(frame.values[0]['foreground']), green)
            error.return_value = 7200
            frame.update()
            self.assertEqual(frame.values[0]['text'], '2.0\N{DEGREE SIGN}')

    def test_details_have_all_values(self):
        self.make_ready()
        frame = self.open().status_frame
        loop = self.system.control_loop_thread
        self.assertEqual(set(loop.state_cache) - {'mode'} | {'alt_rate', 'azi_rate'}, set(frame.detail_labels))
        self.assertEqual(frame.detail_labels['ct_has_track']['text'], '\u2013')
        state = dict(loop.state_cache, ct_has_track=False, ft_has_track=True, ft_track_azi=-2.345, ft_search_x=-3,
                     ft_search_y=1, freq=np.float64(9.96))
        with mock.patch.object(type(loop), 'state_cache', state):
            frame.update()
        self.assertEqual([frame.detail_labels[key]['text'] for key in ('ct_has_track', 'ft_has_track', 'ft_track_azi',
                                                                      'freq', 'alt_rate')],
                         ['No', 'Yes', '-2.3', '10.0', '0.000'])
        columns = [frame.detail_labels[key].grid_info()['column'] for key in ('ft_track_alt', 'ft_search_y',
                                                                            'ft_track_azi', 'ft_search_x')]
        self.assertEqual(columns, [1, 1, 2, 2])  # Up and right in the image

    def test_azimuth_is_shown_as_in_kstars(self):
        self.assertEqual([format_azimuth(a) for a in (-106, 0, 359.97, -.01)],
                         [a + '\N{DEGREE SIGN}' for a in ('254.0', '0.0', '0.0', '0.0')])

    def test_camera_tools(self):
        window = self.open()
        live = window.live_frame
        window.root.update()
        self.assertFalse(live.bottom_frame2.winfo_ismapped())
        live.tools_button.invoke()
        window.root.update()
        self.assertTrue(live.bottom_frame2.winfo_ismapped())
        live.add_offset_variable.set(True)
        live.tools_button.invoke()  # Hidden tools must not wait for a click
        window.root.update()
        self.assertFalse(live.bottom_frame2.winfo_ismapped())
        self.assertFalse(live.add_offset_variable.get())

    def test_kstars_connection(self):
        kstars = SimpleNamespace(is_connected=False, kstars_location=None, location_distance=None, clock_error=None)
        window = self.open(kstars)
        self.assertEqual(window.kstars_frame.button['text'], 'Open KStars')
        kstars.is_connected = True
        window.kstars_frame.update()
        self.assertEqual(window.kstars_frame.button['text'], 'KStars connected')
        self.assertFalse(window.kstars_frame.winfo_ismapped())  # Only if there is something to tell
        kstars.clock_error = 600
        window.kstars_frame.update()
        window.root.update()
        self.assertTrue(window.kstars_frame.winfo_ismapped())

    def test_details_and_advanced_are_hidden_until_opened(self):
        window = self.open()
        for frame, content in ((window.status_frame.details_frame, window.status_frame.detail_labels['freq']),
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
        self.assertFalse(window.status_frame.detail_labels['freq'].winfo_ismapped())
        self.assertTrue(window.control_prop_frame.winfo_ismapped())

    def test_auto_camera(self):
        self.make_ready()
        coarse = self.system.add_coarse_camera(model='sim', identity='coarse')
        fine = self.system.add_fine_camera(model='sim', identity='fine')
        live = self.open().live_frame
        live.stop()
        self.assertEqual(live.shown_camera, gui.COARSE_CCL)  # To see where the telescope points
        self.assertTrue(coarse.is_running)
        self.assertFalse(fine.is_running)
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

    def test_auto_starts_a_camera_once(self):
        self.make_ready()
        live = self.open().live_frame
        live.stop()
        live.update()
        self.assertEqual(live.canvas.itemcget(live.no_image_text, 'text'), 'No camera is connected')
        coarse = self.system.add_coarse_camera(model='sim', identity='coarse')
        with mock.patch.object(type(self.system.control_loop_thread), 'is_running', True):
            live.update()  # Tracking starts the cameras itself
            self.assertFalse(coarse.is_running)
        with mock.patch.object(coarse, 'start', side_effect=AssertionError('unplugged')) as start:
            for _ in range(3): live.update()
            start.assert_called_once()
        self.assertEqual(live.shown_camera, gui.NONE)
        self.system.clear_coarse_camera()
        coarse = self.system.add_coarse_camera(model='sim', identity='coarse')
        for _ in range(2):  # Again after tracking, which stops it
            live.update()
            self.assertTrue(coarse.is_running)
            live.update()
            coarse.stop()

    def test_camera_tools_say_what_a_click_does(self):
        self.make_ready()
        live = self.open().live_frame
        live.stop()
        live.update()
        tools = live.set_search_variable, live.add_offset_variable, live.set_goal_variable
        self.assertIn('Tick one', live.hint_label['text'])
        for tool in tools:
            tool.set(True)
            self.assertEqual([other.get() for other in tools], [other is tool for other in tools])  # One at a time
            self.assertIn('choose the coarse', live.hint_label['text'])
            for camera in (gui.COARSE_CCL, gui.FINE_FCL):
                live.shown_camera = camera
                live._show_hint()
                self.assertIn('Click', live.hint_label['text'])
            live.shown_camera = gui.NONE
        tool.set(False)
        self.assertIn('Tick one', live.hint_label['text'])

    def test_manual_control(self):
        self.make_ready()
        window = self.open()
        frame, mount = window.manual_control_frame, self.system.mount
        mount.set_position(35, -120)
        mount.get_alt_az()
        window.manual_frame.button.invoke()
        self.assertEqual(frame._get_typed(), ['35.00', '-120.00'])  # Not 0, 0: one click would go there
        frame.coord_variable.set(gui.ENU)
        self.assertEqual([round(float(text) % 360) for text in frame._get_typed()], [35, 240])
        frame.alt_spinbox.set('50')
        frame.coord_variable.set(gui.COMMAND)
        self.assertEqual(frame._get_typed()[0], '50')  # Typed
        with mock.patch.object(gui, 'ErrorPopup') as error, mock.patch.object(mount, 'move_to_alt_az') as move:
            frame.send_button_callback()
            self.assertEqual((move.call_args[0][0], round(move.call_args[0][1]) % 360), (50, 240))
            move.reset_mock()
            for text, message in (('x', 'has to be a number'), ('', 'has to be a number'), ('91', 'from 0 to 90')):
                frame.alt_spinbox.set(text)
                frame.send_button_callback()
                self.assertIn(message, str(error.call_args[0][1]))
            frame.alt_spinbox.set('50')
            with mock.patch.object(type(self.system.control_loop_thread), 'is_running', True):
                frame.send_button_callback()
            self.assertIn('Stop tracking', str(error.call_args[0][1]))
            move.assert_not_called()

    def test_check_alignment_button(self):
        window = self.open()
        button = window.alignment_frame.check_button
        self.assertTrue(button.instate(['disabled']))
        self.make_ready()
        window.alignment_frame.update()
        self.assertTrue(button.instate(['!disabled']))
        button.invoke()
        window.root.update()
        self.assertTrue(window.setup_window.pointing_window.winfo_viewable())
        self.assertFalse(window.setup_window.winfo_viewable())

    def test_image_stays_when_controls_scroll(self):
        window = self.open()
        window.root.geometry('{}x{}'.format(window.root.winfo_width(), window.root.minsize()[1] + 30))
        shown = []
        for _ in range(2):
            self.assertTrue(wait_until(lambda: window.root.update() or window.left_frame.is_scrolling
                                       == window.left_frame.scrollbar.winfo_ismapped()))
            shown.append((window.left_frame.is_scrolling, window.live_frame.winfo_rootx()))
            window.root.geometry('{}x{}'.format(window.root.winfo_width(), window.root.winfo_reqheight()))
            self.assertTrue(wait_until(lambda: window.root.update() or not window.left_frame.is_scrolling))
        self.assertEqual([is_scrolling for is_scrolling, _ in shown], [True, False])
        self.assertEqual(shown[0][1], shown[1][1])

    def test_resize(self):
        self.make_ready()
        self.system.add_coarse_camera(model='sim', identity='coarse')
        window = self.open()
        live = window.live_frame
        live.stop()
        live.camera_variable.set(gui.COARSE_CCL)
        image = np.zeros((100, 200), dtype='uint16')
        goals = []
        with mock.patch.object(type(self.system.coarse_camera), 'get_latest_image', return_value=image), \
                mock.patch.object(type(self.system.coarse_camera), 'is_running', True):
            smallest = window.root.minsize()
            for size in ('{}x{}'.format(smallest[0] + 150, smallest[1] + 300), '{}x{}'.format(*smallest)):
                window.root.geometry(size)
                self.assertTrue(wait_until(lambda: window.root.update() or '{}x{}'.format(
                    window.root.winfo_width(), window.root.winfo_height()) == size))
                live.update()
                width, height = live.canvas_size
                self.assertEqual(live.canvas_size, (live.canvas.winfo_width(), live.canvas.winfo_height()))
                self.assertAlmostEqual(live.image_scale, min(width / 200, height / 100))
                # The same place in the image, 50 pixels right of the middle, whatever the size
                live.set_goal_variable.set(True)
                live.click_canvas_callback(SimpleNamespace(x=width/2 + 50*live.image_scale, y=height/2))
                goals.append(self.system.coarse_track_thread.goal_x_y[0])
                self.assertLess(window.tracking_control_frame.winfo_y()
                                + window.tracking_control_frame.winfo_height(), window.root.winfo_height())
        scale = self.system.coarse_camera.plate_scale
        for goal in goals:
            self.assertAlmostEqual(goal, 50 * scale, delta=scale)
        self.assertTrue(window.left_frame.is_scrolling == window.left_frame.scrollbar.winfo_ismapped())

    def test_large_text(self):
        """On a high-resolution screen text has more pixels. The rest has to grow with it."""
        small = self.open().error_frame
        with mock.patch.object(error_graph, 'get_text_scale', return_value=2):
            large = error_graph.ErrorGraphFrame(small.master, self.system, small.logger)
        self.assertEqual(large.canvas.winfo_reqheight(), 2 * error_graph.ErrorGraphFrame.HEIGHT)

    def test_graph_grows_with_window(self):
        window = self.open()
        width, height = window.root.winfo_reqwidth(), window.root.winfo_reqheight()
        heights = []
        for extra in (0, 300):
            window.root.geometry('{}x{}'.format(width, height + extra))
            self.assertTrue(wait_until(lambda: window.root.update() or window.root.winfo_height() == height + extra))
            window.root.update()
            heights.append(window.error_frame.canvas.winfo_height())
        self.assertGreater(heights[1], heights[0] + 50)


class TestErrorGraph(SystemTestCase):
    def test_scale(self):
        history = [(0, 'OL', 4000, 0), (41, 'CCL', -90, None), (45, 'CCL', 5, 7), (50, 'CCL', None, None)]
        self.assertEqual(get_scale(history, 50), 100)  # Not the error before the mode changed
        self.assertEqual(get_scale(history, 62), 10)  # Nor from before the last 20 s

    def test_lines_have_gaps(self):
        history = [(0, 'OL', 1, 1), (1, 'OL', 2, 1), (2, 'CCL', 3, 1), (3, 'CCL', 4, 1), (4, 'CCL', None, None),
                   (5, 'CCL', 5, 1), (6, 'CCL', 6, 1)]
        self.assertEqual(get_lines(history, 2), [[(0, 1), (1, 2)], [(2, 3), (3, 4)], [(5, 5), (6, 6)]])

    def test_history_of_control_loop(self):
        self.make_ready()
        self.set_target()
        self.system.mount.set_position(*self.system.get_alt_az_of_target()[0])
        loop = self.system.control_loop_thread
        self.system.start_tracking()
        self.addCleanup(self.system.stop)
        self.assertTrue(wait_until(lambda: len(loop.error_history) > 3))
        state = loop.state_cache
        t, mode, alt, azi = loop.error_history[-1]
        self.assertEqual(mode, 'OL')
        self.assertLess(abs(azi), abs(state['err_azi']) + 1)
        self.system.stop()
        self.assertGreater(len(loop.error_history), 3)  # To look at afterwards


class TestSetup(WindowTestCase):
    """The Setup window, and profiles through it."""
    def setUp(self):
        super().setUp()
        self.make_ready()
        self.window = self.open()
        self.setup = self.window.setup_window
        patch = mock.patch.object(gui, 'ErrorPopup')
        self.errors = patch.start()
        self.addCleanup(patch.stop)

    def connect(self, role, identity, model='sim'):
        row = self.setup.rows[role]
        self.setup._set_entry(row.model, model)
        self.setup._set_entry(row.identity, identity)
        self.setup.connect_callback(role)

    def test_location_from_kstars(self):
        location = self.system.alignment.get_location_lat_lon_height
        server = mock.Mock(kstars_location=(40, -74, 10))
        with mock.patch.object(gui, 'read_kstars_location', return_value=(-33.9, 18.4, 25., 'Cape Town')) as read:
            self.setup.get_kstars_server = lambda: server
            self.setup.kstars_button.invoke()
            np.testing.assert_allclose(location(), (-33.9, 18.4, 25), atol=1e-6)
            self.assertEqual(self.setup.location_entries[0].get(), '-33.9')
            self.assertEqual(self.setup.message_label['text'], 'Location from KStars: Cape Town.')
            server.set_kstars_location.assert_called_once_with([-33.9, 18.4, 25.])
            with mock.patch.object(type(self.system.control_loop_thread), 'is_running', True):
                self.setup.kstars_button.invoke()
            self.assertIn('Stop tracking', str(self.errors.call_args[0][1]))
            read.side_effect = AssertionError('KStars does not answer')
            self.setup.kstars_button.invoke()  # Uses what it sent when it connected
            np.testing.assert_allclose(location(), (40, -74, 10), atol=1e-6)
            self.setup.get_kstars_server = lambda: None
            self.setup.kstars_button.invoke()
            self.assertIn('KStars is not open', str(self.errors.call_args[0][1]))
            np.testing.assert_allclose(location(), (40, -74, 10), atol=1e-6)

    def test_calibrate_cameras(self):
        for role in ('coarse', 'fine'):
            self.connect(role + '_camera', role)
        coarse, fine = self.system.coarse_camera, self.system.fine_camera
        self.setup.select('coarse_camera')
        self.setup.calibrate_callback()
        window = self.setup.calibration_window
        window.toggle_callback()
        self.assertIn('Set the star', window.message_label['text'])
        self.assertTrue(window.use_button.instate(['disabled']))

        def get_texts():
            return [label['text'] for label in window.table.winfo_children()]
        result = mock.Mock(rotation=9.44, plate_scale=4.81, is_mirrored=True)
        calibration = mock.Mock(is_running=True, progress='Measuring', error=None, coarse_goal=(28.2, 130.4),
                                cameras={'coarse_camera': result}, problems={'fine_camera': 'no star in the image'})
        with mock.patch.object(self.system, 'calibrate_cameras', return_value=calibration):
            window.toggle_callback()
        self.assertEqual((window.start_button['text'], window.message_label['text']), ('Stop', 'Measuring...'))
        window.toggle_callback()
        calibration.stop.assert_called_once_with()
        calibration.is_running = False
        window.update_progress()
        self.assertEqual(window.start_button['text'], 'Start')
        for text in ('9.4', '4.810', 'Mirrored, will be flipped', '28, 130', '0, 0'):
            self.assertIn(text, get_texts())
        self.assertIn('Fine camera not calibrated: no star in the image.', window.message_label['text'])
        self.assertEqual((coarse.rotation, fine.rotation), (0, 0))

        calibration.apply.side_effect = AssertionError('Calibrate again')
        window.use_callback()
        self.assertEqual(window.message_label['text'], 'Calibrate again')
        calibration.apply.side_effect = lambda: setattr(coarse, 'rotation', 9.44)
        window.use_callback()
        self.assertIn('used now', window.message_label['text'])
        self.assertEqual(get_texts(), [])
        self.assertEqual(self.setup.settings_form.fields['rotation']._get_shown(), ['9.44'])  # Else Set would undo it

        calibration.error = AssertionError('The star was lost')
        window.calibration = calibration
        window.update_progress()
        self.assertEqual(window.message_label['text'], 'The star was lost')
        self.assertTrue(window.use_button.instate(['disabled']))
        self.errors.assert_not_called()

    def test_location_keeps_alignment_right(self):
        self.setup._set_entry(self.setup.location_entries[0], '10')
        self.setup.location_callback()
        alt = self.system.alignment.get_com_altaz_from_enu_altaz((50, 20))[0]
        self.assertAlmostEqual(alt, 50, places=3)
        self.setup._set_entry(self.setup.location_entries[0], '100')
        self.setup.location_callback()
        self.assertIn('latitude', str(self.errors.call_args))

    def test_typed_location_is_kept_until_used(self):
        entry, button = self.setup.location_entries[0], self.setup.location_button
        location = self.system.alignment.get_location_lat_lon_height
        before = location()
        self.assertEqual(str(button['style']), 'TButton')
        self.setup._set_entry(entry, '10')
        self.connect('coarse_camera', 'coarse')
        self.assertEqual((entry.get(), str(button['style'])), ('10', 'changed.TButton'))
        self.assertEqual(location(), before)
        button.invoke()
        self.assertAlmostEqual(location()[0], 10)
        self.assertEqual(str(button['style']), 'TButton')
        self.setup._set_entry(entry, '100')
        button.invoke()
        self.assertEqual(entry.get(), '100')  # To correct it

    def test_alignment_says_what_is_missing(self):
        buttons = self.setup.check_button, self.setup.star_alignment_button
        def shown():
            self.setup.update()
            return self.setup.alignment_label['text'], {button.instate(['disabled']) for button in buttons}
        self.assertEqual(shown()[1], {False})
        self.setup.disconnect_callback('mount')
        self.assertEqual(shown(), ('Connect the mount first', {True}))
        self.system.alignment._location = None
        self.assertEqual(shown(), ('Set the location and connect the mount first', {True}))
        self.setup.rows['mount'].connect.invoke()
        self.assertEqual(shown(), ('Set the location first', {True}))

    def test_types_have_names(self):
        box = self.setup.rows['fine_camera'].model
        self.assertIn('Simulated', box['values'])
        self.setup._set_entry(box, 'sim')
        self.assertEqual((gui.ttk.Combobox.get(box), box.get()), ('Simulated', 'sim'))
        for typed, model in (('indi', 'indi'), ('INDI', 'indi'), ('simulated ', 'sim'), ('other', 'other'), ('', '')):
            gui.ttk.Combobox.set(box, typed)
            self.assertEqual(box.get(), model)
        for base in (openpogs.Mount, openpogs.Camera):
            for model in base.supported_models():
                if base.get_driver(model).__module__.startswith('openpogs.'):  # Other tests add drivers
                    self.assertIn(model, gui.TypeBox.NAMES)

    def test_buttons_of_settings(self):
        self.connect('coarse_camera', 'coarse')
        styles = {role: str(row.settings['style']) for role, row in self.setup.rows.items()}
        self.assertEqual([role for role, style in styles.items() if style == 'selected.TButton'], ['coarse_camera'])
        self.assertEqual(str(self.setup.settings_button['style']) or 'TButton', 'TButton')
        camera, field = self.system.coarse_camera, self.setup.settings_form.fields['rotate_90']
        for turns, text in ((3, '90\u00b0 right'), (-1, '90\u00b0 right'), (4, 'No')):
            camera.rotate_90 = turns
            self.setup.select('coarse_camera')
            field = self.setup.settings_form.fields['rotate_90']
            self.assertEqual(field._get_shown(), [text])
        field.set('90\u00b0 left')
        self.assertEqual(str(self.setup.settings_button['style']), 'changed.TButton')
        self.setup.settings_button.invoke()
        self.assertEqual(camera.rotate_90, 1)
        self.assertEqual(str(self.setup.settings_button['style']) or 'TButton', 'TButton')

    def test_profile_buttons(self):
        buttons = self.setup.load_button, self.setup.delete_button
        for name, is_disabled in (('', True), ('Roof', True)):
            self.setup.profile_box.set(name)
            self.assertEqual({button.instate(['disabled']) for button in buttons}, {is_disabled})
        self.setup.save_callback()
        self.assertEqual({button.instate(['disabled']) for button in buttons}, {False})
        self.setup.profile_box.set('Roo')
        self.assertEqual({button.instate(['disabled']) for button in buttons}, {True})

    def test_settings(self):
        self.setup.select('mount')
        self.setup.settings_form.fields['max_rate'].set('1', '2')
        self.setup.settings_form.fields['alt_limit'].set('', '80')
        self.setup.set_properties('mount')
        self.assertEqual(self.system.mount.max_rate, (1, 2))
        self.assertEqual(self.system.mount.alt_limit, (None, 80))
        self.errors.assert_not_called()
        for values, message in ((('1', 'x'), "'x' is not a number"), (('1', ''), "can't be empty")):
            self.setup.settings_form.fields['max_rate'].set(*values)
            self.setup.set_properties('mount')
            self.assertIn(message, str(self.errors.call_args))
            self.assertEqual(self.setup.settings_form.fields['max_rate']._get_shown(), list(values))  # To correct it
        self.assertEqual(self.system.mount.max_rate, (1, 2))

    def test_window_stays_the_same_size(self):
        self.connect('coarse_camera', 'coarse')
        root, setup, canvas = self.window.root, self.setup, self.setup.scroll_frame.canvas
        setup.open()
        root.update()
        size = setup.winfo_width(), setup.winfo_height()
        for role in ('mount', 'coarse_camera', None):
            setup.select(role)
            root.update()
            self.assertEqual((setup.winfo_width(), setup.winfo_height()), size)
            self.assertGreaterEqual(canvas.winfo_width(), setup.body.winfo_reqwidth())
        self.assertEqual(setup.resizable(), (True, True))
        setup.geometry('{}x{}'.format(*setup.minsize()))  # As the user can
        root.update()
        setup.select('mount')
        root.update()
        self.assertGreaterEqual(canvas.winfo_width(), setup.body.winfo_reqwidth())
        self.assertTrue(setup.scroll_frame.scrollbar.winfo_ismapped())
        self.assertGreater(canvas.canvasy(0), 0)  # At the settings

    def test_camera_settings(self):
        self.connect('coarse_camera', 'coarse')
        camera = self.system.coarse_camera
        camera.plate_scale = 7
        with mock.patch.object(type(camera), 'binning', 2):
            self.assertEqual(camera.plate_scale, 14)
            self.setup.select('coarse_camera')
            fields = self.setup.settings_form.fields
            self.assertEqual(fields['plate_scale'].get(), 7)  # As it has to be typed
            fields['plate_scale'].set('8')
            fields['flip_x'].set(True)
            self.setup.set_properties('coarse_camera')
            self.assertEqual(camera.plate_scale, 16)
        self.assertIs(camera.flip_x, True)
        self.assertIs(camera.flip_y, False)

    def test_simulated_settings_are_a_section(self):
        self.connect('coarse_camera', 'coarse')
        for role, first in (('mount', 'start_alt_az'), ('coarse_camera', 'satellite_magnitude')):
            self.setup.select(role)
            form = self.setup.settings_form
            self.assertEqual(set(form.fields), set(getattr(self.system, role).available_properties))
            title, = [child for child in form.winfo_children()
                      if isinstance(child, gui.ttk.Label) and child['text'] == 'Simulation']
            row = title.grid_info()['row']
            self.assertEqual([name for name, field in form.fields.items() if field.grid_info()['row'] > row][0], first)
            self.assertLess(form.fields['max_rate' if role == 'mount' else 'exposure_time'].grid_info()['row'], row)

    def test_plate_scale_says_of_which_pixels(self):
        def form(**settings):
            camera = SimpleNamespace(available_properties=tuple(settings), **settings)
            return settings_form.SettingsForm(self.window.root, camera, self.fail)
        colour = form(plate_scale=1.0, binning=1, bayer_bin=False)
        self.assertEqual(colour.labels['plate_scale']['text'], 'Plate scale at binning 1 (\u2033/pixel)')
        colour.fields['bayer_bin'].set(True)
        self.assertEqual(colour.labels['plate_scale']['text'], 'Plate scale at binning 1, combined (\u2033/pixel)')

    def test_equatorial_mount(self):
        class EquatorialMount:  # As IndiMount
            available_properties = ('home_alt_az', 'max_rate', 'alt_limit', 'azi_limit', 'equatorial')
            home_alt_az, max_rate, alt_limit, azi_limit = (0, 0), (4, 4), (-5, 95), (None, None)
            _equatorial = False
            @property
            def equatorial(self):
                return self._equatorial
            @equatorial.setter
            def equatorial(self, value):
                self._equatorial, self.alt_limit = value, (-90, 90)

        mount, errors = EquatorialMount(), []
        form = settings_form.SettingsForm(self.window.root, mount, errors.append)
        def shown():
            return [form.labels['alt_limit']['text'], form.labels['azi_limit']['text']] \
                + [label['text'] for label in form.fields['max_rate'].part_labels]
        horizontal = ['Altitude limits (\u00b0)', 'Azimuth limits (\u00b0)', 'altitude', 'azimuth']
        self.assertEqual(shown(), horizontal)
        form.fields['equatorial'].set(True)
        self.assertEqual(shown(), ['Declination limits (\u00b0 north)', 'Hour angle limits (\u00b0 west)', 'declination',
                                   'hour angle'])
        form.fields['alt_limit'].set('-20', '70')  # Together with the checkbox
        form.fields['azi_limit'].set('x', '75')
        self.assertFalse(form.apply())
        self.assertIn('Hour angle limits', str(errors[0]))
        self.assertEqual((mount.equatorial, mount.alt_limit), (True, (-20, 70)))
        form.fields['equatorial'].set(False)
        self.assertEqual(shown(), horizontal)

    def test_all_settings_have_a_name(self):
        def drivers(base):
            return [base] + [driver for child in base.__subclasses__() for driver in drivers(child)]
        self.connect('coarse_camera', 'coarse')
        names = {name for base in (openpogs.hardware.Mount, openpogs.hardware.Camera) for driver in drivers(base)
                 for name in driver._common_properties + driver._driver_properties
                 if driver.__module__.startswith('openpogs.')}
        names |= set(self.system.control_loop_thread.available_properties)
        names |= set(self.system.coarse_track_thread.spot_tracker.available_properties)
        self.assertEqual(names - set(settings_form.SETTING_NAMES), set())
        self.assertEqual(settings_form.setting_name('new_setting'), 'New setting')

    def test_control_settings(self):
        frame = self.window.control_prop_frame
        frame.coarse_callback()
        self.assertIn('Connect the coarse camera', str(self.errors.call_args))
        self.errors.reset_mock()
        self.connect('coarse_camera', 'coarse')
        loop, tracker = self.system.control_loop_thread, self.system.coarse_track_thread.spot_tracker
        frame.controller_callback()
        frame.coarse_callback()
        fields = frame.controller_popup.settings_form.fields
        self.assertEqual(set(fields),
                         set(loop.available_properties) - {'CCL_enable', 'FCL_enable', 'CTFSP_enable'})
        fields['reset_integral_if_saturated'].set(not loop.reset_integral_if_saturated)
        expected = not loop.reset_integral_if_saturated
        fields['CCL_P'].set('0.7')
        fields['max_frequency'].set('')
        frame.controller_popup.set_properties()
        self.assertEqual((loop.reset_integral_if_saturated, loop.CCL_P, loop.max_frequency), (expected, 0.7, None))
        popup = frame.coarse_popup
        self.assertEqual(set(popup.settings_form.fields), set(tracker.available_properties))
        for name, choices in settings_form.SETTING_CHOICES.items():
            if name not in popup.settings_form.fields: continue
            for value, text in choices.items():
                popup.settings_form.fields[name].set(text)
                popup.set_properties()
                self.assertEqual(getattr(tracker, name), value)
        for texts, crop in ((('100', '80', '', ''), (100, 80)), (('100', '80', '5', ''), (100, 80, 5, 0)),
                            (('', '', '', ''), None)):
            popup.settings_form.fields['crop'].set(*texts)
            popup.set_properties()
            self.assertEqual(tracker.crop, crop)
        self.errors.assert_not_called()
        self.connect('coarse_camera', 'coarse')  # A new camera has a new tracker
        frame.coarse_callback()
        self.assertIs(popup.settings_form.item, self.system.coarse_track_thread.spot_tracker)

    def test_coarse_camera_is_star_camera(self):
        """Unless there is a separate one."""
        row = self.setup.rows['star_camera']

        def assertShared(identity=''):
            self.assertIs(self.system.star_camera, self.system.coarse_camera)
            self.assertTrue(self.system.coarse_camera.is_init)
            self.assertEqual(self.system.coarse_camera.plate_scale, 7)
            self.assertEqual((row.connect['text'], row.identity.get()), ('Connect', identity))
        self.connect('coarse_camera', 'coarse')
        self.assertEqual(row.state['text'], 'Uses coarse camera')
        self.window.hardware_frame.update()
        button = self.window.hardware_frame.buttons['star_camera']
        self.assertEqual(button['text'], 'Star cam\nUses coarse')
        button.invoke()
        self.assertIs(self.setup.settings_form.item, self.system.coarse_camera)
        self.system.coarse_camera.plate_scale = 7
        assertShared()
        self.assertEqual(self.setup.get_profile()['devices']['star_camera'], 'coarse_camera')

        self.connect('star_camera', 'star')
        self.assertIsNot(self.system.star_camera, self.system.coarse_camera)
        self.assertTrue(self.system.star_camera.is_init and self.system.coarse_camera.is_init)
        self.assertEqual((self.system.coarse_camera.plate_scale, row.state['text']), (7, 'Connected'))
        self.system.star_camera.plate_scale = 9
        self.setup.disconnect_callback('star_camera')
        self.assertIn('coarse camera is used', self.setup.message_label['text'])
        assertShared('star')
        saved = self.setup.get_profile()['devices']['star_camera']  # Also while its cable is unplugged
        self.assertEqual((saved['identity'], saved['settings']['plate_scale']), ('star', 9))
        row.connect.invoke()
        self.assertEqual((self.system.star_camera.identity, self.system.star_camera.plate_scale), ('star', 9))
        self.setup.disconnect_callback('star_camera')
        self.errors.assert_not_called()

        self.connect('star_camera', 'wrong')
        self.errors.assert_called_once()
        assertShared('wrong')
        self.assertEqual(row.state['text'], 'Connection failed')
        self.connect('star_camera', 'coarse')
        self.assertIn('This is the coarse camera', str(self.errors.call_args))
        assertShared('coarse')

    def test_star_camera_when_loading_a_profile(self):
        self.connect('coarse_camera', 'coarse')
        for star, identity in (('coarse_camera', ''), (None, ''), ({'model': 'sim', 'identity': 'star', 'name': 'StarCamera',
                                                                    'settings': {}}, 'star')):
            with self.subTest(star):
                profile = self.setup.get_profile()
                profile['devices'].pop('star_camera')
                if star is not None: profile['devices']['star_camera'] = star
                self.setup.profiles.save('Test', profile)
                self.setup.profile_box.set('Test')
                self.setup.load_callback()
                self.assertTrue(self.system.coarse_camera.is_init)
                self.assertEqual(self.system.star_camera is self.system.coarse_camera, identity == '')
                self.assertEqual(self.setup.rows['star_camera'].identity.get(), identity)
        self.errors.assert_not_called()

    def test_connect_and_disconnect(self):
        row, button = self.setup.rows['fine_camera'], self.window.hardware_frame.buttons['fine_camera']
        def shown():
            self.window.hardware_frame.update()
            return row.state['text'], row.connect['text'], button['text'].split('\n')[1], row.identity.instate(['disabled'])
        self.assertEqual(shown(), ('Not connected', 'Connect', 'Not connected', False))
        self.setup._set_entry(row.model, 'sim')
        self.setup._set_entry(row.identity, 'wrong')
        row.connect.invoke()
        self.errors.assert_called_once()
        self.assertEqual(shown(), ('Connection failed', 'Connect', 'Failed', False))
        self.setup._set_entry(row.identity, 'fine')
        row.connect.invoke()
        self.assertEqual(shown(), ('Connected', 'Disconnect', 'Connected', True))
        self.system.fine_camera.plate_scale = 7
        row.connect.invoke()
        self.assertIsNone(self.system.fine_camera)
        self.assertEqual(shown(), ('Not connected', 'Connect', 'Not connected', False))
        self.assertEqual((row.model.get(), row.identity.get()), ('sim', 'fine'))
        self.assertEqual(self.setup.get_profile()['devices']['fine_camera']['settings']['plate_scale'], 7)
        row.connect.invoke()
        self.assertEqual(self.system.fine_camera.plate_scale, 7)  # As it was
        self.errors.assert_called_once()

    def choose_type(self, role, model):
        """Choose a type as the user does, and wait for the search. Returns the names in the list."""
        row = self.setup.rows[role]
        row.model.set(model)
        row.model.event_generate('<<ComboboxSelected>>')
        return self.wait_for_search(role)

    def wait_for_search(self, role):
        def is_done():
            self.window.root.update()
            return self.setup._search is None
        self.assertTrue(wait_until(is_done))
        return tuple(self.setup.rows[role].identity['values'])

    def test_list_of_devices(self):
        self.setup.open()
        found = {'': ['One@localhost:7624', 'Two@localhost:7624'], '10.0.0.5': ['Far@10.0.0.5:7624']}
        coarse, fine = self.setup.rows['coarse_camera'], self.setup.rows['fine_camera']
        with mock.patch.object(openpogs.Camera.get_driver('indi'), 'find_devices', side_effect=lambda s: found[s]) as find:
            self.assertEqual(self.choose_type('coarse_camera', 'indi'), tuple(found['']))
            self.assertEqual(coarse.identity.get(), '')  # It could be either
            coarse.identity.set('One@localhost:7624')
            found['localhost:7624'] = found['']
            self.choose_type('fine_camera', 'indi')
            find.assert_called_with('localhost:7624')  # The server of the coarse camera
            self.assertEqual(fine.identity.get(), 'Two@localhost:7624')  # The only one that is left
            self.setup._set_entry(fine.identity, '@10.0.0.5')
            self.setup._find_devices('fine_camera')
            self.assertEqual(self.wait_for_search('fine_camera'), ('Far@10.0.0.5:7624',))
            self.assertEqual(fine.identity.get(), '@10.0.0.5')  # Only opening the list doesn't fill it in
        fine.identity.set('Far@10.0.0.5:7624')
        self.assertEqual(self.choose_type('fine_camera', 'sim'), ('coarse', 'fine', 'star'))
        self.assertEqual(fine.identity.get(), '')  # Was of the other type

    def test_wheel_does_not_choose(self):
        self.setup.open()
        self.window.root.update()
        box = self.setup.rows['fine_camera'].model
        box.set('indi')
        for event in ('<Button-5>', '<Button-4>'):
            box.event_generate(event)
            self.window.root.update()
            self.assertEqual(box.get(), 'indi')

    def test_no_devices(self):
        mount = self.setup.rows['mount']
        self.setup.disconnect_callback('mount')
        self.setup._set_entry(mount.identity, 'typed')
        with mock.patch.object(openpogs.Mount.get_driver('indi'), 'find_devices',
                               side_effect=AssertionError('No INDI server')):
            self.assertEqual(self.choose_type('mount', 'indi'), ())
        self.assertEqual(self.setup.hint_label['text'], 'No INDI server')
        with mock.patch.object(openpogs.Mount.get_driver('indi'), 'find_devices', return_value=[]):
            self.choose_type('mount', 'indi')
        self.assertEqual(self.setup.hint_label['text'], 'The INDI server has no mount')
        self.assertEqual(mount.identity.get(), 'typed')
        self.choose_type('receiver', 'ni_daq')
        self.assertIn('Dev1/ai1', self.setup.hint_label['text'])
        self.errors.assert_not_called()

    def test_list_is_updated_while_open(self):
        self.setup.open()
        self.window.root.update()
        box = self.setup.rows['fine_camera'].identity
        self.setup._set_entry(self.setup.rows['fine_camera'].model, 'indi')
        with mock.patch.object(openpogs.Camera.get_driver('indi'), 'find_devices', return_value=['One', 'Two']) as find:
            self.window.root.tk.call('ttk::combobox::Post', box)
            self.assertTrue(self.setup._is_list_open(box))
            self.wait_for_search('fine_camera')
            self.assertTrue(self.setup._is_list_open(box))
            self.assertEqual(self.window.root.tk.call('{}.popdown.f.l'.format(box), 'size'), 2)
            self.window.root.tk.call('ttk::combobox::Unpost', box)
            find.assert_called_once()

    def test_disconnect_shared_camera(self):
        self.connect('coarse_camera', 'coarse')
        self.setup.disconnect_callback('coarse_camera')
        self.assertIsNone(self.system.star_camera)
        self.assertIsNone(self.system.coarse_camera)
        self.assertEqual(self.setup.rows['star_camera'].state['text'], 'Not connected')
        self.setup.rows['coarse_camera'].connect.invoke()
        self.assertIsNotNone(self.system.coarse_camera)
        self.assertIs(self.system.star_camera, self.system.coarse_camera)
        self.errors.assert_not_called()

    def test_not_while_tracking(self):
        with mock.patch.object(type(self.system.control_loop_thread), 'is_running', True):
            self.setup.disconnect_callback('mount')
            self.setup.location_callback()
        self.assertEqual(self.errors.call_count, 2)
        self.assertIsNotNone(self.system.mount)

    def test_save_and_load(self):
        self.connect('coarse_camera', 'coarse')
        self.system.coarse_camera.plate_scale = 7
        self.setup.profile_box.set('Τηλεσκόπιο 1')
        self.setup.save_callback()
        self.setup.disconnect_callback('coarse_camera')
        self.setup.load_callback()
        self.assertEqual(self.system.coarse_camera.plate_scale, 7)
        self.assertIn('Loaded', self.setup.message_label['text'])
        # Not over an old one without asking
        with mock.patch.object(gui.messagebox, 'askyesno', return_value=False) as ask:
            self.system.coarse_camera.plate_scale = 8
            self.setup.save_callback()
        ask.assert_called_once()
        self.assertEqual(self.setup.profiles.load('Τηλεσκόπιο 1')['devices']['coarse_camera']['settings']['plate_scale'],
                         7)
        self.errors.assert_not_called()

    def test_saving_keeps_unplugged_camera(self):
        self.connect('fine_camera', 'fine')
        self.system.fine_camera.plate_scale = 7
        self.setup.profile_box.set('x')
        self.setup.save_callback()
        self.system.clear_fine_camera()
        with mock.patch.object(self.system, 'add_fine_camera', side_effect=AssertionError('unplugged')):
            self.setup.load_callback()
        self.assertIn('Fine camera: unplugged', self.setup.message_label['text'])
        self.assertEqual(self.setup.rows['fine_camera'].identity.get(), 'fine')
        self.assertEqual(self.setup.get_profile()['devices']['fine_camera']['settings']['plate_scale'], 7)


if __name__ == '__main__':
    unittest.main()
