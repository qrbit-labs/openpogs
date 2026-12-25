"""The GUI's window that checks where the telescope points with stars and planets, and corrects it if the operator agrees."""

import tkinter as tk
import tkinter.ttk as ttk

from .error_graph import get_text_scale
from .pointing import get_error, get_separation, get_view_radius, get_visible_objects, observe
from .status import format_angle

_HELP = ('Compares the angles that the mount reports with a star or planet.\n\n'
         '1. Point the telescope at one of these, and centre it in the fine camera (or the coarse camera, if you have no '
         'fine camera).\n'
         '2. Choose it here and click Check while it is in the centre. The telescope is not moved.\n'
         '3. If it is too far off, check a second one far from the first, then click Correct.')
_MIN_SEPARATION = 30  # Degrees between two objects, to find the tilt
_MAX_LEFT = 10 / 60  # Degrees that may be left after the correction. On the sky it was less than 2 arcminutes

ORANGE, RED, GREEN = '#ffb74d', '#ff9a8f', '#6fcf73'


class PointingWindow(tk.Toplevel):
    """Extends tk.Toplevel for checking and correcting the alignment. Hidden until open() is called.

    Args:
        master (tkinter.Widget): The window it belongs to.
        pypogs_system (openpogs.System): The System.
        logger (logging.Logger): For debug messages.
        on_change (callable, optional): Called after the alignment was checked or corrected.
    """
    def __init__(self, master, pypogs_system, logger, on_change=None):
        super().__init__(master, padx=15, pady=10, bg=ttk.Style().lookup('TFrame', 'background'))
        self.withdraw()
        self.title('Check alignment')
        self.transient(master)
        self.resizable(False, False)
        self.protocol('WM_DELETE_WINDOW', self.withdraw)
        self.sys = pypogs_system
        self.logger = logger
        self.on_change = on_change
        self.observations = []
        self._setup = None  # The mount and location of the observations
        self._names = {}  # What the list shows: name of the object
        width = round(480*get_text_scale())
        ttk.Label(self, text=_HELP, justify=tk.LEFT, anchor=tk.W, wraplength=width).pack(fill=tk.X)
        frame = ttk.Frame(self)
        frame.pack(fill=tk.X, pady=(10, 0))
        frame.columnconfigure(0, weight=1)
        self.object_box = ttk.Combobox(frame, state='readonly', postcommand=self._list_objects)
        self.object_box.grid(row=0, column=0, sticky=tk.W+tk.E, padx=(0, 5))
        self.check_button = ttk.Button(frame, text='Check', command=self.check_callback)
        self.check_button.grid(row=0, column=1)
        self.table = ttk.Frame(self)
        self.message_label = ttk.Label(self, justify=tk.LEFT, anchor=tk.W, wraplength=width)
        frame = ttk.Frame(self)
        frame.pack(side=tk.BOTTOM, fill=tk.X, pady=(15, 0))
        frame.columnconfigure((0, 1), weight=1, uniform='button')
        self.correct_button = ttk.Button(frame, text='Correct', command=self.correct_callback)
        self.correct_button.grid(row=0, column=0, sticky=tk.W+tk.E, padx=(0, 2))
        self.clear_button = ttk.Button(frame, text='Start again', command=self.clear_callback)
        self.clear_button.grid(row=0, column=1, sticky=tk.W+tk.E, padx=(2, 0))
        self.message_label.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))
        self._show()

    def open(self):
        """Show the window."""
        self._forget_old()
        self._list_objects()
        self._show()
        self.deiconify()
        self.lift()

    def _get_setup(self):
        alignment = self.sys.alignment
        return self.sys.mount, self.sys.is_mount_equatorial, \
            alignment.get_location_lat_lon_height() if alignment.is_located else None

    def _forget_old(self):
        """PRIVATE: Observations with another mount or at another place say nothing about this one."""
        if self._setup != self._get_setup():
            self.observations = []
            self._setup = self._get_setup()

    def _list_objects(self):
        """PRIVATE: List what is up now."""
        chosen = self._names.get(self.object_box.get())
        self._names = {}
        if self.sys.alignment.is_located:
            for name, alt, az in get_visible_objects(self.sys.alignment):
                direction = ('north', 'northeast', 'east', 'southeast', 'south', 'southwest', 'west',
                             'northwest')[round(az / 45) % 8]
                self._names['{}: {:.0f}\N{DEGREE SIGN} up, {}'.format(name, alt, direction)] = name
        self.object_box['values'] = list(self._names)
        self.object_box.set(next((text for text, name in self._names.items() if name == chosen), ''))

    def _show_message(self, text, colour='gray75'):
        self.message_label.configure(text=text, foreground=colour)

    def _show(self):
        """PRIVATE: Show the objects that were checked, and what a correction would leave."""
        self.table.destroy()  # An empty frame would keep its size
        self.table = ttk.Frame(self)
        self.correct_button.state(['!disabled' if self.observations else 'disabled'])
        is_corrected = self.sys.alignment.method in ('observations', 'objects')
        self.clear_button.state(['!disabled' if self.observations or is_corrected else 'disabled'])
        if not self.observations:
            self._show_message('Nothing checked yet.')
            return []
        self.table.columnconfigure((1, 2), weight=1, uniform='value')
        self.table.pack(fill=tk.X, pady=(10, 0))
        for column, text in ((1, 'Off now'), (2, 'After correcting')):
            ttk.Label(self.table, text=text, style='small.TLabel').grid(row=0, column=column)
        left = self.sys.alignment.fit_objects(self.observations, self.sys.is_mount_equatorial)[1]
        for row, (item, after) in enumerate(zip(self.observations, left), 1):
            now = get_error(self.sys.alignment, item)
            ttk.Label(self.table, text=item.name).grid(row=row, column=0, sticky=tk.W, padx=(0, 15))
            ttk.Label(self.table, text=format_angle(now.total)).grid(row=row, column=1)
            ttk.Label(self.table, text=format_angle(after.total)).grid(row=row, column=2)
        return left

    def check_callback(self):
        try:
            name = self._names.get(self.object_box.get())
            assert name is not None, 'Choose the star or planet that is in the centre of the camera'
            if not self.sys.alignment.is_aligned:
                self.sys.use_mount_angles()
            self._forget_old()
            observation = observe(self.sys, name)
            error = self.sys.alignment.check_object(observation)
        except Exception as err:
            self.logger.debug('Did not check the alignment', exc_info=True)
            self._show_message(str(err) or type(err).__name__, RED)
            return
        self.observations = [item for item in self.observations if item.name != name] + [observation]
        self._show_advice(name, error, self._show())
        if self.on_change is not None:
            self.on_change()

    def _show_advice(self, name, error, left):
        """PRIVATE: Say if it is good enough, and what to do next."""
        text, colour = '{} is {} off'.format(name, format_angle(error.total)), 'white'
        radius = get_view_radius(self.sys)
        if radius is not None:
            is_inside = error.total < radius
            text += ', {} the view of the coarse camera ({} from its centre to the edge).'.format(
                'inside' if is_inside else 'outside', format_angle(radius))
            colour = GREEN if error.total < radius / 2 else ORANGE if is_inside else RED
        else:
            text += '.'
        if max(item.total for item in left) > _MAX_LEFT and len(left) > 1:
            text += ' These objects don\'t fit together. Was each the right one, and in the centre? Click Start again.'
            colour = ORANGE
        elif len(left) == 1:
            text += ' One object corrects mostly the azimuth. Check a second one, far from the first, to correct the tilt too.'
        elif get_separation(self.observations) < _MIN_SEPARATION:
            text += ' These are close together. Check one in another part of the sky to correct the tilt.'
        elif colour != GREEN:
            text += ' Click Correct.'
        self._show_message(text, colour)

    def correct_callback(self):
        try:
            assert not self.sys.control_loop_thread.is_running and not self.sys.is_aligning, 'Stop tracking first'
            assert self._setup == self._get_setup(), 'The mount or the location was changed. Check the stars again'
            self.sys.alignment.set_alignment_from_objects(self.observations, self.sys.is_mount_equatorial)
        except Exception as err:
            self.logger.debug('Did not correct the alignment', exc_info=True)
            self._show_message(str(err) or type(err).__name__, RED)
            return
        self._show()
        self._show_message('Corrected. Now check another star: if it is close too, the correction works. It is not saved in '
                           'the profile: do this again after restarting OpenPOGS or moving the mount.', ORANGE)
        if self.on_change is not None:
            self.on_change()

    def clear_callback(self):
        """Forget the objects and any correction: use the mount's angles as they are."""
        try:
            assert not self.sys.control_loop_thread.is_running and not self.sys.is_aligning, 'Stop tracking first'
            if self.sys.mount is not None and self.sys.alignment.is_located:
                self.sys.use_mount_angles()
        except Exception as err:
            self.logger.debug('Did not start again', exc_info=True)
            self._show_message(str(err) or type(err).__name__, RED)
            return
        self.observations = []
        self._show()
        self._show_message('Nothing checked yet. The mount\'s angles are used without a correction.')
        if self.on_change is not None:
            self.on_change()
