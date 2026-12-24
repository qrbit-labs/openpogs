"""The GUI's window that calibrates the cameras, shows what was measured, and uses it if the operator agrees."""

import tkinter as tk
import tkinter.ttk as ttk

from .calibration import CAMERAS
from .error_graph import get_text_scale

_HELP = ('Measures the rotation and plate scale of the cameras, and where a target has to be in the coarse camera to be '
         'seen in the fine camera.\n\n'
         '1. Choose a bright star with Set Target.\n'
         '2. Point the telescope at it, so that it is the brightest star in the coarse camera, and in the fine camera '
         'if you have one. Focus the cameras.\n'
         '3. Click Start. The telescope makes small moves around the star, for about a minute.')


class CalibrationWindow(tk.Toplevel):
    """Extends tk.Toplevel for calibrating the cameras. Hidden until open() is called.

    Args:
        master (tkinter.Widget): The window it belongs to.
        pypogs_system (openpogs.System): The System.
        logger (logging.Logger): For debug messages.
        on_apply (callable, optional): Called after the settings of the cameras were changed.
    """
    def __init__(self, master, pypogs_system, logger, on_apply=None):
        super().__init__(master, padx=15, pady=10, bg=ttk.Style().lookup('TFrame', 'background'))
        self.withdraw()
        self.title('Calibrate cameras')
        self.transient(master)
        self.resizable(False, False)
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.sys = pypogs_system
        self.logger = logger
        self.on_apply = on_apply
        self.calibration = None
        self._shown = None  # The calibration whose results are shown
        self._after = None
        width = round(480*get_text_scale())
        ttk.Label(self, text=_HELP, justify=tk.LEFT, anchor=tk.W, wraplength=width).pack(fill=tk.X)
        self.message_label = ttk.Label(self, justify=tk.LEFT, anchor=tk.W, wraplength=width)
        self.message_label.pack(fill=tk.X, pady=(10, 0))
        self.table = ttk.Frame(self)
        frame = ttk.Frame(self)
        frame.pack(side=tk.BOTTOM, fill=tk.X, pady=(15, 0))
        frame.columnconfigure((0, 1), weight=1, uniform='button')
        self.start_button = ttk.Button(frame, command=self.toggle_callback)
        self.start_button.grid(row=0, column=0, sticky=tk.W+tk.E, padx=(0, 2))
        self.use_button = ttk.Button(frame, text='Use these values', command=self.use_callback)
        self.use_button.grid(row=0, column=1, sticky=tk.W+tk.E, padx=(2, 0))
        self._show_buttons()

    def open(self):
        """Show the window."""
        self.deiconify()
        self.lift()

    def close(self):
        """Stop measuring, and hide the window."""
        if self.is_running:
            self.calibration.stop()
        self.withdraw()

    @property
    def is_running(self):
        """bool: If it is measuring now."""
        return self.calibration is not None and self.calibration.is_running

    def _show_message(self, text, colour='gray75'):
        self.message_label.configure(text=text, foreground=colour)

    def _show_buttons(self):
        self.start_button.configure(text='Stop' if self.is_running else 'Start',
                                    style='failed.TButton' if self.is_running else 'TButton')
        self.use_button.state(['!disabled' if self._shown is not None else 'disabled'])

    def toggle_callback(self):
        if self.is_running:
            self.calibration.stop()
            return
        self._clear()
        try:
            self.calibration = self.sys.calibrate_cameras()
        except Exception as err:
            self.logger.debug('Did not start calibration', exc_info=True)
            self._show_message(str(err) or type(err).__name__, '#ff9a8f')
            return
        self.update_progress()

    def update_progress(self):
        """Show how far it is, until it is finished."""
        calibration = self.calibration
        if self.is_running:
            self._show_message(calibration.progress + '...', 'white')
            self._after = self.after(200, self.update_progress)
        elif calibration.error is not None:
            self._show_message(str(calibration.error) or type(calibration.error).__name__, '#ff9a8f')
        else:
            self._show_results()
        self._show_buttons()

    def _clear(self):
        self._shown = None
        self.table.destroy()  # An empty frame would keep its size
        self.table = ttk.Frame(self)
        self.table.columnconfigure((1, 2), weight=1, uniform='value')
        self.table.pack(fill=tk.X, pady=(5, 0))
        self._show_buttons()

    def _show_results(self):
        """PRIVATE: The values that are used now next to those that were measured."""
        calibration, rows = self.calibration, []
        for role in CAMERAS:
            result, camera = calibration.cameras.get(role), getattr(self.sys, role)
            if result is None or camera is None:  # Was disconnected
                continue
            rows += [(CAMERAS[role], None, None),
                     ('Rotation to the mount\'s axes (\N{DEGREE SIGN})', '{:.1f}'.format(camera.rotation),
                      '{:.1f}'.format(result.rotation)),
                     ('Plate scale{} (\u2033/pixel)'.format(' at binning 1' if camera.binning != 1 else ''),
                      '{:.3f}'.format(camera.plate_scale / camera.binning),
                      '{:.3f}'.format(result.plate_scale / camera.binning)),
                     ('Image', '', 'Mirrored, will be flipped' if result.is_mirrored else 'Not mirrored')]
        if calibration.coarse_goal is not None and self.sys.coarse_camera is not None:
            rows += [('Goal in the coarse camera', None, None),
                     ('Right, up from the centre (\u2033)', *('{:.0f}, {:.0f}'.format(*goal) for goal in (
                         self.sys.coarse_track_thread.goal_x_y, calibration.coarse_goal)))]
        for column, text in ((1, 'Now'), (2, 'Measured')):
            ttk.Label(self.table, text=text, style='small.TLabel').grid(row=0, column=column)
        for row, (name, now, measured) in enumerate(rows, 1):
            if now is None:
                ttk.Label(self.table, text=name, style='title.TLabel').grid(row=row, column=0, sticky=tk.W, pady=(8, 2))
                continue
            ttk.Label(self.table, text=name).grid(row=row, column=0, sticky=tk.W, padx=(0, 15))
            ttk.Label(self.table, text=now).grid(row=row, column=1)
            ttk.Label(self.table, text=measured).grid(row=row, column=2)
        problems = ['{} not calibrated: {}.'.format(CAMERAS[role], text) for role, text in calibration.problems.items()]
        self._show_message('\n'.join(problems + ['Nothing is changed until you click Use these values.']),
                           '#ffb74d' if problems else 'gray75')
        self._shown = calibration

    def use_callback(self):
        try:
            self._shown.apply()
        except Exception as err:
            self.logger.debug('Did not use calibration', exc_info=True)
            self._show_message(str(err) or type(err).__name__, '#ff9a8f')
            return
        has_goal = self._shown.coarse_goal is not None
        self._clear()
        self._show_message('These values are used now. Save the profile in Setup to keep them for the next time.'
                           + (' The goal in the coarse camera is not saved: calibrate again after changing anything on '
                              'the telescope or restarting OpenPOGS.' if has_goal else ''), '#6fcf73')
        if self.on_apply is not None:
            self.on_apply()

    def destroy(self):
        if self._after is not None:
            self.after_cancel(self._after)
        super().destroy()
