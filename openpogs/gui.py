"""Graphical User Interface
===========================

:class:`openpogs.GUI` implements the GUI. Call openpogs.GUI(*sys*) where *sys* is an instance of openpogs.System to start.

This is Free and Open-Source Software originally written by Gustav Pettersson at ESA.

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
import tkinter as tk
import tkinter.font as tk_font
from tkinter import messagebox
import tkinter.ttk as ttk
from astropy.time import Time as apy_time
from astropy.coordinates import SkyCoord
from skyfield.sgp4lib import EarthSatellite
from PIL import Image, ImageTk
import numpy as np
from pathlib import Path
from threading import Thread
from time import monotonic
from types import SimpleNamespace
import logging

# Internal imports:
from .calibration_window import CalibrationWindow
from .error_graph import ErrorGraphFrame, get_text_scale
from .hardware import Camera, Mount
from .kstars import read_kstars_location
from .kstars_frame import KStarsFrame, format_location
from .pointing import can_recognise_stars, get_view_size
from .pointing_window import PointingWindow
from .profiles import DEVICES, Profiles, apply_profile, apply_settings, get_profile
from .settings_form import CONTROL_GROUPS, TRACKER_GROUPS, SettingsForm
from .status import MODE_NAMES, get_alignment_state, StatusWatcher, format_duration, highest_altitude, seconds_until, target_name, \
    tracking_error

COMMAND = 0
MOUNT = 1
ENU = 2
DEG = chr(176) # Degree (unicode) character

AUTO = -1
NONE = 0
STAR_OL = 1
COARSE_CCL = 2
FINE_FCL = 3

# Colours of the status bar for each Status.level
LEVEL_COLOURS = {'todo': '#e0a030', 'ready': '#4aa3ff', 'busy': '#4aa3ff', 'locked': '#3fbf5f', 'error': '#e05050'}

class GUI:
    """Create a Graphical User Interface which controls the given System.

    Args:
        pypogs_system (openpogs.System): The System instance to control.
        gui_update_ms (int, optional): How often (in milliseconds) the GUI should update (default 500).
        debug_folder (pathlib.Path, optional): The folder for debug logging. If None (the default)
            the folder *openpogs*/debug/ will be used/created.
        kstars (openpogs.kstars.KStarsServer, optional): The server for KStars. If None, *Open KStars* starts one.
        profile_folder (pathlib.Path, optional): Where profiles are saved, see openpogs.profiles.
    """
    def __init__(self, pypogs_system, gui_update_ms=500, debug_folder=None, kstars=None, profile_folder=None):
        # Logger setup
        self._debug_folder = None
        if debug_folder is None:
            self.debug_folder = Path(__file__).parent / 'debug'
        else:
            self.debug_folder = debug_folder

        self.logger = logging.getLogger('openpogs.gui')
        if not self.logger.hasHandlers():
            # Add new handlers to the logger if there are none
            self.logger.setLevel(logging.DEBUG)
            # Console handler at INFO level
            ch = logging.StreamHandler()
            ch.setLevel(logging.INFO)
            # File handler at DEBUG level
            fh = logging.FileHandler(self.debug_folder / 'gui.txt')
            fh.setLevel(logging.DEBUG)
            # Format and add
            formatter = logging.Formatter('%(asctime)s:%(name)s-%(levelname)s: %(message)s')
            fh.setFormatter(formatter)
            ch.setFormatter(formatter)
            self.logger.addHandler(fh)
            self.logger.addHandler(ch)

        self.logger.debug('GUI called with: pypogs_system={} gui_update_ms={}' \
                                                   .format(pypogs_system, gui_update_ms))
        gui_update_ms = int(gui_update_ms)
        self.root = tk.Tk()
        self.root.title('OpenPOGS: Open Portable Optical Ground Station')
        self.sys = pypogs_system
        self.logger.debug('Setting styles')
        self._set_styles()

        self.root.configure(background='gray25')
        self.watcher = StatusWatcher(self.sys, kstars)
        self.watcher.start()
        self.logger.debug('Loading MessageFrame')
        self.message_frame = MessageFrame(self.root, self.watcher, self.logger)
        self.message_frame.grid(row=0, column=0, columnspan=2, sticky=tk.E+tk.W)
        self.logger.debug('Configuring main window columns')
        # The camera image takes all the room there is. The controls scroll if the window is too low for them, except
        # the error, the time left, and Start and Stop Tracking, which must always be in reach.
        self.root.columnconfigure(1, weight=1)
        self.root.rowconfigure(1, weight=1)
        self.left_frame = ScrollableFrame(self.root, keep_room=True)
        self.left_frame.grid(row=1, column=0, padx=(10,0), pady=(10,0), sticky=tk.N+tk.S+tk.W+tk.E)
        self.right_frame = ttk.Frame(self.root)
        self.right_frame.grid(row=1, rowspan=3, column=1, padx=(5,10), pady=10, sticky=tk.N+tk.S+tk.W+tk.E)
        self.right_frame.columnconfigure(0, weight=1)
        self.right_frame.rowconfigure(0, weight=2)
        self.right_frame.rowconfigure(1, weight=1)
        self.setup_window = SetupWindow(self.root, self.sys, self.logger, Profiles(profile_folder))
        self.logger.debug('Loading HardwareFrame')
        self.hardware_frame = HardwareFrame(self.left_frame.body, self.sys, self.logger, self.setup_window)
        self.hardware_frame.pack(fill=tk.X)
        self.logger.debug('Loading LiveViewFrame')
        self.live_frame = LiveViewFrame(self.right_frame, self.sys, self.logger)
        self.live_frame.grid(row=0, column=0, sticky=tk.N+tk.S+tk.W+tk.E)
        self.logger.debug('Loading ErrorGraphFrame')
        self.error_frame = ErrorGraphFrame(self.right_frame, self.sys, self.logger)
        self.error_frame.grid(row=1, column=0, pady=(10,0), sticky=tk.N+tk.S+tk.W+tk.E)
        # From top to bottom in the order of use, then what is seldom needed
        self.logger.debug('Loading AlignmentFrame')
        self.alignment_frame = AlignmentFrame(self.left_frame.body, self.sys, self.logger, self.setup_window)
        self.alignment_frame.pack(fill=tk.X, pady=(6,0))
        self.logger.debug('Loading TargetFrame')
        self.target_frame = TargetFrame(self.left_frame.body, self.sys, self.logger)
        self.target_frame.pack(fill=tk.X, pady=(16,0))
        self.logger.debug('Loading StatusFrame')
        self.status_frame = StatusFrame(self.left_frame.body, self.sys, self.logger)
        self.status_frame.pack(fill=tk.X, pady=(16,0))
        self.logger.debug('Loading MountControlFrame')
        self.manual_frame = CollapsibleFrame(self.left_frame.body, 'Manual control')
        self.manual_frame.pack(fill=tk.X, pady=(4,0))
        self.manual_control_frame = MountControlFrame(self.manual_frame.body, self.sys, self.logger)
        self.manual_control_frame.pack(fill=tk.X, pady=(5,10))
        self.manual_frame.on_open = self.manual_control_frame.fill
        self.logger.debug('Loading ReadoutFrame')
        self.readout_frame = ReadoutFrame(self.root, self.sys, self.logger)
        self.readout_frame.grid(row=2, column=0, padx=(10,self.left_frame.room), pady=(10,0), sticky=tk.E+tk.W)
        self.logger.debug('Loading TrackingControlFrame')
        self.tracking_control_frame = TrackingControlFrame(self.root, self.sys, self.logger, self.watcher)
        self.tracking_control_frame.grid(row=3, column=0, padx=(10,self.left_frame.room), pady=10, sticky=tk.E+tk.W)

        self.logger.debug('Loading advanced settings')
        self.advanced_frame = CollapsibleFrame(self.left_frame.body, 'Advanced settings')
        self.advanced_frame.pack(fill=tk.X, pady=(4,0))
        sections = (self.status_frame.details_frame, self.manual_frame, self.advanced_frame)
        for section in sections:
            section.others = [other for other in sections if other is not section]
        self.tracking_modes_frame = TrackingModesFrame(self.advanced_frame.body, self.sys, self.logger)
        self.tracking_modes_frame.pack(fill=tk.X, pady=(5,10))
        self.control_prop_frame = ControlPropertiesFrame(self.advanced_frame.body, self.sys, self.logger)
        self.control_prop_frame.pack(fill=tk.X)

        self.logger.debug('Loading KStarsFrame')
        self.kstars_frame = KStarsFrame(self.root, self.sys, self.logger, kstars, self.watcher,
                                        button_master=self.target_frame.kstars_place)
        self.setup_window.get_kstars_server = lambda: self.kstars_frame.server
        self.kstars_frame.grid(row=4, column=0, columnspan=2, padx=10, pady=(0,10), sticky=tk.E+tk.W)

        self._updated_frames = (self.message_frame, self.hardware_frame, self.live_frame, self.error_frame,
                                self.setup_window, self.alignment_frame, self.readout_frame,
                                self.target_frame, self.tracking_control_frame, self.status_frame,
                                self.tracking_modes_frame, self.kstars_frame)
        for frame in self._updated_frames:
            frame.start(gui_update_ms)

        self._set_size()
        self.logger.info('OpenPOGS GUI created')
        self.logger.debug('Setting delete function and starting tkinter mainloop')

        self.root.protocol('WM_DELETE_WINDOW', self.__del__)
        self.root.mainloop()

    def _set_size(self):
        """PRIVATE: Start with room for all controls and an 800x640 image, or as much as the screen has."""
        self.root.update_idletasks()
        width, height = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        screen = self.root.winfo_screenwidth(), self.root.winfo_screenheight() - 90  # Title and task bar
        # The image and the graph can be smaller. The controls below the image can't be narrower
        controls = max(frame.winfo_reqwidth() for frame in (self.live_frame.top_frame, self.live_frame.bottom_frame1,
                                                            self.live_frame.bottom_frame2, self.error_frame))
        narrowest = width - self.right_frame.winfo_reqwidth() + controls
        live_height = self.live_frame.winfo_reqheight() - self.live_frame.canvas_size[1] + round(130*get_text_scale()) \
            + self.live_frame.bottom_frame2.winfo_reqheight()  # Of the camera tools, hidden now
        graph_height = self.error_frame.min_height + 10
        self.right_frame.rowconfigure(0, minsize=live_height)
        self.right_frame.rowconfigure(1, minsize=graph_height)
        lowest = self.message_frame.winfo_reqheight() + live_height + graph_height + 20 \
            + self.kstars_frame.winfo_reqheight() + 10
        self.root.minsize(min(narrowest, screen[0]), min(lowest, screen[1]))
        self.root.geometry('{}x{}'.format(min(width, screen[0]), min(height, screen[1])))

    def _set_styles(self):
        """PRIVATE: Colours of all widgets. Each needs its colours under the mouse (active) too: the default ones are
        white text on nearly white."""
        style = ttk.Style()
        scale = get_text_scale()
        for name in ('TRadiobutton', 'TCheckbutton'):
            # The name of this option depends on the version of Tk
            style.configure(name, indicatorsize=round(10*scale), indicatordiameter=round(10*scale),
                            indicatormargin=(1, 1, round(5*scale), 1))
        style.configure('TCheckbutton', indicatorsize=round(14*scale), indicatordiameter=round(14*scale))
        for event in ('<MouseWheel>', '<Button-4>', '<Button-5>'):  # Scrolling must not choose another device
            self.root.unbind_class('TCombobox', event)
        for name in ('TCombobox', 'TSpinbox', 'TScrollbar'):
            style.configure(name, arrowsize=round(12*scale) if name != 'TSpinbox' else round(9*scale))
        style.configure('TFrame', background='gray25')
        style.configure('TLabel', background='gray25', foreground='white', justify='center', anchor='center')
        # Flat, so neighbouring buttons need a gap
        style.configure('TButton', background='gray35', foreground='white', justify='center', anchor='center',
                        relief=tk.FLAT, borderwidth=0, padding=(round(6*scale), round(4*scale)))
        for name in ('TEntry', 'TSpinbox', 'TCombobox'):
            style.configure(name, fieldbackground='gray15', foreground='white', insertcolor='white', relief=tk.FLAT,
                            background='gray35', arrowcolor='white', bordercolor='gray35', padding=round(2*scale))
            style.map(name, fieldbackground=[('disabled', 'gray25')], foreground=[('disabled', 'gray80')],
                      background=[('active', 'gray45')])
        for option, colour in (('background', 'gray15'), ('foreground', 'white'), ('selectBackground', '#4aa3ff')):
            self.root.option_add('*TCombobox*Listbox.' + option, colour)  # The list of a combobox is not a ttk widget
        style.configure('TScrollbar', background='gray35', troughcolor='gray20', arrowcolor='white', relief=tk.FLAT,
                        borderwidth=0)
        style.map('TScrollbar', background=[('active', 'gray45')])
        style.map('TButton', background=[('disabled', 'gray28'), ('active', 'gray45')],
                  foreground=[('disabled', 'gray55')], relief=[])
        for name in ('TRadiobutton', 'TCheckbutton'):
            style.configure(name, background='gray25', foreground='white', indicatorcolor='gray15')
            style.map(name, background=[('active', 'gray35')], foreground=[('disabled', 'gray55')],
                      indicatorcolor=[('selected', '#4aa3ff')])
        for name, colour, active in (('ready', '#2e7d32', '#388e3c'), ('failed', '#b3261e', '#c5362e'),
                                     ('changed', '#1f6fb5', '#2b80ca'), ('selected', 'gray50', 'gray55')):
            style.configure(name + '.TButton', background=colour, foreground='white')
            style.map(name + '.TButton', background=[('active', active)])
        self.bold_font = tk_font.nametofont('TkDefaultFont').copy()
        self.bold_font.configure(weight='bold')
        for name, colour, active in (('start', '#2e7d32', '#388e3c'), ('stop', '#b3261e', '#c5362e'),
                                     ('idle', 'gray35', 'gray45')):
            style.configure(name + '.TButton', background=colour, foreground='white', font=self.bold_font, padding=8)
            style.map(name + '.TButton', background=[('disabled', 'gray28'), ('active', active)],
                      foreground=[('disabled', 'gray55')])
        style.configure('section.TButton', background='gray28', anchor=tk.W)
        style.configure('title.TLabel', font=self.bold_font, foreground='gray80')
        style.configure('small.TLabel', foreground='gray70')

    def __del__(self):
        for updated in (*getattr(self, '_updated_frames', ()), getattr(self, 'watcher', None)):
            if updated is not None: updated.stop()
        try:
            for callback in self.root.tk.splitlist(self.root.tk.call('after', 'info')):
                self.root.tk.call('after', 'cancel', callback)
            self.root.destroy()
        except:
            pass

    @property
    def debug_folder(self):
        """pathlib.Path: Get or set the path for debug logging. Will create folder if not existing."""
        return self._debug_folder
    @debug_folder.setter
    def debug_folder(self, path):
        # Do not do logging in here! This will be called before the logger is set up
        assert isinstance(path, Path), 'Must be pathlib.Path object'
        if path.is_file():
            path = path.parent
        if not path.is_dir():
            path.mkdir(parents=True)
        self._debug_folder = path


class MessageFrame(tk.Frame):
    """Extends tkinter.Frame for saying what is happening and what to do next, across the top of the window"""
    def __init__(self, master, watcher, logger):
        self.logger = logger
        self.logger.debug('Creating MessageFrame')
        super().__init__(master, bg='gray15')
        self.watcher = watcher
        self._update_stop = True
        self._update_after = 1000
        self.font = tk_font.nametofont('TkDefaultFont').copy()
        self.font.configure(size=15, weight='bold')
        self.columnconfigure(1, weight=1)
        self.colour_frame = tk.Frame(self, width=10)
        self.colour_frame.grid(row=0, column=0, sticky=tk.N+tk.S)
        self.message_label = tk.Label(self, bg='gray15', fg='white', font=self.font, anchor=tk.W, justify=tk.LEFT,
                                      wraplength=600, width=1)
        self.message_label.grid(row=0, column=1, padx=12, pady=10, sticky=tk.W+tk.E)
        self.message_label.bind('<Configure>', lambda event: self.message_label.configure(wraplength=event.width))
        self.update()

    def update(self):
        self.logger.debug('MessageFrame got update request')
        try:
            status = self.watcher.get_status()
            self.message_label['text'] = status.text
            self.colour_frame['bg'] = LEVEL_COLOURS[status.level]
        except Exception:  # E.g. the target was changed from KStars at the same moment. Try again next time
            self.logger.debug('Could not get status', exc_info=True)
        if not self._update_stop:
            self.after(self._update_after, self.update)

    def start(self, after=None):
        """Give number of milliseconds to wait between updates."""
        if after is not None: self._update_after = after
        self._update_stop = False
        self.update()

    def stop(self):
        """Stop updating."""
        self._update_stop = True


class ScrollableFrame(ttk.Frame):
    """Extends tkinter.Frame with a scrollbar, shown when there is not enough height. Put the contents in *body*. With
    keep_room, the room for the scrollbar is kept when it is hidden, so that nothing moves when it is shown."""
    def __init__(self, master, keep_room=False):
        super().__init__(master)
        self.columnconfigure(0, weight=1)
        self.keep_room = keep_room
        self.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, bg='gray25', highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky=tk.N+tk.S+tk.W+tk.E)
        self.scrollbar = ttk.Scrollbar(self, orient=tk.VERTICAL, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.room = self.scrollbar.winfo_reqwidth() + 5
        if keep_room: self.columnconfigure(1, minsize=self.room)
        self.body = ttk.Frame(self.canvas)
        self.body_item = self.canvas.create_window(0, 0, window=self.body, anchor=tk.NW)
        self.body.bind('<Configure>', self.fit)
        self.canvas.bind('<Configure>', self.fit)
        for event in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
            self.winfo_toplevel().bind(event, self._wheel_callback, add=True)

    @property
    def is_scrolling(self):
        """bool: If the contents are higher than the window."""
        return self.body.winfo_reqheight() > self.canvas.winfo_height()

    def fit(self, event=None):
        """Follow a new size of the contents or the window."""
        size = self.body.winfo_reqwidth(), self.body.winfo_reqheight()
        self.canvas.configure(width=size[0], height=size[1], scrollregion=(0, 0, *size))
        self.canvas.itemconfigure(self.body_item, width=max(size[0], self.canvas.winfo_width()))
        if self.is_scrolling:
            self.scrollbar.grid(row=0, column=1, padx=(5,0), sticky=tk.N+tk.S)
        else:
            self.scrollbar.grid_forget()
            self.canvas.yview_moveto(0)

    def _wheel_callback(self, event):
        """PRIVATE: Scroll if the mouse is over the contents. A spinbox changes its value instead."""
        widget = self.winfo_containing(event.x_root, event.y_root)
        if not self.is_scrolling or not str(widget).startswith(str(self)) or isinstance(widget, ttk.Spinbox):
            return
        self.canvas.yview_scroll(-1 if event.num == 4 or event.delta > 0 else 1, tk.UNITS)


class CollapsibleFrame(ttk.Frame):
    """Extends tkinter.Frame with a button that shows and hides its contents. Put the contents in *body*. Opening it
    closes those in *others*: with all of them open the window would be too high for most screens."""
    def __init__(self, master, title):
        super().__init__(master)
        self.title = title
        self.is_open = False
        self.others = []
        self.on_open = None  # Is called when it is opened
        self.button = ttk.Button(self, style='section.TButton', command=self.toggle)
        self.button.pack(fill=tk.X)
        self.body = ttk.Frame(self)
        self._show()

    def toggle(self):
        """Show the contents if hidden, else hide them."""
        if not self.is_open:
            for other in self.others:
                if other.is_open: other.toggle()
        self.is_open = not self.is_open
        self._show()
        if self.is_open and self.on_open is not None: self.on_open()

    def _show(self):
        self.button['text'] = ('\u25be ' if self.is_open else '\u25b8 ') + self.title
        if self.is_open:
            self.body.pack(fill=tk.X, pady=(5,0))
        else:
            self.body.pack_forget()


class ControlPropertiesFrame(ttk.Frame):
    """Extends tkinter.Frame for setting up control loop parameters"""
    def __init__(self, master, pypogs_system, logger):
        self.logger = logger
        self.logger.debug('Creating ControlPropertiesFrame')
        super().__init__(master)
        self.sys = pypogs_system

        self.logger.debug('Creating label and buttons')
        ttk.Label(self, text='Tuning', style='title.TLabel', anchor=tk.W).pack(fill=tk.X, pady=(0,3))

        ttk.Button(self, text='Control loop', command=self.controller_callback, width=12) \
                                                                .pack(fill=tk.X, pady=1)
        ttk.Button(self, text='Coarse tracker', command=self.coarse_callback, width=12) \
                                                                .pack(fill=tk.X, pady=1)
        ttk.Button(self, text='Fine tracker', command=self.fine_callback, width=12) \
                                                                .pack(fill=tk.X, pady=1)
        self.controller_popup = None
        self.coarse_popup = None
        self.fine_popup = None

    def controller_callback(self):
        self._open('controller_popup', 'Control loop settings', lambda: self.sys.control_loop_thread, CONTROL_GROUPS)

    def coarse_callback(self):
        self._open('coarse_popup', 'Coarse tracker settings', lambda: self._get_tracker('coarse'), TRACKER_GROUPS)

    def fine_callback(self):
        self._open('fine_popup', 'Fine tracker settings', lambda: self._get_tracker('fine'), TRACKER_GROUPS)

    def _get_tracker(self, name):
        thread = getattr(self.sys, name + '_track_thread')
        assert thread is not None, 'Connect the {} camera first'.format(name)
        return thread.spot_tracker

    def _open(self, attribute, title, get_item, groups):
        """PRIVATE: Show the popup with the settings as they are now."""
        try:
            item = get_item()
            if getattr(self, attribute) is None:
                setattr(self, attribute, self.ControlPopup(self, title, groups))
            popup = getattr(self, attribute)
            popup.show(item)
            popup.deiconify()
        except Exception as err:
            self.logger.debug('Could not open ' + title, exc_info=True)
            ErrorPopup(self, err, self.logger)

    class ControlPopup(tk.Toplevel):
        """Extends tk.Toplevel for controller settings"""
        def __init__(self, master, title, groups):
            super().__init__(master, padx=10, pady=10, bg=ttk.Style().lookup('TFrame', 'background'))
            self.logger = master.logger
            self.groups = groups
            self.title(title)
            self.resizable(False, False)
            self.settings_form = None
            ttk.Button(self, text='Apply settings', command=self.set_properties).pack(side=tk.BOTTOM, fill=tk.X, pady=(10,0))
            ttk.Label(self, text='An empty field means no limit, or not used.', style='small.TLabel') \
                .pack(side=tk.BOTTOM, anchor=tk.W, pady=(10,0))
            self.protocol('WM_DELETE_WINDOW', self.withdraw)

        def show(self, item):
            """Show the settings of the control loop or a tracker."""
            if self.settings_form is not None:
                self.settings_form.destroy()
            self.settings_form = SettingsForm(self, item, on_error=lambda err: ErrorPopup(self, err, self.logger),
                                              groups=self.groups,
                                              skip=('CCL_enable', 'FCL_enable', 'CTFSP_enable'))  # Have checkbuttons
            self.settings_form.pack(fill=tk.BOTH, expand=True)

        def set_properties(self):
            if self.settings_form.apply():
                self.show(self.settings_form.item)


class ReadoutFrame(ttk.Frame):
    """Extends tkinter.Frame for the two numbers to watch during a pass, large enough to read from a distance"""
    def __init__(self, master, pypogs_system, logger):
        super().__init__(master)
        self.sys = pypogs_system
        self.logger = logger
        self._update_stop = True
        self._update_after = 1000
        self.font = tk_font.nametofont('TkDefaultFont').copy()
        self.font.configure(size=28, weight='bold')
        self.columnconfigure((0,1), weight=1, uniform='readout')
        self.names, self.values = [], []
        for column in range(2):
            self.names.append(ttk.Label(self, style='small.TLabel'))
            self.names[-1].grid(row=0, column=column, sticky=tk.W)
            self.values.append(ttk.Label(self, font=self.font))
            self.values[-1].grid(row=1, column=column, sticky=tk.W)
        self.update()

    def get_values(self):
        """tuple: Name and value of both numbers, empty if there is nothing to tell, and the colour of the first."""
        loop, target = self.sys.control_loop_thread, self.sys.target
        state = loop.state_cache
        error = tracking_error(state) if loop.is_running else None
        start, end = seconds_until(target.start_time), seconds_until(target.end_time)
        if start is not None and start > 0:
            when = 'Arrives in', format_duration(start)
        elif end is not None and end > 0:
            when = 'Time left', format_duration(end)
        else:
            when = ('Time left', 'No end') if loop.is_running and end is None else ('', '')
        colour = LEVEL_COLOURS['locked'] if error is not None and state['mode'] in ('CCL', 'FCL') else 'white'
        if not loop.is_running:
            return ('', ''), when, colour
        return ('Error', '\u2013' if error is None else format_error(error)), when, colour

    def update(self):
        """Update once. Auto update with start() and stop() instead."""
        try:
            *numbers, colour = self.get_values()
            for (name, value), name_label, value_label in zip(numbers, self.names, self.values):
                name_label['text'], value_label['text'] = name, value
            self.values[0]['foreground'] = colour
        except Exception:  # E.g. the target was changed from KStars at the same moment. Try again next time
            self.logger.debug('Could not update the readout', exc_info=True)
        if not self._update_stop:
            self.after(self._update_after, self.update)

    def start(self, after=None):
        """Give number of milliseconds to wait between updates."""
        if after is not None: self._update_after = after
        self._update_stop = False
        self.update()

    def stop(self):
        """Stop updating."""
        self._update_stop = True


def format_azimuth(azimuth, decimals=1):
    """str: An azimuth from 0 to 360 degrees, as KStars shows it."""
    return '{:.{}f}{}'.format(round(azimuth % 360, decimals) % 360, decimals, DEG)


def format_error(error):
    """str: An error in arcseconds, or in degrees if it is large."""
    return '{:.1f}\u2033'.format(error) if error < 1000 else '{:.1f}{}'.format(error / 3600, DEG)


class TrackingControlFrame(ttk.Frame):
    """Extends tkinter.Frame for starting and stopping tracking"""
    def __init__(self, master, pypogs_system, logger, watcher):
        self.logger = logger
        self.logger.debug('Creating TrackingControlFrame')
        super().__init__(master)
        self.watcher = watcher
        self.sys = pypogs_system
        self._update_stop = True
        self._update_after = 1000
        self.start_button = ttk.Button(self, text='Start Tracking', style='start.TButton', command=self.start_callback)
        self.start_button.pack(fill=tk.X)
        # Always enabled, to stop the mount whatever it is doing. Red if there is something to stop
        self.stop_button = ttk.Button(self, text='Stop', style='idle.TButton', command=self.stop_callback)
        self.stop_button.pack(fill=tk.X, pady=(5,0))
        self.update()

    def update(self):
        self.logger.debug('TrackingControlFrame got update request')
        self._show()
        if not self._update_stop:
            self.after(self._update_after, self.update)

    def _show(self):
        """PRIVATE: Show what the buttons can do now."""
        loop = self.sys.control_loop_thread
        try:
            status = self.watcher.get_status()
            can_start = status.can_start
            # A mount that doesn't answer may be moving. After tracking failed it was stopped
            is_active = status.level in ('busy', 'locked') or (
                status.level == 'error' and not status.text.startswith('Tracking stopped'))
        except Exception:
            self.logger.debug('Could not get status', exc_info=True)
            can_start = is_active = True  # start_tracking() checks everything too
        self.start_button.state(['!disabled' if can_start else 'disabled'])
        self.stop_button.configure(text='Stop Tracking' if loop.is_running else 'Stop',
                                   style='stop.TButton' if is_active else 'idle.TButton')

    def start_callback(self):
        try:
            self.sys.start_tracking()
        except Exception as err:
            self.logger.debug('Did not start tracking', exc_info=True)
            ErrorPopup(self, err, self.logger)
        self._show()

    def stop_callback(self):
        try:
            self.sys.stop()
        except Exception as err:
            self.logger.debug('Did not stop', exc_info=True)
            ErrorPopup(self, err, self.logger)
        self._show()

    def start(self, after=None):
        """Give number of milliseconds to wait between updates."""
        self.logger.debug('TrackingControlFrame got start request with after={}'.format(after))
        if after is not None: self._update_after = after
        self._update_stop = False
        self.update()

    def stop(self):
        """Stop updating."""
        self.logger.debug('TrackingControlFrame got stop request')
        self._update_stop = True


class TrackingModesFrame(ttk.Frame):
    """Extends tkinter.Frame for choosing which cameras to track with"""
    def __init__(self, master, pypogs_system, logger):
        self.logger = logger
        self.logger.debug('Creating TrackingModesFrame')
        super().__init__(master)
        self.sys = pypogs_system
        self._update_stop = True
        self._update_after = 1000

        self.logger.debug('Creating label and buttons')

        ttk.Label(self, text='Tracking modes', style='title.TLabel', anchor=tk.W).pack(fill=tk.X)

        input_frame = ttk.Frame(self)
        input_frame.pack(fill=tk.BOTH, expand=True)
        self.logger.debug('Creating checkboxes')
        self.enable_ccl = tk.BooleanVar()
        self.enable_ctfsp = tk.BooleanVar()
        self.enable_fcl = tk.BooleanVar()
        mode_frame = ttk.Frame(input_frame)
        mode_frame.grid(row=0, column=0, sticky=tk.W+tk.N, padx=(10,0))
        ttk.Label(mode_frame, text='Allow:').grid(sticky=tk.W)
        ttk.Checkbutton(mode_frame, text=MODE_NAMES['CCL'], variable=self.enable_ccl, command=self.enable_callback) \
                                                                                            .grid(sticky=tk.W)
        ttk.Checkbutton(mode_frame, text=MODE_NAMES['CTFSP'], variable=self.enable_ctfsp, command=self.enable_callback) \
                                                                                            .grid(sticky=tk.W)
        ttk.Checkbutton(mode_frame, text=MODE_NAMES['FCL'], variable=self.enable_fcl, command=self.enable_callback) \
                                                                                            .grid(sticky=tk.W)
        self.auto_coarse = tk.BooleanVar()
        self.auto_fine = tk.BooleanVar()
        auto_frame = ttk.Frame(input_frame)
        auto_frame.grid(row=1, column=0, sticky=tk.W+tk.N, padx=(10,0), pady=(5,0))
        ttk.Label(auto_frame, text='Find target automatically:').grid(sticky=tk.W)
        ttk.Checkbutton(auto_frame, text='In coarse camera', variable=self.auto_coarse, command=self.coarse_callback) \
                                                                                            .grid(sticky=tk.W)
        ttk.Checkbutton(auto_frame, text='In fine camera', variable=self.auto_fine, command=self.fine_callback) \
                                                                                            .grid(sticky=tk.W)
        self.update()

    def update(self):
        self.logger.debug('TrackingModesFrame got update request')
        self.enable_ccl.set(self.sys.control_loop_thread.CCL_enable)
        self.enable_ctfsp.set(self.sys.control_loop_thread.CTFSP_enable)
        self.enable_fcl.set(self.sys.control_loop_thread.FCL_enable)
        if self.sys.coarse_track_thread is not None:
            self.auto_coarse.set(self.sys.coarse_track_thread.auto_acquire_track)
        else:
            self.auto_coarse.set(False)
        if self.sys.fine_track_thread is not None:
            self.auto_fine.set(self.sys.fine_track_thread.auto_acquire_track)
        else:
            self.auto_fine.set(False)
        if not self._update_stop:
            self.logger.debug('TrackingModesFrame updating self after {} ms'.format(self._update_after))
            self.after(self._update_after, self.update)

    def coarse_callback(self):
        try:
            assert self.sys.coarse_track_thread is not None, 'No coarse tracker'
            self.sys.coarse_track_thread.auto_acquire_track = self.auto_coarse.get()
        except Exception as err:
            self.logger.debug('Could not set coarse to auto', exc_info=True)
            ErrorPopup(self, err, self.logger)

    def fine_callback(self):
        try:
            assert self.sys.fine_track_thread is not None, 'No fine tracker'
            self.sys.fine_track_thread.auto_acquire_track = self.auto_fine.get()
        except Exception as err:
            self.logger.debug('Could not set fine to auto', exc_info=True)
            ErrorPopup(self, err, self.logger)

    def enable_callback(self):
        try:
            self.sys.control_loop_thread.CCL_enable = self.enable_ccl.get()
        except Exception as err:
            self.logger.debug('Could not set CCL enable', exc_info=True)
            ErrorPopup(self, err, self.logger)
        try:
            self.sys.control_loop_thread.CTFSP_enable = self.enable_ctfsp.get()
        except Exception as err:
            self.logger.debug('Could not set CTFSP enable', exc_info=True)
            ErrorPopup(self, err, self.logger)
        try:
            self.sys.control_loop_thread.FCL_enable = self.enable_fcl.get()
        except Exception as err:
            self.logger.debug('Could not set FCL enable', exc_info=True)
            ErrorPopup(self, err, self.logger)
#        self.update()

    def start(self, after=None):
        """Give number of milliseconds to wait between updates."""
        self.logger.debug('TrackingModesFrame got start request with after={}'.format(after))
        if after is not None: self._update_after = after
        self._update_stop = False
        self.update()

    def stop(self):
        """Stop updating."""
        self.logger.debug('TrackingModesFrame got stop request')
        self._update_stop = True


IMAGE_COLOURS = {'goal': '#4aa3ff', 'offset': '#a8d4ff', 'track': '#4cff5a'}  # Marks, bright on a dark sky


class LiveViewFrame(ttk.Frame):
    """Extends tkinter.Frame for showing live camera images"""
    def __init__(self, master, pypogs_system, logger):
        self.logger = logger
        self.logger.debug('Creating LiveViewFrame')
        super().__init__(master)
        self.sys = pypogs_system
        self._update_after = 1000
        self._update_stop = True

        self.logger.debug('Creating Frames')
        self.image_frame = ttk.Frame(self)
        self.image_frame.grid(row=1, column=0, sticky=tk.W+tk.E+tk.N+tk.S)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        self.top_frame = ttk.Frame(self)
        self.top_frame.grid(row=0, column=0)
        self.bottom_frame1 = ttk.Frame(self)
        self.bottom_frame1.grid(row=2, column=0, pady=(5,0))
        self.bottom_frame2 = ttk.Frame(self)
        self.bottom_frame2.grid(row=3, column=0, pady=(5,0))
        self.bottom_frame2.grid_remove()  # Shown by the button Camera tools

        self.logger.debug('Filling top frame with label')
        ttk.Label(self.top_frame, text='Camera', style='title.TLabel').grid(row=0, column=0)
        self.zoom_variable = tk.IntVar()
        self.zoom_variable.set(1)
        ttk.Label(self.top_frame, text='Zoom:').grid(row=0, column=1, padx=(50,0))
        ttk.Radiobutton(self.top_frame, text='1x', variable=self.zoom_variable, value=1) \
                .grid(row=0, column=2, padx=(5,0))
        ttk.Radiobutton(self.top_frame, text='2x', variable=self.zoom_variable, value=2) \
                .grid(row=0, column=3, padx=(5,0))
        ttk.Radiobutton(self.top_frame, text='4x', variable=self.zoom_variable, value=4) \
                .grid(row=0, column=4, padx=(5,0))
        ttk.Radiobutton(self.top_frame, text='8x', variable=self.zoom_variable, value=8) \
                .grid(row=0, column=5, padx=(5,0))

        self.logger.debug('Creating image canvas')
        self.text_scale = get_text_scale()
        self.canvas_size = (round(800*self.text_scale), round(640*self.text_scale))
        self.image_size = self.canvas_size
        self.image_scale = 1
        self.canvas = tk.Canvas(self.image_frame, width=self.canvas_size[0], height=self.canvas_size[1], bg='black',
                                highlightthickness=0)
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.canvas.bind('<Configure>', self._resize_callback)
        self.canvas.bind("<Button-1>", self.click_canvas_callback)
        self.no_image_text = self.canvas.create_text(self.canvas_size[0]/2, self.canvas_size[1]/2, fill='gray65',
                                                     width=self.canvas_size[0]-100, justify=tk.CENTER, tag='no_image')
        self.tk_image = None
        self.canvas_image = None
        self.logger.debug('Creating radiobuttons for camera selection')

        self.logger.debug('Filling bottom frame with interactive controls')
        ttk.Label(self.bottom_frame1, text='Show:').grid(row=0, column=0)
        self.camera_variable = tk.IntVar()
        self.camera_variable.set(AUTO)
        self.shown_camera = NONE  # With Auto, the camera that is shown
        self._last_fine_time = None
        self._started = None  # The camera that was started to show it with Auto
        ttk.Radiobutton(self.bottom_frame1, text='Auto', variable=self.camera_variable, value=AUTO) \
                .grid(row=0, column=1, padx=(5,0))
        ttk.Radiobutton(self.bottom_frame1, text='None', variable=self.camera_variable, value=NONE) \
                .grid(row=0, column=2, padx=(5,0))
        ttk.Radiobutton(self.bottom_frame1, text='Star', variable=self.camera_variable, value=STAR_OL) \
                .grid(row=0, column=3, padx=(5,0))
        ttk.Radiobutton(self.bottom_frame1, text='Coarse', variable=self.camera_variable, value=COARSE_CCL) \
                .grid(row=0, column=4, padx=(5,0))
        ttk.Radiobutton(self.bottom_frame1, text='Fine', variable=self.camera_variable, value=FINE_FCL) \
                .grid(row=0, column=5, padx=(5,0))
        self.logger.debug('Creating entry and checkbox for image max value control')
        ttk.Label(self.top_frame, text='Brightness max:').grid(row=0, column=6, padx=(50,0))
        self.max_entry = ttk.Entry(self.top_frame, width=10, justify=tk.CENTER)
        self.max_entry.grid(row=0, column=7, padx=(5,0))
        self.auto_max_variable = tk.BooleanVar()
        self.auto_max_variable.set(True)
        ttk.Checkbutton(self.top_frame, variable=self.auto_max_variable, text='Auto')\
                                                                            .grid(row=0, column=8, padx=(5,0))

        self.annotate_variable = tk.BooleanVar()
        self.annotate_variable.set(True)
        self.goal_handles = [None]*4
        self.offset_handles = [None]*4
        self.track_circle_handle = None
        self.search_circle_handle = None
        self.track_cross_handles = [None]*2
        ttk.Checkbutton(self.bottom_frame1, text='Annotate', variable=self.annotate_variable) \
                                                            .grid(row=0, column=9, padx=(30,0))

        self.tools_button = ttk.Button(self.bottom_frame1, text='\u25b8 Camera tools', command=self.tools_callback)
        self.tools_button.grid(row=0, column=10, padx=(30,0))

        self.set_search_variable = tk.BooleanVar()
        self.set_search_variable.set(False)
        ttk.Checkbutton(self.bottom_frame2, text='Manual Acquire', variable=self.set_search_variable) \
                                                            .grid(row=0, column=1)
        ttk.Button(self.bottom_frame2, text='Clear Track', command=self.clear_tracker_callback) \
                                                            .grid(row=0, column=2, padx=(5,0))

        self.add_offset_variable = tk.BooleanVar()
        self.add_offset_variable.set(False)
        ttk.Checkbutton(self.bottom_frame2, text='Add Offset', variable=self.add_offset_variable) \
                                                            .grid(row=0, column=3, padx=(50,0))
        ttk.Button(self.bottom_frame2, text='Clear Offset', command=self.clear_offset_callback) \
                                                            .grid(row=0, column=4, padx=(5,0))

        self.set_goal_variable = tk.BooleanVar()
        self.set_goal_variable.set(False)
        ttk.Checkbutton(self.bottom_frame2, text='Align Cameras', variable=self.set_goal_variable) \
                                                            .grid(row=0, column=5, padx=(50,0))

        self.hint_label = ttk.Label(self.bottom_frame2, style='small.TLabel', width=1, anchor=tk.CENTER)
        self.hint_label.grid(row=1, column=1, columnspan=5, sticky=tk.W+tk.E, pady=(4,0))
        tools = self.set_search_variable, self.add_offset_variable, self.set_goal_variable
        for variable in tools:
            variable.trace_add('write', lambda *_, variable=variable: self._tool_callback(variable, tools))

        self.logger.debug('Finished creating. Calling update on self')
        self.update()

    def _tool_callback(self, chosen, tools):
        """PRIVATE: Only one can be waiting for a click on the image."""
        if chosen.get():
            for variable in tools:
                if variable is not chosen and variable.get(): variable.set(False)
        self._show_hint()

    def _show_hint(self):
        """PRIVATE: Say what a click on the image does now."""
        cam = self.shown_camera
        if not any(variable.get() for variable in (self.set_search_variable, self.add_offset_variable,
                                                   self.set_goal_variable)):
            text = 'Tick one, then click in the image'
        elif cam == NONE or cam == STAR_OL and not self.set_goal_variable.get():
            text = 'First choose the coarse or the fine camera above'
        elif self.set_goal_variable.get():
            text = 'Click where the target has to be in this camera. The cross moves there'
        elif self.add_offset_variable.get():
            text = 'Click the target. While tracking, the telescope brings it to the cross'
        else:
            text = 'Click the target, to follow that spot and not another one'
        self.hint_label['text'] = text

    def tools_callback(self):
        """Show or hide the camera tools."""
        is_open = not self.bottom_frame2.winfo_manager()
        if is_open:
            self.bottom_frame2.grid()
        else:
            self.bottom_frame2.grid_remove()
            for variable in (self.set_search_variable, self.add_offset_variable, self.set_goal_variable):
                variable.set(False)  # Else the next click on the image does something that can't be seen
        self.tools_button['text'] = ('\u25be' if is_open else '\u25b8') + ' Camera tools'

    def _resize_callback(self, event):
        """PRIVATE: The window changed size. The next update draws the image to fit."""
        self.canvas_size = (event.width, event.height)
        self._center_image()

    def _center_image(self):
        """PRIVATE: Keep the image in the middle. The corner of the image stays (0, 0) in canvas coordinates."""
        left, top = ((canvas - image) // 2 for canvas, image in zip(self.canvas_size, self.image_size))
        self.canvas.configure(scrollregion=(-left, -top, self.canvas_size[0]-left, self.canvas_size[1]-top))
        self.canvas.xview_moveto(0)
        self.canvas.yview_moveto(0)
        self.canvas.coords(self.no_image_text, self.image_size[0]/2, self.image_size[1]/2)
        self.canvas.itemconfig(self.no_image_text, width=max(100, self.canvas_size[0]-100))

    def clear_tracker_callback(self):
        """Clear the track and the offset of the current tracker."""
        self.logger.debug('Clicked on clear tracker')
        cam = self.shown_camera
        if cam == STAR_OL:
            self.logger.info('Clearing OL tracker.')
            try: #Only set offset to zero, there is nothing else to do
                self.sys.control_loop_thread.OL_goal_offset_x_y = (0,0)
            except Exception as err:
                self.logger.debug('Could not clear coarse tracker', exc_info=True)
                ErrorPopup(self, err, self.logger)
        elif cam == COARSE_CCL:
            self.logger.info('Clearing CCL tracker.')
            try:
                self.sys.coarse_track_thread.spot_tracker.clear_tracker()
            except Exception as err:
                self.logger.debug('Could not clear coarse tracker', exc_info=True)
                ErrorPopup(self, err, self.logger)
        elif cam == FINE_FCL:
            self.logger.info('Clearing FCL tracker.')
            try:
                self.sys.fine_track_thread.spot_tracker.clear_tracker()
            except Exception as err:
                self.logger.debug('Could not clear fine tracker', exc_info=True)
                ErrorPopup(self, err, self.logger)
        else:
            self.logger.debug('No camera selected in clear tracker callback')

    def clear_offset_callback(self):
        """Clear the offset *of the preceding tracker*."""
        self.logger.debug('Clicked on clear offset')
        cam = self.shown_camera
        if cam == COARSE_CCL:
            self.logger.info('Clearing OL offset.')
            try:
                self.sys.control_loop_thread.OL_goal_offset_x_y = (0,0)
            except Exception as err:
                self.logger.debug('Could not set OL offset', exc_info=True)
                ErrorPopup(self, err, self.logger)
        elif cam == FINE_FCL:
            self.logger.info('Clearing CCL offset.')
            try:
                self.sys.coarse_track_thread.goal_offset_x_y = np.array((0,0))
            except Exception as err:
                self.logger.debug('Could not set CCL offset', exc_info=True)
                ErrorPopup(self, err, self.logger)

    def click_canvas_callback(self, event):
        self.logger.debug('Canvas click callback')
        x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        if not (0 <= x <= self.image_size[0] and 0 <= y <= self.image_size[1]):
            self.logger.debug('Outside image')
            x_image = None
            y_image = None
        else:
            x_image = x - self.image_size[0] / 2
            y_image = self.image_size[1] / 2 - y #Camera coordinates are opposite
            self.logger.debug('Image coordinates x:' + str(x_image) + ' y:' + str(y_image))
        if self.set_goal_variable.get() and not None in (x_image, y_image):
            cam = self.shown_camera
            if cam == STAR_OL:
                self.logger.debug('Setting goal for OL tracker from Star camera')
                try:
                    plate_scale = self.sys.star_camera.plate_scale
                    goal = [x_image / self.image_scale * plate_scale, y_image / self.image_scale * plate_scale]
                    self.logger.info('Setting OL goal to: ' + str(goal))
                    self.sys.control_loop_thread.OL_goal_x_y = goal
                except Exception as err:
                    self.logger.debug('Could not set OL goal', exc_info=True)
                    ErrorPopup(self, err, self.logger)
            elif cam == COARSE_CCL:
                self.logger.debug('Setting goal for CCL tracker from Coarse camera')
                try:
                    plate_scale = self.sys.coarse_camera.plate_scale
                    goal = [x_image / self.image_scale * plate_scale, y_image / self.image_scale * plate_scale]
                    self.logger.info('Setting coarse goal to: ' + str(goal))
                    self.sys.coarse_track_thread.goal_x_y = goal
                except Exception as err:
                    self.logger.debug('Could not set CCL goal', exc_info=True)
                    ErrorPopup(self, err, self.logger)
            elif cam == FINE_FCL:
                self.logger.debug('Setting goal for FCL tracker from Fine camera')
                try:
                    plate_scale = self.sys.fine_camera.plate_scale
                    goal = [x_image / self.image_scale * plate_scale, y_image / self.image_scale * plate_scale]
                    self.logger.info('Setting fine goal to: ' + str(goal))
                    self.sys.fine_track_thread.goal_x_y = goal
                except Exception as err:
                    self.logger.debug('Could not set FCL goal', exc_info=True)
                    ErrorPopup(self, err, self.logger)
            else:
                self.logger.debug('No camera selected in canvas click callback')
            self.set_goal_variable.set(False)
        elif self.add_offset_variable.get() and not None in (x_image, y_image):
            cam = self.shown_camera
            if cam == COARSE_CCL:
                self.logger.debug('Setting offset for OL tracker from Coarse camera')
                try:
                    plate_scale = self.sys.coarse_camera.plate_scale
                    rotation = self.sys.coarse_camera.rotation
                    click = [x_image / self.image_scale * plate_scale, y_image / self.image_scale * plate_scale]
                    offset = np.array(click) - np.array(self.sys.coarse_track_thread.goal_x_y)
                    rotmx = np.array([[np.cos(np.deg2rad(rotation)), np.sin(np.deg2rad(rotation))],
                                  [-np.sin(np.deg2rad(rotation)), np.cos(np.deg2rad(rotation))]])
                    offset = rotmx @ offset
                    self.logger.info('Subtracting from OL offset: ' + str(offset))
                    old_offset = self.sys.control_loop_thread.OL_goal_offset_x_y
                    self.sys.control_loop_thread.OL_goal_offset_x_y = np.array(old_offset) - offset
                except Exception as err:
                    self.logger.debug('Could not set OL offset', exc_info=True)
                    ErrorPopup(self, err, self.logger)
            elif cam == FINE_FCL:
                self.logger.debug('Setting offset for CCL tracker from Fine camera')
                try:
                    plate_scale = self.sys.fine_camera.plate_scale
                    rotation_fine = self.sys.fine_camera.rotation
                    rotation_coarse = self.sys.coarse_camera.rotation
                    click = [x_image / self.image_scale * plate_scale, y_image / self.image_scale * plate_scale]
                    offset = np.array(click) - np.array(self.sys.fine_track_thread.goal_x_y)
                    rotmx1 = np.array([[np.cos(np.deg2rad(rotation_fine)), np.sin(np.deg2rad(rotation_fine))],
                                  [-np.sin(np.deg2rad(rotation_fine)), np.cos(np.deg2rad(rotation_fine))]])
                    rotmx2 = np.array([[np.cos(np.deg2rad(rotation_coarse)), -np.sin(np.deg2rad(rotation_coarse))],
                                  [np.sin(np.deg2rad(rotation_coarse)), np.cos(np.deg2rad(rotation_coarse))]])
                    offset = rotmx2 @ (rotmx1 @ offset)
                    self.logger.info('Subtracting from CCL offset: ' + str(offset))
                    old_offset = self.sys.coarse_track_thread.goal_offset_x_y
                    self.sys.coarse_track_thread.goal_offset_x_y = np.array(old_offset) - offset
                except Exception as err:
                    self.logger.debug('Could not set CCL offset', exc_info=True)
                    ErrorPopup(self, err, self.logger)
            else:
                self.logger.debug('No camera selected in canvas click callback')
            self.add_offset_variable.set(False)
        elif self.set_search_variable.get() and not None in (x_image, y_image):
            cam = self.shown_camera
            if cam == COARSE_CCL:
                self.logger.debug('Setting search pos for CCL')
                plate_scale = self.sys.coarse_camera.plate_scale
                search_pos = [x_image / self.image_scale * plate_scale, y_image / self.image_scale * plate_scale]
                self.logger.info('Setting coarse search position to: ' + str(search_pos))
                self.sys.coarse_track_thread.pos_search_x_y = search_pos
            elif cam == FINE_FCL:
                self.logger.debug('Setting search pos for CCL')
                plate_scale = self.sys.fine_camera.plate_scale
                search_pos = [x_image / self.image_scale * plate_scale, y_image / self.image_scale * plate_scale]
                self.logger.info('Setting fine search position to: ' + str(search_pos))
                self.sys.fine_track_thread.pos_search_x_y = search_pos
            else:
                self.logger.error('No camera selected in canvas click callback')
            self.set_search_variable.set(False)

    def _auto_camera(self):
        """PRIVATE: The camera to show with Auto: the one used for tracking, or before that the coarse camera. That one is
        started, once: if it can't or it stops by itself, trying at each update would keep the window busy."""
        if self.set_goal_variable.get() or self.add_offset_variable.get() or self.set_search_variable.get():
            return self.shown_camera  # The next click is meant for this one
        def is_running(cam): return cam is not None and cam.is_init and cam.is_running
        mode = self.sys.control_loop_thread.state_cache['mode']
        if mode == 'FCL':
            self._last_fine_time = monotonic()
        # Keep the fine camera if its track is lost only for a moment
        fine = self._last_fine_time is not None and monotonic() - self._last_fine_time < 3 and mode is not None
        cameras = [(COARSE_CCL, self.sys.coarse_camera), (FINE_FCL, self.sys.fine_camera),
                   (STAR_OL, self.sys.star_camera)]
        if fine:
            cameras.insert(0, cameras.pop(1))
        for number, cam in cameras:
            if is_running(cam):
                self._started = None  # May be started again after it was used for tracking
                return number
        if self.sys.control_loop_thread.is_running or self.sys.is_aligning:
            return NONE  # They start and stop cameras themselves
        number, cam = next(((number, cam) for number, cam in cameras if cam is not None and cam.is_init), (NONE, None))
        if cam is None or cam is self._started:
            return NONE
        self._started = cam
        return number

    def update(self):
        """Update the canvas with an image"""
        self.logger.debug('LiveViewFrame got update request')
        # Read desired camera
        cam = self.camera_variable.get()
        is_auto = cam == AUTO
        if is_auto: cam = self._auto_camera()
        self.logger.debug('Selected camera is {} (1 star, 2 coarse, 3 fine, 0 none)'.format(cam))
        # Check if we have it, otherwise switch to none
        if cam == STAR_OL and (self.sys.star_camera is None or not self.sys.star_camera.is_init): cam = NONE
        if cam == COARSE_CCL and (self.sys.coarse_camera is None or not self.sys.coarse_camera.is_init): cam = NONE
        if cam == FINE_FCL and (self.sys.fine_camera is None or not self.sys.fine_camera.is_init): cam = NONE
        self.logger.debug('After validity checks setting camera to {}'.format(cam))
        if not is_auto: self.camera_variable.set(cam)
        self.shown_camera = cam
        self._show_hint()
        img = None
        goal_pos = (None, None)
        offset_pos = (None, None)
        plate_scale = None
        rotation = None
        mean_pos = (None, None)
        track_sd = None
        track_pos = (None, None)
        search_pos = (None, None)
        search_rad = None
        if cam == STAR_OL:
            self.logger.debug('Trying to get star OL data')
            try:
                if not self.sys.star_camera.is_running: self.sys.star_camera.start()
                img = self.sys.star_camera.get_latest_image()
                plate_scale = self.sys.star_camera.plate_scale
                rotation = self.sys.star_camera.rotation
                goal_pos = self.sys.control_loop_thread.OL_goal_x_y
                try:
                    offset_pos = np.array(goal_pos) + np.array(self.sys.control_loop_thread.OL_goal_offset_x_y)
                except:
                    self.logger.debug('Could not get offset', exc_info=True)
            except:
                self.logger.debug('Failed', exc_info=True)
        elif cam == COARSE_CCL:
            self.logger.debug('Trying to get coarse CCL data')
            try:
                if not self.sys.coarse_camera.is_running: self.sys.coarse_camera.start()
                img = self.sys.coarse_camera.get_latest_image()
                goal_pos = self.sys.coarse_track_thread.goal_x_y
                try:
                    offset_pos = np.array(goal_pos) + np.array(self.sys.coarse_track_thread.goal_offset_x_y)
                except:
                    self.logger.debug('Could not get offset', exc_info=True)
                plate_scale = self.sys.coarse_camera.plate_scale
                rotation = self.sys.coarse_camera.rotation
                mean_pos = self.sys.coarse_track_thread.mean_x_y_absolute
                track_sd = self.sys.coarse_track_thread.track_sd
                track_pos = self.sys.coarse_track_thread.track_x_y_absolute
                search_pos = self.sys.coarse_track_thread.pos_search_x_y
                search_rad = self.sys.coarse_track_thread.pos_search_rad
            except:
                self.logger.debug('Failed', exc_info=True)
        elif cam == FINE_FCL:
            self.logger.debug('Trying to get fine FCL data')
            try:
                if not self.sys.fine_camera.is_running: self.sys.fine_camera.start()
                img = self.sys.fine_camera.get_latest_image()
                goal_pos = self.sys.fine_track_thread.goal_x_y
                try:
                    offset_pos = np.array(goal_pos) + np.array(self.sys.fine_track_thread.goal_offset_x_y)
                except:
                    self.logger.debug('Could not get offset', exc_info=True)
                plate_scale = self.sys.fine_camera.plate_scale
                rotation = self.sys.fine_camera.rotation
                mean_pos = self.sys.fine_track_thread.mean_x_y_absolute
                track_sd = self.sys.fine_track_thread.track_sd
                track_pos = self.sys.fine_track_thread.track_x_y_absolute
                search_pos = self.sys.fine_track_thread.pos_search_x_y
                search_rad = self.sys.fine_track_thread.pos_search_rad
            except:
                self.logger.debug('Failed', exc_info=True)

        if img is not None:
            zoom = self.zoom_variable.get()
            (height, width) = img.shape
            offs_x = round(width / 2 * (1 - 1/zoom))
            offs_y = round(height / 2 * (1 - 1/zoom))
            width = width//zoom
            height = height//zoom
            try:
                img = img[offs_y:offs_y+height, offs_x:offs_x+width]
            except:
                self.logger.warning('Failed to zoom image')

        self.logger.debug('Setting image to: ' + str(img))
        if img is not None:
            if self.auto_max_variable.get(): #Auto set max scaling
                maxval = int(np.max(img))
                self.max_entry.delete(0, 'end')
                self.max_entry.insert(0, str(maxval))
                self.logger.debug('Using auto max scaling with maxval {}'.format(maxval))
            else:
                try:
                    maxval = int(self.max_entry.get())
                    self.logger.debug('Using manual maxval {}'.format(maxval))
                except:
                    self.logger.debug('Failed to convert max entry value {} to int'\
                                       .format(self.max_entry.get()))
                    maxval = 255
            # Scale and convert to 8-bit
            img_scaled = (img / max(1, int(.8 * maxval / 255))).clip(0, 255).astype('uint8')
            pil_img = Image.fromarray(img_scaled)
            # Resize to fit inside canvas
            (in_width, in_height) = pil_img.size
            self.image_scale = min(self.canvas_size[0]/in_width, self.canvas_size[1]/in_height)
            self.image_size = (max(1, round(self.image_scale*in_width)), max(1, round(self.image_scale*in_height)))
            self._center_image()
            self.logger.debug('Resizing image to: ' + str(self.image_size))
            pil_img = pil_img.resize(self.image_size, resample=Image.NEAREST)
            # Set canvas image (must keep reference to image, otherwise will be garbage collected)
            self.tk_image = ImageTk.PhotoImage(image=pil_img)
            if self.canvas_image is None:
                self.logger.debug('Creating image on canvas')
                self.canvas_image = self.canvas.create_image(0, 0, image=self.tk_image, anchor=tk.NW)
            else:
                self.canvas.itemconfig(self.canvas_image, image=self.tk_image)
                self.logger.debug('Image was updated')
            self.canvas.itemconfig(self.no_image_text, state=tk.HIDDEN)

            if self.annotate_variable.get() and not None in (goal_pos[0], goal_pos[1], plate_scale):
                self.logger.debug('Annotating Goal: ' + str(goal_pos) + ' scale: ' + str(plate_scale))
                gap = 5 * self.text_scale
                arrow_shape = tuple(round(size * self.text_scale) for size in (10, 14, 6))
                length = 30 * self.text_scale
                width = 4 * self.text_scale
                xhair_x = goal_pos[0] / plate_scale * self.image_scale + self.image_size[0] / 2
                xhair_y = -goal_pos[1] / plate_scale * self.image_scale + self.image_size[1] / 2
                self.logger.debug('Crosshair goes at: ' + str((xhair_x, xhair_y)))
                xhair = np.array([[0, -gap],[0, -gap-length-2],
                                  [0, gap], [0, gap+length],
                                  [gap, 0], [gap+length+2, 0],
                                  [-gap, 0], [-gap-length, 0]]).transpose()
                rotmx = np.array([[np.cos(np.deg2rad(rotation)), np.sin(np.deg2rad(rotation))],
                                  [-np.sin(np.deg2rad(rotation)), np.cos(np.deg2rad(rotation))]])
                xhair = (rotmx @ xhair) + np.array([xhair_x, xhair_y]).reshape((2,1))

                if None in self.goal_handles:
                    self.goal_handles[0] = self.canvas.create_line(*xhair[:,0], *xhair[:,1], fill=IMAGE_COLOURS['goal'],\
                                                                   width=width, tag='goal', arrow=tk.LAST,\
                                                                   arrowshape=arrow_shape)
                    self.goal_handles[1] = self.canvas.create_line(*xhair[:,2], *xhair[:,3], fill=IMAGE_COLOURS['goal'],\
                                                                   width=width, tag='goal')
                    self.goal_handles[2] = self.canvas.create_line(*xhair[:,4], *xhair[:,5], fill=IMAGE_COLOURS['goal'],\
                                                                   width=width, tag='goal', arrow=tk.LAST,\
                                                                   arrowshape=arrow_shape)
                    self.goal_handles[3] = self.canvas.create_line(*xhair[:,6], *xhair[:,7], fill=IMAGE_COLOURS['goal'],\
                                                                   width=width, tag='goal')
                else:
                    self.canvas.coords(self.goal_handles[0], *xhair[:,0], *xhair[:,1])
                    self.canvas.coords(self.goal_handles[1], *xhair[:,2], *xhair[:,3])
                    self.canvas.coords(self.goal_handles[2], *xhair[:,4], *xhair[:,5])
                    self.canvas.coords(self.goal_handles[3], *xhair[:,6], *xhair[:,7])
                    self.canvas.tag_raise('goal')
            else:
                self.logger.debug('Hiding goal')
                self.canvas.tag_lower('goal')

            if self.annotate_variable.get() and not None in (offset_pos[0], offset_pos[1], plate_scale):
                self.logger.debug('Annotating Offset: ' + str(offset_pos) + ' scale: ' + str(plate_scale))
                gap = 5 * self.text_scale
                length = 10 * self.text_scale
                width = 4 * self.text_scale
                xhair_x = offset_pos[0] / plate_scale * self.image_scale + self.image_size[0] / 2
                xhair_y = -offset_pos[1] / plate_scale * self.image_scale + self.image_size[1] / 2
                self.logger.debug('Crosshair goes at: ' + str((xhair_x, xhair_y)))
                xhair = np.array([[0, -gap],[0, -gap-length],
                                  [0, gap], [0, gap+length],
                                  [gap, 0], [gap+length, 0],
                                  [-gap, 0], [-gap-length, 0]]).transpose()
                rotmx = np.array([[np.cos(np.deg2rad(rotation)), np.sin(np.deg2rad(rotation))],
                                  [-np.sin(np.deg2rad(rotation)), np.cos(np.deg2rad(rotation))]])
                xhair = (rotmx @ xhair) + np.array([xhair_x, xhair_y]).reshape((2,1))
                if None in self.offset_handles:
                    self.offset_handles[0] = self.canvas.create_line(*xhair[:,0], *xhair[:,1], fill=IMAGE_COLOURS['offset'], \
                                                                       width=width, tag='offset')
                    self.offset_handles[1] = self.canvas.create_line(*xhair[:,2], *xhair[:,3], fill=IMAGE_COLOURS['offset'], \
                                                                       width=width, tag='offset')
                    self.offset_handles[2] = self.canvas.create_line(*xhair[:,4], *xhair[:,5], fill=IMAGE_COLOURS['offset'], \
                                                                       width=width, tag='offset')
                    self.offset_handles[3] = self.canvas.create_line(*xhair[:,6], *xhair[:,7], fill=IMAGE_COLOURS['offset'], \
                                                                       width=width, tag='offset')
                else:
                    self.canvas.coords(self.offset_handles[0], *xhair[:,0], *xhair[:,1])
                    self.canvas.coords(self.offset_handles[1], *xhair[:,2], *xhair[:,3])
                    self.canvas.coords(self.offset_handles[2], *xhair[:,4], *xhair[:,5])
                    self.canvas.coords(self.offset_handles[3], *xhair[:,6], *xhair[:,7])
                    self.canvas.tag_raise('offset')
            else:
                self.logger.debug('Hiding offset')
                self.canvas.tag_lower('offset')

            if self.annotate_variable.get() and not None in (mean_pos[0], mean_pos[1], track_sd, plate_scale):
                self.logger.debug('Annotating Mean: ' + str(mean_pos) + ' scale: ' + str(track_sd))
                canvas_x = mean_pos[0] / plate_scale * self.image_scale + self.image_size[0] / 2 - .5
                canvas_y = -mean_pos[1] / plate_scale * self.image_scale + self.image_size[1] / 2 + .5
                canvas_sd = track_sd / plate_scale * self.image_scale
                coords = (canvas_x-canvas_sd, canvas_y-canvas_sd, canvas_x+canvas_sd, canvas_y+canvas_sd)
                self.logger.debug('Circle goes at: ' + str((canvas_x, canvas_y)) + ' radius: ' + str(canvas_sd))
                colour = IMAGE_COLOURS['track']
                if self.track_circle_handle is None:
                    self.track_circle_handle = self.canvas.create_oval(*coords, outline=colour, width=2*self.text_scale, tag='mean')
                else:
                    self.canvas.coords(self.track_circle_handle, *coords)
                    self.canvas.tag_raise('mean')
            else:
                self.logger.debug('Hiding mean')
                self.canvas.tag_lower('mean')

            if self.annotate_variable.get() and not None in (search_pos[0], search_pos[1], search_rad, plate_scale):
                self.logger.debug('Annotating Search: ' + str(search_pos) + ' radius: ' + str(search_rad))
                canvas_x = search_pos[0] / plate_scale * self.image_scale + self.image_size[0] / 2 - .5
                canvas_y = -search_pos[1] / plate_scale * self.image_scale + self.image_size[1] / 2 + .5
                canvas_rad = search_rad / plate_scale * self.image_scale
                coords = (canvas_x-canvas_rad, canvas_y-canvas_rad, canvas_x+canvas_rad, canvas_y+canvas_rad)
                self.logger.debug('Circle goes at: ' + str((canvas_x, canvas_y)) + ' radius: ' + str(canvas_rad))
                colour = IMAGE_COLOURS['goal']
                if self.search_circle_handle is None:
                    self.search_circle_handle = self.canvas.create_oval(*coords, outline=colour, width=2*self.text_scale, tag='search')
                else:
                    self.canvas.coords(self.search_circle_handle, *coords)
                    self.canvas.tag_raise('search')
            else:
                self.logger.debug('Hiding mean')
                self.canvas.tag_lower('search')

            if self.annotate_variable.get() and not None in (track_pos[0], track_pos[1], plate_scale):
                self.logger.debug('Annotating Search: ' + str(track_pos) + ' radius: ' + str(search_rad))
                canvas_x = track_pos[0] / plate_scale * self.image_scale + self.image_size[0] / 2 - .5
                canvas_y = -track_pos[1] / plate_scale * self.image_scale + self.image_size[1] / 2 + .5
                length = 6 * self.text_scale
                width = 4 * self.text_scale
                colour = IMAGE_COLOURS['track']
                coords_h = (canvas_x-length, canvas_y, canvas_x+length, canvas_y)
                coords_v = (canvas_x, canvas_y-length, canvas_x, canvas_y+length)
                self.logger.debug('Cross goes at: ' + str((canvas_x, canvas_y)))
                if None in self.track_cross_handles:
                    self.track_cross_handles[0] = self.canvas.create_line(coords_h, fill=colour, width=width,\
                                                                          tag='track')
                    self.track_cross_handles[1] = self.canvas.create_line(coords_v, fill=colour, width=width,\
                                                                          tag='track')
                else:
                    self.canvas.coords(self.track_cross_handles[0], coords_h)
                    self.canvas.coords(self.track_cross_handles[1], coords_v)
                    self.canvas.tag_raise('track')
            else:
                self.logger.debug('Hiding mean')
                self.canvas.tag_lower('track')
        else:
            self.logger.debug('Did not get an image to show')
            if cam != NONE:
                text = 'Waiting for an image'
            elif is_auto:
                has_camera = any(cam is not None and cam.is_init for cam in (self.sys.coarse_camera, self.sys.fine_camera))
                text = 'To see a camera, choose it below' if has_camera else 'No camera is connected'
            else:
                text = 'No camera chosen'
            self.canvas.itemconfig(self.no_image_text, text=text, state=tk.NORMAL)
            self.tk_image = ImageTk.PhotoImage(image=Image.new(mode='L', size=self.canvas_size))
            self.image_size = self.canvas_size
            self._center_image()
            if self.canvas_image is None:
                self.logger.debug('Creating image on canvas')
                self.canvas_image = self.canvas.create_image(0, 0, image=self.tk_image, anchor=tk.NW)
            else:
                self.canvas.itemconfig(self.canvas_image, image=self.tk_image)
                self.logger.debug('Image was updated')
            self.canvas.tag_lower('goal')
            self.canvas.tag_lower('offset')
            self.canvas.tag_lower('mean')
            self.canvas.tag_lower('search')
            self.canvas.tag_lower('track')
            self.canvas.tag_raise('no_image')

        if not self._update_stop:
            self.logger.debug('Calling update on self after {} ms'.format(self._update_after))
            self.after(self._update_after, self.update)

    def start(self, after=None):
        """Give number of milliseconds to wait between updates."""
        self.logger.debug('LiveViewFrame got start request with after={}'.format(after))
        if after is not None: self._update_after = after
        self._update_stop = False
        self.update()

    def stop(self):
        """Stop updating."""
        self.logger.debug('LiveViewFrame got stop request')
        self._update_stop = True


class HardwareFrame(ttk.Frame):
    """Extends tkinter.Frame for showing which devices are connected. A click on one opens its settings"""
    def __init__(self, master, pypogs_system, logger, setup_window):
        self.logger = logger
        self.logger.debug('Creating HardwareFrame')
        super().__init__(master)
        self.sys = pypogs_system
        self.setup_window = setup_window
        self.columnconfigure(tuple(range(5)), weight=1)
        ttk.Label(self, text='Setup', style='title.TLabel').grid(row=0, column=0, sticky=tk.W)
        ttk.Button(self, text='Setup and profiles', command=setup_window.open) \
            .grid(row=0, column=2, columnspan=3, sticky=tk.W+tk.E, pady=(0,5))
        self.buttons = {}
        for column, role in enumerate(DEVICES):
            self.buttons[role] = ttk.Button(self, width=12, padding=(2, round(4*get_text_scale())),
                                            command=lambda role=role: setup_window.open(role))
            self.buttons[role].grid(row=2, column=column, sticky=tk.W+tk.E, padx=(2 if column else 0, 0))
        self._update_stop = True
        self._update_after = 1000

        self.logger.debug('Finished creating. Call update on self')
        self.update() # Set the state

    def update(self):
        """Update the status of all buttons."""
        self.logger.debug('HardwareFrame got update request')
        for role, button in self.buttons.items():
            text, style = {'connected': ('Connected', 'ready.TButton'), 'failed': ('Failed', 'failed.TButton'),
                           'shared': ('Uses coarse', 'TButton'), 'off': ('Not connected', 'TButton')}[self.setup_window.get_state(role)]
            button.configure(text='{}\n{}'.format(DEVICES[role].replace('camera', 'cam'), text), style=style)
        self.logger.debug('Updated all button statuses.')
        if not self._update_stop:
            self.after(self._update_after, self.update)

    def start(self, after=None):
        """Give number of milliseconds to wait between updates."""
        if after is not None: self._update_after = after
        self._update_stop = False
        self.update()

    def stop(self):
        """Stop updating."""
        self._update_stop = True


ALIGNMENT_COLOURS = {'none': 'gray70', 'unsure': '#ffb74d', 'good': '#6fcf73', 'bad': '#ff9a8f'}
STAR_ALIGNMENT_HELP = (
    'The telescope turns to 8 places all around the sky, 40\u00b0 and 60\u00b0 up, and takes a picture at each. OpenPOGS '
    'recognises the stars and works out how the mount stands.\n\n'
    'It needs a clear sky, a star camera with a wide view, and cables that can follow almost a full turn. '
    'Stop ends it at any time.')


class TypeBox(ttk.Combobox):
    """Extends tkinter.ttk.Combobox for the type of a device: shows its name, but get, set and insert use the model."""
    NAMES = {'sim': 'Simulated', 'indi': 'INDI', 'alpaca': 'Alpaca', 'celestron': 'Celestron', 'ptgrey': 'FLIR',
             'ni_daq': 'NI DAQ'}

    def __init__(self, master, models, **kwargs):
        super().__init__(master, values=[self.NAMES.get(model, model) for model in models], **kwargs)

    def get(self):
        shown = super().get().strip()
        return next((model for model, name in self.NAMES.items() if name.lower() == shown.lower()), shown)

    def set(self, value):
        super().set(self.NAMES.get(value, value))

    def insert(self, index, value):
        super().insert(index, self.NAMES.get(value, value))


class SetupWindow(tk.Toplevel):
    """Extends tk.Toplevel for everything that is set before tracking: the location, the alignment, and the devices with
    their settings. They can be saved together as a profile. Hidden until open() is called."""
    HINT = {'indi': 'Choose a device. For an INDI server on another computer, type @ and its address, then open the list',
            'celestron': 'Choose the serial port, e.g. /dev/ttyUSB0 or COM3',
            'alpaca': 'Choose a device, or type device@host:port, e.g. 0@192.168.1.20:11111',
            'ptgrey': 'Type the serial number', 'sim': 'Simulated, for trying OpenPOGS without hardware',
            'ni_daq': 'Type device/input, e.g. Dev1/ai1'}

    def __init__(self, master, pypogs_system, logger, profiles):
        super().__init__(master, padx=15, pady=10, bg=ttk.Style().lookup('TFrame', 'background'))
        self.withdraw()
        self.title('Setup')
        self.transient(master)
        self.protocol('WM_DELETE_WINDOW', self.withdraw)
        self.sys = pypogs_system
        self.logger = logger
        self.profiles = profiles
        self.loaded = {'devices': {}}  # The profile that was loaded last, with the devices disconnected since
        self.failed = set()  # Devices that could not be connected
        self.settings_form = None  # The settings that are shown
        self.pointing_window = None
        self.calibration_window = None
        self._search = None  # The latest search for devices
        self._update_after = 1000
        self._update_stop = True

        self.get_kstars_server = lambda: None  # Set by the GUI
        self.message_label = ttk.Label(self, wraplength=round(700*get_text_scale()), justify=tk.LEFT, anchor=tk.W,
                                       background='gray15', padding=round(6*get_text_scale()))
        self.message_label.pack(side=tk.BOTTOM, fill=tk.X, pady=(10,0))  # Below the part that scrolls: always visible
        self.scroll_frame = ScrollableFrame(self)
        self.scroll_frame.pack(fill=tk.BOTH, expand=True)
        self.body = self.scroll_frame.body
        self.body.columnconfigure((0,1), weight=1, uniform='half')
        self._add_title('Profile', 0)
        frame = ttk.Frame(self.body)
        frame.grid(row=1, column=0, columnspan=2, sticky=tk.W+tk.E)
        frame.columnconfigure(0, weight=1)
        self._profile_name = tk.StringVar(self)
        self._profile_name.trace_add('write', lambda *_: self._update_profile_buttons())
        self.profile_box = ttk.Combobox(frame, postcommand=self._list_profiles, textvariable=self._profile_name)
        self.profile_box.grid(row=0, column=0, sticky=tk.W+tk.E, padx=(0,5))
        self.load_button = ttk.Button(frame, text='Load', command=self.load_callback)
        self.load_button.grid(row=0, column=1, padx=(5,0))
        ttk.Button(frame, text='Save', command=self.save_callback).grid(row=0, column=2, padx=(2,0))
        self.delete_button = ttk.Button(frame, text='Delete', command=self.delete_callback)
        self.delete_button.grid(row=0, column=3, padx=(2,0))
        self._show_message('Choose a profile to load, or type a name to save this setup.')

        self._add_title('Location', 3, columnspan=1)
        frame = ttk.Frame(self.body)
        frame.grid(row=4, column=0, sticky=tk.W+tk.N)
        self.location_entries = []
        self._shown_location = ['', '', '']  # As it was filled in, to see if the user typed something else
        for row, text in enumerate(('Latitude (\u00b0 north)', 'Longitude (\u00b0 east)', 'Height (m)')):
            ttk.Label(frame, text=text).grid(row=row, column=0, sticky=tk.W, padx=(0,10))
            self.location_entries.append(ttk.Entry(frame, width=14, justify=tk.CENTER))
            self.location_entries[-1].bind('<KeyRelease>', lambda event: self._update_location_button())
            self.location_entries[-1].grid(row=row, column=1, pady=1)
        frame.rowconfigure((0,1,2), weight=1)
        buttons = ttk.Frame(frame)
        buttons.grid(row=0, rowspan=3, column=2, padx=10, sticky=tk.N+tk.S)
        buttons.rowconfigure((0,1), weight=1, uniform='button')
        self.location_button = ttk.Button(buttons, text='Use this location', command=self.location_callback)
        self.location_button.grid(row=0, sticky=tk.NSEW)
        self.kstars_button = ttk.Button(buttons, text='Get from KStars', command=self.kstars_location_callback)
        self.kstars_button.grid(row=1, sticky=tk.NSEW, pady=(2,0))
        self._add_title('Alignment', 3, column=1, columnspan=1)
        frame = ttk.Frame(self.body)
        frame.grid(row=4, column=1, padx=(20,0), sticky=tk.W+tk.E+tk.N)
        frame.columnconfigure(0, weight=1)
        self.alignment_label = ttk.Label(frame, anchor=tk.W)
        self.alignment_label.grid(row=0, column=0, sticky=tk.W)
        self.check_button = ttk.Button(frame, text='Check alignment', command=self.check_callback)
        self.star_alignment_button = ttk.Button(frame, text='Align on the stars...', command=self.star_alignment_callback)
        for button in (self.check_button, self.star_alignment_button):
            button.grid(column=0, sticky=tk.W+tk.E, pady=(2,0))

        self._add_title('Devices', 5)
        frame = ttk.Frame(self.body)
        frame.grid(row=6, column=0, columnspan=2, sticky=tk.W+tk.E)
        frame.columnconfigure(2, weight=1)
        ttk.Label(frame, text='Type').grid(row=0, column=1, sticky=tk.W)
        ttk.Label(frame, text='Which one').grid(row=0, column=2, sticky=tk.W)
        self.rows = {}
        models = {'mount': Mount.supported_models(), 'receiver': ('ni_daq',)}
        for row, (role, title) in enumerate(DEVICES.items(), 1):
            model = TypeBox(frame, models.get(role, Camera.supported_models()), width=12)
            identity = ttk.Combobox(frame, width=34, postcommand=lambda role=role: self._find_devices(role))
            settings = ttk.Button(frame, text='Settings', command=lambda role=role: self.select(role))
            state = ttk.Label(frame, width=18, anchor=tk.W)
            connect = ttk.Button(frame, width=10, command=lambda role=role: self.toggle_callback(role))
            ttk.Label(frame, text=title).grid(row=row, column=0, sticky=tk.W, padx=(0,10))
            model.grid(row=row, column=1, padx=(0,5), pady=1)
            identity.grid(row=row, column=2, padx=(0,5), sticky=tk.W+tk.E)
            state.grid(row=row, column=3, padx=(5,0))
            connect.grid(row=row, column=4, pady=1)
            settings.grid(row=row, column=5, padx=(2,0), pady=1)
            self.rows[role] = SimpleNamespace(model=model, identity=identity, state=state, connect=connect,
                                              settings=settings, found=None)
            model.bind('<<ComboboxSelected>>', lambda event, role=role: self._model_callback(role))
            for widget in (model, identity):
                widget.bind('<FocusIn>', self._show_hint)
        ttk.Button(frame, text='Calibrate cameras', command=self.calibrate_callback) \
            .grid(row=6, column=4, columnspan=2, sticky=tk.W+tk.E, pady=(1,0))
        self.hint_label = ttk.Label(frame, foreground='gray75', anchor=tk.W)
        self.hint_label.grid(row=7, column=1, columnspan=5, sticky=tk.W+tk.E)

        self.properties_frame = ttk.Frame(self.body)
        self.properties_frame.columnconfigure((1, 3, 5), weight=1)
        self.properties_frame.grid(row=7, column=0, columnspan=2, sticky=tk.W+tk.E)
        self.fill()
        self._set_size()

    def _add_title(self, text, row, column=0, columnspan=2):
        frame = ttk.Frame(self.body)
        frame.grid(row=row, column=column, columnspan=columnspan, sticky=tk.W+tk.E, pady=(10,5),
                   padx=(20 if column else 0, 0))
        ttk.Label(frame, text=text, style='title.TLabel').pack(anchor=tk.W)

    def open(self, role=None):
        """Show the window, with the settings of a device if its attribute of System is given, e.g. 'mount'."""
        self.logger.debug('Opening setup window for {}'.format(role))
        self.fill()
        self.select('coarse_camera' if role == 'star_camera' and self._is_shared else role)
        self.deiconify()
        self.lift()

    def _set_size(self):
        """PRIVATE: Start with room for the settings of any device, so that the window stays as it is when they are
        shown. The user can resize it."""
        size = []
        for base in (Mount, Camera):
            names = max((driver._common_properties + driver._driver_properties for driver in base.__subclasses__()),
                        key=len)
            example = SimpleNamespace(available_properties=names, **dict.fromkeys(names))
            example.plate_scale = example.binning = 1
            self._show_settings(example, 'camera')
            size.append(self._get_needed_size())
        self.select(None)
        width, height = (max(sizes) for sizes in zip(*size))
        screen = self.winfo_screenwidth(), self.winfo_screenheight() - 130  # Title and task bar
        self.geometry('{}x{}'.format(min(width, screen[0]), min(height, screen[1])))
        self.minsize(min(self._get_needed_size()[0], screen[0]), min(height // 3, screen[1]))

    def _get_needed_size(self):
        """PRIVATE: tuple of int: The size with which nothing is cropped, with a scrollbar."""
        self.update_idletasks()
        return (self.body.winfo_reqwidth() + self.scroll_frame.scrollbar.winfo_reqwidth() + 5 + 2*int(str(self['padx'])),
                self.winfo_reqheight() - self.scroll_frame.winfo_reqheight() + self.body.winfo_reqheight())

    def _show_message(self, text, is_error=False):
        self.message_label.configure(text=text, foreground='#ff9a8f' if is_error else 'gray75')

    def _show_hint(self, event):
        """PRIVATE: Say what identifies the type of device that is being filled in."""
        for role, row in self.rows.items():
            is_searching = self._search is not None and self._search.role == role
            if event.widget in (row.model, row.identity) and not is_searching:
                self.hint_label['text'] = self.HINT.get(row.model.get().lower(), '')

    def _model_callback(self, role):
        """PRIVATE: Another type was chosen: look for its devices, and fill in the one that is left if there is only one."""
        row = self.rows[role]
        if row.found is not None and row.found.model != row.model.get() and row.identity.get() in row.found.devices:
            self._set_entry(row.identity, '')  # Was chosen from the list of the other type
        self.hint_label['text'] = self.HINT.get(row.model.get().lower(), '')
        self._find_devices(role, can_fill=True)

    def _find_devices(self, role, can_fill=False):
        """PRIVATE: Look for the devices this row can use, for the list of 'Which one'. This can take seconds, so it is
        done in a thread and the list is filled when it is ready."""
        row = self.rows[role]
        model, server = row.model.get().strip().lower(), row.identity.get().rpartition('@')[2]
        if '@' not in row.identity.get():  # Probably the server of the other devices
            others = [other.identity.get() for other in self.rows.values() if other.model.get().strip().lower() == model]
            server = next((other.rpartition('@')[2] for other in others if '@' in other), '')
        if row.found is None or (row.found.model, row.found.server) != (model, server):
            row.identity['values'] = ()  # Are of something else
        if self._search is not None and (self._search.role, self._search.model, self._search.server) == (role, model, server):
            self._search.can_fill |= can_fill
            return  # Is looking already
        base = Mount if role == 'mount' else Camera
        if role == 'receiver' or model not in base.supported_models():
            self.hint_label['text'] = self.HINT.get(model, 'Choose the type first')
            return
        search = SimpleNamespace(role=role, model=model, server=server, can_fill=can_fill, devices=[], problem='',
                                 is_done=False)
        self._search = search

        def run():
            try:
                search.devices = base.get_driver(model).find_devices(server)
            except Exception as err:
                self.logger.debug('Could not look for devices', exc_info=True)
                search.problem = str(err)
            search.is_done = True
        Thread(target=run, name='FindDevices', daemon=True).start()
        self.hint_label['text'] = 'Looking for devices...'
        self.after(50, lambda: self._check_search(search))

    def _check_search(self, search):
        """PRIVATE: Show what was found, once the search is done. Only the latest search counts."""
        if search is not self._search:
            return
        if not search.is_done:
            self.after(50, lambda: self._check_search(search))
            return
        self._search = None
        row = self.rows[search.role]
        if row.model.get().strip().lower() != search.model:
            return
        is_open = self._is_list_open(row.identity)
        had = tuple(row.identity['values'])
        row.found = search
        row.identity['values'] = search.devices
        hint, kind = self.HINT.get(search.model, ''), 'mount' if search.role == 'mount' else 'camera'
        if not search.devices:
            hint = search.problem or {'indi': 'The INDI server has no ' + kind, 'alpaca': 'The Alpaca server has no ' + kind,
                                      'celestron': 'No serial port found. Is the cable plugged in?'}.get(search.model, hint)
        self.hint_label['text'] = hint
        used = {other.identity.get() for role, other in self.rows.items() if role != search.role}
        free = [device for device in search.devices if device not in used]
        if search.can_fill and len(free) == 1 and not row.identity.get().rpartition('@')[0]:
            self._set_entry(row.identity, free[0])
        if is_open and had != tuple(search.devices):  # Show the new list, or the hint below it
            self.tk.call('ttk::combobox::Unpost', row.identity)
            if search.devices:
                row.identity['postcommand'] = ''  # Don't search again
                self.tk.call('ttk::combobox::Post', row.identity)
                row.identity['postcommand'] = lambda: self._find_devices(search.role)

    def _is_list_open(self, box):
        """PRIVATE: bool: If the list of this Combobox is open."""
        popdown = '{}.popdown'.format(box)
        return bool(int(self.tk.call('winfo', 'exists', popdown)) and int(self.tk.call('winfo', 'ismapped', popdown)))

    def _list_profiles(self):
        self.profile_box['values'] = self.profiles.names()
        self._update_profile_buttons()

    def _update_profile_buttons(self):
        """PRIVATE: Only a profile that exists can be loaded or deleted."""
        exists = self._profile_name.get().strip() in self.profiles.names()
        for button in (self.load_button, self.delete_button):
            button.state(['!disabled' if exists else 'disabled'])

    @property
    def _is_location_typed(self):
        """PRIVATE: bool: If the user typed a location that is not used yet."""
        return [entry.get().strip() for entry in self.location_entries] != self._shown_location

    def _update_location_button(self):
        self.location_button['style'] = 'changed.TButton' if self._is_location_typed else 'TButton'

    def _show_location(self):
        """PRIVATE: Fill in the location that is used, over what was typed."""
        try:
            location = self.sys.alignment.get_location_lat_lon_height()
        except AssertionError:  # None yet
            location = '', '', ''
        for entry, value in zip(self.location_entries, location):
            self._set_entry(entry, round(value, 6) if value != '' else '')
        self._shown_location = [entry.get() for entry in self.location_entries]

    @property
    def _is_shared(self):
        """PRIVATE: bool: If the coarse camera is also used as the star camera."""
        return self.sys.star_camera is not None and self.sys.star_camera is self.sys.coarse_camera

    def fill(self):
        """Show the present setup in all entries. A device that is not connected keeps what was written, and so does a
        location that is not used yet. Without a star camera the coarse camera is used as one."""
        if self.sys.star_camera is None and self.sys.coarse_camera is not None and self.sys.coarse_camera.is_init:
            self.sys.add_star_camera_from_coarse()
        self._use_default_alignment()
        if not self._is_location_typed:
            self._show_location()
        for role, row in self.rows.items():
            device = getattr(self.sys, role)
            if device is not None and not (role == 'star_camera' and self._is_shared):
                self._set_entry(row.model, device.model or '')
                self._set_entry(row.identity, '' if device.identity is None else device.identity)
        self._list_profiles()
        self.update()

    @staticmethod
    def _set_entry(entry, value):
        is_locked = entry.instate(['disabled'])
        entry.state(['!disabled'])
        entry.delete(0, 'end')
        entry.insert(0, str(value))
        if is_locked: entry.state(['disabled'])

    def get_state(self, role):
        """str: 'connected', 'failed' (could not be connected), 'shared' (is the coarse camera) or 'off'."""
        device = getattr(self.sys, role)
        if role == 'star_camera' and self._is_shared:
            return 'failed' if role in self.failed else 'shared'
        if device is not None:
            return 'connected' if device.is_init else 'failed'
        return 'failed' if role in self.failed else 'off'

    def update(self):
        """Update what can change by itself: the alignment and the state of the devices."""
        self.update_alignment()
        self._update_location_button()
        for role, row in self.rows.items():
            state = self.get_state(role)
            is_connected = state == 'connected'
            text, colour = {'connected': ('Connected', '#6fcf73'), 'failed': ('Connection failed', '#ff9a8f'),
                            'shared': ('Uses coarse camera', 'gray70'), 'off': ('Not connected', 'gray70')}[state]
            row.state.configure(text=text, foreground=colour)
            row.connect['text'] = 'Disconnect' if is_connected else 'Connect'
            row.settings.state(['!disabled' if is_connected else 'disabled'])
            for widget in (row.model, row.identity):  # They say what is connected
                widget.state(['disabled' if is_connected else '!disabled'])
        if not self._update_stop:
            self.after(self._update_after, self.update)

    def start(self, after=None):
        """Give number of milliseconds to wait between updates."""
        if after is not None: self._update_after = after
        self._update_stop = False
        self.update()

    def stop(self):
        """Stop updating."""
        self._update_stop = True

    def _check_idle(self):
        """PRIVATE: These settings are used while tracking and aligning."""
        assert not self.sys.control_loop_thread.is_running and not self.sys.is_aligning, 'Stop tracking first'

    def location_callback(self):
        try:
            self._check_idle()
            lat, lon, height = (float(entry.get()) for entry in self.location_entries)
            assert -90 <= lat <= 90, 'The latitude must be from -90 to 90'
            assert -360 <= lon <= 360, 'The longitude must be from -360 to 360'
            self._set_location(lat, lon, height)
            self._show_message('Location set.')
        except Exception as err:
            ErrorPopup(self, err, self.logger)
        self.fill()

    def kstars_location_callback(self):
        """Take the location that is set in KStars now."""
        try:
            self._check_idle()
            server = self.get_kstars_server()
            try:
                *location, name = read_kstars_location()
                if server is not None:
                    server.set_kstars_location(location)
            except AssertionError:  # Closed, or not on Linux. Then it is only known if KStars is connected
                self.logger.debug('KStars did not give its location', exc_info=True)
                location, name = server.kstars_location if server is not None else None, ''
                assert location is not None, 'KStars is not open. Open it, wait until it has started, and try again.'
            self._set_location(*location)
            self._show_message('Location from KStars: {}.'.format(name or format_location(location)))
        except Exception as err:
            ErrorPopup(self, err, self.logger)
        self.fill()

    def _set_location(self, lat, lon, height):
        alignment = self.sys.alignment
        alignment.set_location_lat_lon(lat, lon, height)
        if alignment.method in ('enu', 'equatorial'):  # Depends on the location
            alignment.set_alignment(alignment.method)
        self._show_location()

    def _use_default_alignment(self):
        """PRIVATE: Without an alignment, take the mount's angles as they are."""
        if not self.sys.alignment.is_aligned and self.sys.alignment.is_located and self.sys.mount is not None \
                and not self.sys.is_aligning:
            self.sys.use_mount_angles()

    def check_callback(self):
        """Open the window that checks the alignment with a star or planet."""
        if self.pointing_window is None:
            # Belongs to the main window, to stay open next to the camera when Setup is closed
            self.pointing_window = PointingWindow(self.master, self.sys, self.logger, on_change=self.update_alignment)
        self.pointing_window.open()

    @property
    def missing_for_alignment(self):
        """list of str: What to do before the alignment can be checked or made."""
        return [text for text, is_missing in (
            ('set the location', not self.sys.alignment.is_located),
            ('connect the mount', self.sys.mount is None or not self.sys.mount.is_init)) if is_missing]

    def update_alignment(self):
        """Show how the telescope is aligned."""
        state = get_alignment_state(self.sys)
        text, colour = state.text, ALIGNMENT_COLOURS[state.level]
        missing = self.missing_for_alignment
        if self.sys.is_aligning and not self.sys.is_calibrating:
            text, colour = 'Aligning...', 'white'
        elif missing:
            text, colour = ' and '.join(missing).capitalize() + ' first', ALIGNMENT_COLOURS['none']
        self.alignment_label.configure(text=text, foreground=colour)
        for button in (self.check_button, self.star_alignment_button):
            button.state(['disabled' if missing else '!disabled'])

    def star_alignment_callback(self):
        """Explain what the alignment on the stars does before the telescope moves."""
        try:
            self._check_idle()
            assert self.sys.mount is not None and self.sys.mount.is_init, 'Connect the mount first'
            assert self.sys.star_camera is not None and self.sys.star_camera.is_init, \
                'Connect the coarse camera or a star camera first'
            assert self.sys.alignment.is_located, 'Set the location first'
        except Exception as err:
            ErrorPopup(self, err, self.logger)
            return
        warning = '' if can_recognise_stars(self.sys.star_camera) else (
            'The star camera sees {:.1f}\u00b0 \u00d7 {:.1f}\u00b0. That is probably too little to recognise the stars: about '
            '8\u00b0 \u00d7 6\u00b0 is needed. Use Check alignment instead.'.format(*get_view_size(self.sys.star_camera)))
        ConfirmPopup(self, 'Align on the stars', STAR_ALIGNMENT_HELP, 'Start', self._align_on_stars, warning)

    def _align_on_stars(self):
        try:
            self._check_idle()
            self.sys.do_auto_star_alignment()
        except Exception as err:
            ErrorPopup(self, err, self.logger)
        self.fill()

    def calibrate_callback(self):
        if self.calibration_window is None:
            self.calibration_window = CalibrationWindow(self, self.sys, self.logger, on_apply=self._reload_settings)
        self.calibration_window.open()

    def _reload_settings(self):
        """PRIVATE: The settings of the cameras were changed elsewhere."""
        role = next((role for role in DEVICES if self.settings_form is not None
                     and getattr(self.sys, role) is self.settings_form.item), None)
        if role is not None:
            self.select(role)

    def _unshare(self):
        """PRIVATE: Remove the star camera but keep the coarse camera, which is the same one. Removing a camera
        disconnects it, so it is connected again, with its settings."""
        wanted = get_profile(self.sys)['devices']['coarse_camera']
        self.sys.clear_star_camera()
        coarse = self.sys.coarse_camera
        coarse.initialize()
        apply_settings(coarse, wanted['settings'])

    def toggle_callback(self, role):
        if self.get_state(role) == 'connected':
            self.disconnect_callback(role)
        else:
            self.connect_callback(role)

    def connect_callback(self, role):
        self.logger.debug('Setup connect clicked for ' + role)
        problems = []
        try:
            self._check_idle()
            row, old = self.rows[role], getattr(self.sys, role)
            model, identity = row.model.get().strip(), row.identity.get().strip()
            assert model and identity, 'Fill in the type and which one it is'
            if role == 'star_camera' and self._is_shared:
                coarse = self.sys.coarse_camera
                assert (model, identity) != (coarse.model, str(coarse.identity)), \
                    'This is the coarse camera. It is used for the stars already'
            self._busy('Connecting...')
            self.failed.add(role)  # Until it is connected
            if role == 'star_camera' and self._is_shared:
                self._unshare()
                old = None
            if old is not None and old.model == model and str(old.identity) == identity:
                if not old.is_init: old.initialize()
            else:
                if role == 'coarse_camera' and self._is_shared:
                    self.sys.clear_star_camera()  # Is the old one
                if role == 'mount' and self.loaded['devices'].get('mount') and not self._is_loaded(role, model, identity):
                    self.sys.alignment.clear_alignment()  # Was that of another mount
                device = getattr(self.sys, 'add_' + role)(model=model, identity=identity,
                                                          name=DEVICES[role].replace(' c', 'C'))
                self.failed.discard(role)
                if self._is_loaded(role, model, identity):  # It had settings before
                    problems = apply_settings(device, self.loaded['devices'][role]['settings'])
            self.failed.discard(role)
            self._show_message('\n'.join(['{} connected{}'.format(DEVICES[role], ', but:' if problems else '.')]
                                         + problems), is_error=bool(problems))
        except Exception as err:
            self._show_message('')
            ErrorPopup(self, err, self.logger)
        self.fill()
        self.select(role)

    def _is_loaded(self, role, model, identity):
        """PRIVATE: bool: If the settings of this device are in the loaded profile, or are from before disconnecting."""
        loaded = self.loaded['devices'].get(role)
        return isinstance(loaded, dict) and (loaded['model'], str(loaded['identity'])) == (model, identity)

    def disconnect_callback(self, role):
        """Disconnect a device. What it is stays filled in and its settings are kept, to connect it again."""
        self.logger.debug('Setup disconnect clicked for ' + role)
        try:
            self._check_idle()
            devices = get_profile(self.sys)['devices']
            self.loaded = {**self.loaded, 'devices': {**self.loaded['devices'], role: devices[role]}}
            if role == 'coarse_camera' and self._is_shared: self.sys.clear_star_camera()
            getattr(self.sys, 'clear_' + role)()
            is_replaced = role == 'star_camera' and self.sys.coarse_camera is not None
            self._show_message('{} disconnected.{}'.format(
                DEVICES[role], ' The coarse camera is used for the stars.' if is_replaced else ''))
        except Exception as err:
            ErrorPopup(self, err, self.logger)
        self.fill()
        self.select(None)

    def _busy(self, text):
        """PRIVATE: Say so before something that takes a while."""
        self._show_message(text)
        self.update_idletasks()

    def load_callback(self):
        name = self.profile_box.get().strip()
        try:
            self._check_idle()
            assert name, 'Choose a profile first'
            assert name in self.profiles.names(), 'There is no profile {!r}'.format(name)
            profile = self.profiles.load(name)
            self._busy('Connecting the devices of {}...'.format(name))
            problems = apply_profile(self.sys, profile)
        except Exception as err:
            self._show_message('')
            ErrorPopup(self, err, self.logger)
            return
        self.loaded = profile
        for role, row in self.rows.items():  # Also those that did not connect, to try again
            wanted = profile['devices'].get(role, {'model': '', 'identity': ''})
            if wanted == 'coarse_camera':
                wanted = {'model': '', 'identity': ''}
            self._set_entry(row.model, wanted['model'])
            self._set_entry(row.identity, wanted['identity'])
        self.failed = {role for role in profile['devices'] if getattr(self.sys, role) is None}
        self._show_location()
        self.fill()
        self.select(None)
        if problems:
            self._show_message('Loaded {}, but:\n'.format(name) + '\n'.join(problems), is_error=True)
        elif not self.sys.alignment.is_aligned:
            self._show_message('Loaded {}. Align the telescope next.'.format(name))
        else:
            self._show_message('Loaded {}. Alignment: {}.'.format(name, get_alignment_state(self.sys).text.lower()))

    def get_profile(self):
        """dict: The present setup. A device that is written here but not connected is in it too, with the settings from
        the loaded profile, so that saving while a cable is unplugged doesn't lose it."""
        profile, loaded = get_profile(self.sys), self.loaded['devices']
        for role, row in self.rows.items():
            model, identity = row.model.get().strip(), row.identity.get().strip()
            is_replaced = role == 'star_camera' and self._is_shared  # By the coarse camera, while it is not connected
            if not model or not identity or role in profile['devices'] and not is_replaced:
                continue
            if self._is_loaded(role, model, identity):
                profile['devices'][role] = loaded[role]
            else:
                profile['devices'][role] = {'model': model, 'identity': identity, 'name': role, 'settings': {}}
        if 'coarse_camera' in profile['devices']:
            profile['devices'].setdefault('star_camera', 'coarse_camera')
        return profile

    def save_callback(self):
        name = self.profile_box.get().strip()
        try:
            assert name, 'Type a name for the profile first'
            if name in self.profiles.names() and not messagebox.askyesno(
                    'Save profile', 'Replace the profile {!r} with this setup?'.format(name), parent=self):
                return
            profile = self.get_profile()
            self.profiles.save(name, profile)
        except Exception as err:
            ErrorPopup(self, err, self.logger)
            return
        self.loaded = profile
        self._list_profiles()
        self._show_message('Saved {}.{}'.format(name, ' The alignment on the stars is not saved: align again next time.'
                                                if self.sys.alignment.method in ('observations', 'objects') else ''))

    def delete_callback(self):
        name = self.profile_box.get().strip()
        try:
            assert name in self.profiles.names(), 'There is no profile {!r}'.format(name)
            if messagebox.askyesno('Delete profile', 'Delete the profile {!r}?'.format(name), parent=self):
                self.profiles.delete(name)
                self._list_profiles()
                self.profile_box.set('')
                self._show_message('Deleted {}.'.format(name))
        except Exception as err:
            ErrorPopup(self, err, self.logger)

    def select(self, role):
        """Show the settings of a device, or none."""
        device = getattr(self.sys, role) if role is not None else None
        if device is None or not device.is_init or role == 'star_camera' and self._is_shared:
            self._clear_settings()
            ttk.Label(self.properties_frame, text='Click Settings next to a device to see and change its settings.',
                      style='small.TLabel').pack(anchor=tk.W, pady=(10,0))
            return
        self._show_settings(device, DEVICES[role].lower(), lambda: self.set_properties(role))
        self.rows[role].settings['style'] = 'selected.TButton'
        self._fit_width()
        self.scroll_frame.fit()
        if self.scroll_frame.is_scrolling:
            self.scroll_frame.canvas.yview_moveto(self.properties_frame.winfo_y() / self.body.winfo_reqheight())

    def _fit_width(self, event=None):
        """PRIVATE: Make the window wider if the settings don't fit, e.g. as the user made it narrower."""
        needed = self._get_needed_size()[0]
        if self.winfo_viewable() and needed > self.winfo_width():
            self.geometry('{}x{}'.format(needed, self.winfo_height()))

    def _clear_settings(self):
        for child in self.properties_frame.winfo_children():
            child.destroy()
        self.settings_form = None
        for row in self.rows.values():
            row.settings['style'] = 'TButton'

    def _show_settings(self, device, name, callback=None):
        """PRIVATE: Show the settings of this device, with a button that calls callback."""
        self._clear_settings()
        ttk.Label(self.properties_frame, text='Settings of the ' + name, style='title.TLabel') \
            .pack(anchor=tk.W, pady=(10,5))
        self.settings_form = SettingsForm(self.properties_frame, device,
                                          on_error=lambda err: ErrorPopup(self, err, self.logger))
        self.settings_form.bind('<<Renamed>>', self._fit_width)
        self.settings_form.pack(fill=tk.X)
        ttk.Label(self.properties_frame, text='An empty field means no limit, or not used.', style='small.TLabel') \
            .pack(anchor=tk.W, pady=(5,0))
        self.settings_button = ttk.Button(self.properties_frame, text='Apply settings', command=callback)
        self.settings_button.pack(fill=tk.X, pady=(5,0))
        self.settings_form.bind('<<Edited>>', lambda event: self._update_settings_button())

    def _update_settings_button(self):
        self.settings_button['style'] = 'changed.TButton' if self.settings_form.is_changed() else 'TButton'

    def set_properties(self, role):
        """Set those that were changed."""
        was_equatorial = self.sys.is_mount_equatorial
        if self.settings_form.apply():
            self.select(role)
            self._show_message('Settings of the {} applied.'.format(DEVICES[role].lower()))
        if self.sys.is_mount_equatorial != was_equatorial and self.sys.alignment.is_located:
            self.sys.use_mount_angles()  # Its angles mean something else now
            self.update_alignment()


class TargetFrame(ttk.Frame):
    """Extends tkinter.Frame for controlling System.target"""
    def __init__(self, master, pypogs_system, logger):
        self.logger = logger
        self.logger.debug('Creating TargetFrame')
        super().__init__(master)
        self.sys = pypogs_system
        self._update_after = 1000
        self._update_stop = True
        self._highest = (None, '')  # What the highest altitude was calculated for, and its text
        # Create widgets and layout
        self.columnconfigure(0, weight=1)
        ttk.Label(self, text='Target', style='title.TLabel').grid(row=0, column=0, sticky=tk.W)
        self.kstars_place = ttk.Frame(self)  # For the button Open KStars
        self.kstars_place.grid(row=0, column=1, padx=(0,2))
        ttk.Button(self, text='Set Target', command=self.manual_button_callback, width=15).grid(row=0, column=2)
        self.status_label = ttk.Label(self, justify=tk.LEFT)
        self.update()
        self.status_label.grid(row=1, column=0, columnspan=3, sticky=tk.W, pady=2)
        self.manual_popup = None

    def update(self):
        self.logger.debug('TargetFrame got update request')
        """Update the target status"""
        target = self.sys.target
        target_string = target_name(target)
        t_start, t_end = target.start_time, target.end_time
        end = seconds_until(t_end)
        # How long until it arrives or ends is shown by ReadoutFrame
        when_string = 'No end time' if target.has_target and end is None else 'Is over' if end is not None and end <= 0 else ''
        times = [t.strftime('%H:%M:%S') if t is not None else '--:--:--' for t in (t_start, t_end)]
        times_string = '{} to {} UTC'.format(*times) if t_start is not None or t_end is not None else ''
        highest_string = self._get_highest_string()
        try:
            itrf_xyz = self.sys.get_itrf_direction_of_target()
            enu_altaz = self.sys.alignment.get_enu_altaz_from_itrf_xyz(itrf_xyz)
            altaz_string = 'Now at altitude {:.1f}{}, azimuth {}'.format(enu_altaz[0], DEG, format_azimuth(enu_altaz[1]))
        except AssertionError:
            altaz_string = ''
        lines = target_string, times_string, when_string, highest_string, altaz_string
        self.status_label['text'] = '\n'.join(line for line in lines if line)

        if not self._update_stop:
            self.after(self._update_after, self.update)

    def _get_highest_string(self):
        """PRIVATE: Calculated once for each target, as it takes a while."""
        target = self.sys.target
        key = (target.target_object, target.start_time, target.end_time, self.sys.alignment.is_located)
        if self._highest[0] is None or any(a is not b for a, b in zip(key, self._highest[0])):
            try:
                highest = highest_altitude(self.sys)
                text = '' if highest is None else 'Highest {:.0f}{}'.format(highest, DEG)
            except Exception:
                self.logger.debug('Could not calculate highest altitude', exc_info=True)
                text = ''
            self._highest = (key, text)
        return self._highest[1]

    def start(self, after=None):
        """Give number of milliseconds to wait between updates."""
        if after is not None: self._update_after = after
        self._update_stop = False
        self.update()

    def stop(self):
        """Stop updating."""
        self._update_stop = True

    def manual_button_callback(self):
        self.logger.debug('TargetFrame manual button clicked')
        try:
            if self.manual_popup is None:
                self.manual_popup = self.ManualPopup(self)
            else:
                self.manual_popup.update()
                self.manual_popup.deiconify()
        except Exception as err:
            self.logger.debug('Could not open manual popup', exc_info=True)
            ErrorPopup(self, err, self.logger)

    class ManualPopup(tk.Toplevel):
        """Extends tk.Toplevel for setting target manually."""
        def __init__(self, master):
            super().__init__(master, padx=10, pady=10, bg=ttk.Style().lookup('TFrame', 'background'))
            self.logger = master.logger
            self.title('Target')
            self.resizable(False, False)
#            self.grab_set() #Grab control
            gap = round(6*get_text_scale())
            tle_frame = ttk.Frame(self)
            tle_frame.grid(row=0, column=0, columnspan=2, sticky=tk.W+tk.E)
            tle_frame.columnconfigure(0, weight=1)
            ttk.Label(tle_frame, text='Satellite, from the two lines of its TLE', style='title.TLabel') \
                .grid(row=0, column=0, sticky=tk.W, pady=(0,gap))
            self.tle_line1_entry = ttk.Entry(tle_frame, width=70, font='TkFixedFont')
            self.tle_line1_entry.grid(row=1, column=0, sticky=tk.W+tk.E, pady=1)
            self.tle_line2_entry = ttk.Entry(tle_frame, width=70, font='TkFixedFont')
            self.tle_line2_entry.grid(row=2, column=0, sticky=tk.W+tk.E, pady=1)
            ttk.Button(tle_frame, text='Set satellite', command=self.tle_callback) \
                .grid(row=3, column=0, sticky=tk.W+tk.E, pady=(gap,0))

            self.columnconfigure((0,1), weight=1, uniform='half')
            radec_frame = ttk.Frame(self)
            radec_frame.grid(row=1, column=0, sticky=tk.W+tk.E, padx=(0,2*gap), pady=(4*gap,0))
            time_frame = ttk.Frame(self)
            time_frame.grid(row=1, column=1, sticky=tk.W+tk.E, pady=(4*gap,0))
            entries = []
            for frame, title, names in ((radec_frame, 'Star, from its position', ('RA (\u00b0)', 'Dec (\u00b0)')),
                                        (time_frame, 'When to track (optional)', ('Start (UTC)', 'End (UTC)'))):
                frame.columnconfigure((1,2), weight=1)
                ttk.Label(frame, text=title, style='title.TLabel') \
                    .grid(row=0, column=0, columnspan=3, sticky=tk.W, pady=(0,gap))
                for row, name in enumerate(names, start=1):
                    ttk.Label(frame, text=name).grid(row=row, column=0, sticky=tk.W, padx=(0,gap))
                    entry = ttk.Entry(frame, width=20, font='TkFixedFont')
                    entry.grid(row=row, column=1, columnspan=2, sticky=tk.W+tk.E, pady=1)
                    entries.append(entry)
            self.ra_entry, self.dec_entry, self.start_entry, self.end_entry = entries
            ttk.Button(radec_frame, text='Set star', command=self.radec_callback) \
                .grid(row=3, column=0, columnspan=3, sticky=tk.W+tk.E, pady=(gap,0))
            ttk.Button(time_frame, text='Set times', command=self.set_time_callback) \
                .grid(row=3, column=0, columnspan=2, sticky=tk.W+tk.E, pady=(gap,0))
            ttk.Button(time_frame, text='Clear times', command=self.clear_time_callback) \
                .grid(row=3, column=2, sticky=tk.W+tk.E, padx=(2,0), pady=(gap,0))

            self.protocol('WM_DELETE_WINDOW', self.withdraw)
            self.update()

        def update(self):
            self.logger.debug('ManualPopup got update request')
            """Read the target status and fill in fields."""
            target = self.master.sys.target.target_object
            # Clear everything
            self.tle_line1_entry.delete(0, 'end')
            self.tle_line2_entry.delete(0, 'end')
            self.ra_entry.delete(0, 'end')
            self.dec_entry.delete(0, 'end')
            # Fill with current
            if isinstance(target, SkyCoord):
                ra = target.ra.to_value('deg')
                dec = target.dec.to_value('deg')
                self.ra_entry.insert(0, str(ra))
                self.dec_entry.insert(0, str(dec))
            elif isinstance(target, EarthSatellite):
                (l1, l2) = self.master.sys.target.get_tle_raw()
                self.tle_line1_entry.insert(0, l1)
                self.tle_line2_entry.insert(0, l2)
            else:
                self.logger.debug('No target set, leaving clear.')
            # Clear times
            self.start_entry.delete(0, 'end')
            self.end_entry.delete(0, 'end')
            # Set with current
            t_start = self.master.sys.target.start_time
            t_end = self.master.sys.target.end_time
            self.start_entry.insert(0, str(t_start)[:19] if t_start is not None else '')
            self.end_entry.insert(0, str(t_end)[:19] if t_end is not None else '')
            self.master.update()

        def tle_callback(self):
            try:
                line1 = self.tle_line1_entry.get()
                line2 = self.tle_line2_entry.get()
                self.master.sys.target.set_target_from_tle((line1, line2))
                self.clear_time_callback()
                #self.update() called in clear_time_callback()
            except Exception as err:
                ErrorPopup(self, err, self.logger)
        def radec_callback(self):
            try:
                ra = self.ra_entry.get()
                dec = self.dec_entry.get()
                self.master.sys.target.set_target_from_ra_dec(ra, dec)
                self.clear_time_callback()
                #self.update() called in clear_time_callback()
            except Exception as err:
                ErrorPopup(self, err, self.logger)
        def set_time_callback(self):
            try:
                start = self.start_entry.get()
                self.logger.debug(start)
                start = None if not start.strip() else apy_time(start)
                self.logger.debug(start)
                end = self.end_entry.get()
                self.logger.debug(end)
                end = None if not end.strip() else apy_time(end)
                self.logger.debug(start)
                self.master.sys.target.set_start_end_time(start, end)
                self.update()
            except Exception as err:
                ErrorPopup(self, err, self.logger)
        def clear_time_callback(self):
            try:
                self.start_entry.delete(0, 'end')
                self.start_entry.insert(0, '')
                self.end_entry.delete(0, 'end')
                self.end_entry.insert(0, '')
                self.master.sys.target.clear_start_end_time()
                self.update()
            except Exception as err:
                ErrorPopup(self, err, self.logger)


class AlignmentFrame(ttk.Frame):
    """Extends tkinter.Frame for showing System.alignment"""
    def __init__(self, master, pypogs_system, logger, setup_window):
        self.logger = logger
        self.logger.debug('Creating AlignmentFrame')
        super().__init__(master)
        self.sys = pypogs_system
        self.setup_window = setup_window
        self._update_after = 1000
        self._update_stop = True
        # Create widgets and layout
        self.columnconfigure(0, weight=1)
        self.status_label = ttk.Label(self, justify=tk.LEFT)
        self.status_label.grid(row=0, column=0, sticky=tk.W)
        self.alignment_label = ttk.Label(self, justify=tk.LEFT, anchor=tk.W, wraplength=round(370*get_text_scale()))
        self.alignment_label.grid(row=1, column=0, sticky=tk.W)
        self.check_button = ttk.Button(self, text='Check alignment', width=15, command=setup_window.check_callback)
        self.check_button.grid(row=0, rowspan=2, column=1, sticky=tk.E)
        self.update() # Sets status

    def update(self):
        """Update the alignment status"""
        self.logger.debug('AlignmentFrame got update request')
        try:
            loc_string = 'Location: ' + format_location(self.sys.alignment.get_location_lat_lon_height())
        except AssertionError:
            loc_string = 'No location'
        self.status_label['text'] = loc_string
        state = get_alignment_state(self.sys)
        self.alignment_label.configure(text='Alignment: ' + state.text[0].lower() + state.text[1:],
                                       foreground=ALIGNMENT_COLOURS[state.level])
        self.check_button.state(['disabled' if self.setup_window.missing_for_alignment else '!disabled'])

        if not self._update_stop:
            self.after(self._update_after, self.update)

    def start(self, after=None):
        """Give number of milliseconds to wait between updates."""
        if after is not None: self._update_after = after
        self._update_stop = False
        self.update()

    def stop(self):
        """Stop updating."""
        self._update_stop = True


# The values under Details: title, and for each row its name and keys in ControlLoopThread.state_cache or Mount.state_cache.
# Two keys are altitude and azimuth, unless the name says otherwise
DETAILS = (
    ('Control loop', (
        ('Axis speed (' + DEG + '/s)', 'alt_rate', 'azi_rate'),
        ('Axis error (\u2033)', 'err_alt', 'err_azi'),
        ('Correction (\u2033/s)', 'fb_alt', 'fb_azi'),
        ('Accumulated error (\u2033 s)', 'int_alt', 'int_azi'),
        ('Updates per second', 'freq'))),
    ('Coarse camera', (
        ('Sees the target', 'ct_has_track'),
        ('Error now (\u2033)', 'ct_track_alt', 'ct_track_azi'),
        ('Error, average (\u2033)', 'ct_mean_alt', 'ct_mean_azi'),
        ('Error, total RMS (\u2033)', 'ct_rmse'),
        ('Scatter of position (\u2033)', 'ct_track_sd'),
        ('Search centre in image: up, right (\u2033)', 'ct_search_y', 'ct_search_x'),
        ('Search radius (\u2033)', 'ct_search_rad'))),
    ('Fine camera', (
        ('Sees the target', 'ft_has_track'),
        ('Error now (\u2033)', 'ft_track_alt', 'ft_track_azi'),
        ('Error, average (\u2033)', 'ft_mean_alt', 'ft_mean_azi'),
        ('Error, total RMS (\u2033)', 'ft_rmse'),
        ('Scatter of position (\u2033)', 'ft_track_sd'),
        ('Search centre in image: up, right (\u2033)', 'ft_search_y', 'ft_search_x'),
        ('Search radius (\u2033)', 'ft_search_rad'))),
)


def format_detail(key, value):
    """str: A value of a state cache, or a dash if there is none."""
    if value is None:
        return '\u2013'
    if key.endswith('has_track'):
        return 'Yes' if value else 'No'
    return ('{:.3f}' if key.endswith('_rate') else '{:.1f}').format(value)


class StatusFrame(ttk.Frame):
    """Extends tkinter.Frame for displaying Mount status"""
    def __init__(self, master, pypogs_system, logger):
        self.logger = logger
        self.logger.debug('Creating StatusFrame')
        super().__init__(master)
        self.sys = pypogs_system
        self._update_stop = True
        self._update_after = 1000
        # Create widgets and layout
        ttk.Label(self, text='Telescope', style='title.TLabel').grid(row=0, column=0, columnspan=2, sticky=tk.W)
        self.columnconfigure(1, weight=1)
        self.summary_labels = {}
        for i, name in enumerate(('Mode', 'Altitude', 'Azimuth')):
            ttk.Label(self, text=name).grid(row=2+i, column=0, sticky=tk.W, pady=1)
            self.summary_labels[name] = ttk.Label(self)
            self.summary_labels[name].grid(row=2+i, column=1, sticky=tk.E, pady=1)
        self.details_frame = CollapsibleFrame(self, 'Details')
        self.details_frame.grid(row=7, column=0, columnspan=2, sticky=tk.W+tk.E, pady=(8,0))
        self._add_details()
        self.update() # Sets status

    def _add_details(self):
        """PRIVATE: Create the table under Details."""
        body = self.details_frame.body
        body.columnconfigure(0, weight=1)
        body.columnconfigure((1,2), minsize=round(75*get_text_scale()))
        self.detail_labels = {}  # For each key of the state caches
        row = 0
        for title, details in DETAILS:
            for column, text in enumerate((title, 'Altitude', 'Azimuth')):
                ttk.Label(body, text=text, style='small.TLabel' if column else 'title.TLabel') \
                    .grid(row=row, column=column, sticky=tk.E if column else tk.W, pady=(6 if row else 0, 0))
            for name, *keys in details:
                row += 1
                ttk.Label(body, text=name).grid(row=row, column=0, sticky=tk.W)
                for i, key in enumerate(keys):
                    self.detail_labels[key] = ttk.Label(body)
                    if len(keys) == 1:  # Of neither axis
                        self.detail_labels[key].grid(row=row, column=1, columnspan=2)
                    else:
                        self.detail_labels[key].grid(row=row, column=1+i, sticky=tk.E)
            row += 1

    def update(self):
        """Update status once. Auto update with start() and stop() instead."""
        self.logger.debug('StatusFrame got update request')
        state = self.sys.control_loop_thread.state_cache
        mount_state = self.sys.mount.state_cache if self.sys.mount is not None else None
        values = {**(mount_state or {}), **state}
        for key, label in self.detail_labels.items():
            label['text'] = format_detail(key, values.get(key))
        self._update_summary(state)
        if not self._update_stop:
            self.after(self._update_after, self.update)

    def _update_summary(self, state):
        """PRIVATE: Show the few values that matter most."""
        def show(value, text): return '\u2013' if value is None else text.format(value)
        mount = self.sys.mount
        tracking = self.sys.control_loop_thread.is_running
        position = mount.state_cache if mount is not None and mount.is_init else {}
        for name, text in (('Mode', MODE_NAMES.get(state['mode'], 'Starting' if tracking else 'Not tracking')),
                           ('Altitude', show(position.get('alt'), '{:.2f}' + DEG)),
                           ('Azimuth', '\u2013' if position.get('azi') is None else format_azimuth(position['azi'], 2))):
            self.summary_labels[name]['text'] = text

    def start(self, after=None):
        """Give number of milliseconds to wait between updates."""
        if after is not None: self._update_after = after
        self._update_stop = False
        self.update()

    def stop(self):
        """Stop updating."""
        self._update_stop = True


class MountControlFrame(ttk.Frame):
    """Extends tkinter.Frame for manual control of Mount"""
    def __init__(self, master, pypogs_system, logger):
        self.logger = logger
        self.logger.debug('Creating ManualControlFrame')
        super().__init__(master)
        self.sys = pypogs_system
        # Create widgets and layout
        self.columnconfigure((0,1), weight=1)
        ttk.Label(self, text='Altitude (\u00b0)').grid(row=2, column=0)
        self.alt_spinbox = ttk.Spinbox(self, from_=0, to=90, width=10, justify=tk.CENTER)
        self.alt_spinbox.grid(row=3, column=0)
        ttk.Label(self, text='Azimuth (\u00b0)').grid(row=4, column=0)
        self.azi_spinbox = ttk.Spinbox(self, from_=-180, to=360, width=10, justify=tk.CENTER)
        self.azi_spinbox.grid(row=5, column=0)

        rb_frame = ttk.Frame(self)
        rb_frame.grid(row=2, rowspan=4, column=1)
        ttk.Label(rb_frame, text='Coordinates').grid()
        self.coord_variable = tk.IntVar()
        self._filled = ['', '']  # What fill() wrote, to see if the user typed something else
        self.coord_variable.trace_add('write', lambda *_: self._get_typed() == self._filled and self.fill())
        ttk.Radiobutton(rb_frame, text='Mount as sent (COM)', variable=self.coord_variable, value=COMMAND).grid(sticky=tk.W)
        ttk.Radiobutton(rb_frame, text='Mount axes (MNT)', variable=self.coord_variable, value=MOUNT).grid(sticky=tk.W)
        ttk.Radiobutton(rb_frame, text='Horizon (ENU)', variable=self.coord_variable, value=ENU).grid(sticky=tk.W)

        ttk.Button(self, text='Stop', command=self.stop_button_callback, width=15) \
            .grid(row=6, column=0, sticky=tk.W+tk.E, pady=(5,0))
        ttk.Button(self, text='Move the telescope', command=self.send_button_callback, width=15) \
            .grid(row=6, column=1, sticky=tk.W+tk.E, padx=(2,0), pady=(5,0))

    def _get_typed(self):
        return [box.get() for box in (self.alt_spinbox, self.azi_spinbox)]

    def fill(self):
        """Fill in where the telescope points now, in the chosen coordinates. A fixed position there would send it across the
        sky with one click."""
        texts = '', ''
        try:
            assert self.sys.mount is not None and self.sys.mount.is_init, 'No mount or not initialised'
            position = self.sys.mount.state_cache['alt'], self.sys.mount.state_cache['azi']
            convert = {MOUNT: self.sys.alignment.get_mnt_altaz_from_com_altaz,
                       ENU: self.sys.alignment.get_enu_altaz_from_com_altaz}.get(self.coord_variable.get())
            if convert is not None: position = convert(position)
            texts = ['{:.2f}'.format(float(angle) + 0.) for angle in position]
        except Exception:
            self.logger.debug('Position is not known', exc_info=True)
        for box, text in zip((self.alt_spinbox, self.azi_spinbox), texts):
            box.delete(0, 'end')
            box.insert(0, text)
        self._filled = self._get_typed()

    def stop_button_callback(self):
        self.logger.debug('MountControlFrame stop clicked')
        try:
            assert self.sys.mount is not None and self.sys.mount.is_init, 'No mount or not initialised'
            self.sys.mount.stop()
        except Exception as err:
            self.logger.debug('Could not stop the mount', exc_info=True)
            ErrorPopup(self, err, self.logger)

    @staticmethod
    def _read(box, name):
        try:
            return float(box.get())
        except ValueError:
            raise ValueError('The {} has to be a number'.format(name)) from None

    def send_button_callback(self):
        self.logger.debug('MountControlFrame send clicked')
        try:
            alt, azi = (self._read(box, name) for box, name in ((self.alt_spinbox, 'altitude'), (self.azi_spinbox, 'azimuth')))
            assert 0 <= alt <= 90, 'The altitude must be from 0 to 90'
            assert -360 <= azi <= 360, 'The azimuth must be from -360 to 360'
            assert self.sys.mount is not None and self.sys.mount.is_init, 'Connect the mount first'
            assert not self.sys.control_loop_thread.is_running and not self.sys.is_aligning, 'Stop tracking first'
            convert = {MOUNT: self.sys.alignment.get_com_altaz_from_mnt_altaz,
                       ENU: self.sys.alignment.get_com_altaz_from_enu_altaz}.get(self.coord_variable.get())
            command = (alt, azi) if convert is None else convert((alt, azi))
            self.logger.debug('Move to: ' + str(command))
            self.sys.mount.move_to_alt_az(*command, block=False)
        except Exception as err:
            ErrorPopup(self.master, err, self.logger)


class ErrorPopup(tk.Toplevel):
    """Extends tkinter.Toplevel for error popups"""
    def __init__(self, master, error, logger):
        logger.debug('ErrorPopup: Got error: ' + str(error))
        super().__init__(master, padx=10, pady=10, bg=ttk.Style().lookup('TFrame', 'background'))
        self.title('Error')
        window = master.winfo_toplevel()
        if window.winfo_viewable():  # Else this one would be hidden as well
            self.transient(window)  # Stays above it: a hidden popup makes all windows look frozen
        self.grab_set() #Grab control
        ttk.Label(self, text=str(error), wraplength=round(500*get_text_scale())).pack(padx=20, pady=(0,10))
        ttk.Button(self, text='Close', command=self.destroy).pack(fill=tk.BOTH)


class ConfirmPopup(tk.Toplevel):
    """Extends tkinter.Toplevel for explaining something before it is done.

    Args:
        master (tkinter.Widget): The window it belongs to.
        title (str): Of the window.
        text (str): What will happen.
        action (str): Text of the button that does it.
        callback (callable): Called when that is clicked, after this window is closed.
        warning (str, optional): Why it may not work, shown in another colour.
    """
    def __init__(self, master, title, text, action, callback, warning=''):
        super().__init__(master, padx=15, pady=10, bg=ttk.Style().lookup('TFrame', 'background'))
        self.title(title)
        self.resizable(False, False)
        window = master.winfo_toplevel()
        if window.winfo_viewable():  # Else this one would be hidden as well
            self.transient(window)
        self.callback = callback
        width = round(480*get_text_scale())
        ttk.Label(self, text=text, wraplength=width, justify=tk.LEFT).pack(anchor=tk.W)
        self.warning_label = ttk.Label(self, text=warning, wraplength=width, justify=tk.LEFT, foreground='#ffb74d')
        if warning:
            self.warning_label.pack(anchor=tk.W, pady=(10,0))
        frame = ttk.Frame(self)
        frame.pack(fill=tk.X, pady=(15,0))
        frame.columnconfigure((0, 1), weight=1, uniform='button')
        self.action_button = ttk.Button(frame, text=action, command=self._act)
        self.action_button.grid(row=0, column=0, sticky=tk.W+tk.E, padx=(0,2))
        self.cancel_button = ttk.Button(frame, text='Cancel', command=self.destroy)
        self.cancel_button.grid(row=0, column=1, sticky=tk.W+tk.E, padx=(2,0))
        self.bind('<Escape>', lambda event: self.destroy())
        self.cancel_button.focus_set()
        self.grab_set()

    def _act(self):
        self.destroy()
        self.callback()
