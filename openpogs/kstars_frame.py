"""The GUI's bar for KStars: a button that opens and connects it, and what to check about its location and clock."""

import tkinter as tk
import tkinter.ttk as ttk
from threading import Thread

from .kstars import KStarsServer


def format_seconds(seconds):
    """str: A length of time, roughly."""
    for size, unit in ((86400, 'days'), (3600, 'hours'), (60, 'minutes')):
        if seconds >= 2 * size:
            return '{:.0f} {}'.format(seconds / size, unit)
    return '{:.0f} seconds'.format(seconds)


def format_location(location):
    """str: Latitude and longitude."""
    lat, lon = location[:2]
    return '{:.2f}\N{DEGREE SIGN} {}, {:.2f}\N{DEGREE SIGN} {}'.format(abs(lat), 'N' if lat >= 0 else 'S',
                                                                      abs(lon), 'E' if lon >= 0 else 'W')


class KStarsFrame(ttk.Frame):
    """Extends tkinter.Frame for connecting KStars.

    Args:
        master (tkinter.Widget): Where to put it.
        pypogs_system (openpogs.System): The System.
        logger (logging.Logger): For debug messages.
        server (openpogs.kstars.KStarsServer, optional): The server for KStars. If None, a click on the button creates
            and starts one, which stop() stops.
        watcher (openpogs.status.StatusWatcher, optional): Is told of a server that is created here.
        button_master (tkinter.Widget, optional): Where to put the button, if not in this frame. This frame is then only
            shown when there is something to tell.
    """
    def __init__(self, master, pypogs_system, logger, server=None, watcher=None, button_master=None):
        super().__init__(master)
        self.sys = pypogs_system
        self.logger = logger
        self.server = server
        self.watcher = watcher
        self._own_server = None
        self._work = None  # Thread: KStars can take a while to answer
        self._error = None
        self._had_location = pypogs_system.alignment.is_located
        self._kept = None  # The location in KStars that the operator chose not to use
        self._info = None  # Location that was taken from KStars, until it is confirmed
        self._update_after = 1000
        self._update_stop = True
        self.columnconfigure(1, weight=1)
        self._has_button = button_master is None
        self.button = ttk.Button(self if self._has_button else button_master, text='Open KStars', width=16,
                                 command=self.open_callback)
        self.button.grid(row=0, column=0)
        self.notice_label = ttk.Label(self, anchor=tk.W, justify=tk.LEFT)
        self.notice_label.grid(row=0, column=1, padx=10 if self._has_button else (0,10), sticky=tk.W+tk.E)
        self.action_buttons = [ttk.Button(self) for _ in range(2)]
        self.update()

    def _in_background(self, func, text):
        """PRIVATE: Do something that takes a while, without stopping the window."""
        if self._work is not None:
            return
        def run():
            try:
                func()
            except Exception as err:
                self.logger.debug('KStars: failed', exc_info=True)
                self._error = str(err) or type(err).__name__
        self._error = None
        self._busy_text = text
        self._work = Thread(target=run, name='KStarsFrame', daemon=True)
        self._work.start()
        self._show()

    def open_callback(self):
        """Open KStars and connect it."""
        try:
            if self.server is None:
                server = KStarsServer(self.sys)
                server.start()
                self.server = self._own_server = server
                if self.watcher is not None:
                    self.watcher.kstars = server
        except OSError as err:
            self._error = 'Another program uses the port for KStars. Is OpenPOGS open twice? ({})'.format(err)
            self._show()
            return
        self._in_background(self.server.open_kstars, 'Opening KStars...')

    def use_location_callback(self):
        """Take the location from KStars."""
        try:
            self.server.use_kstars_location()
        except Exception as err:
            self._error = str(err)
        self._show()

    def _keep_location(self):
        self._kept = self.server.kstars_location
        self._show()

    def _confirm(self):
        self._error = self._info = None
        self._show()

    def get_notice(self):
        """tuple: What to tell (str), and the buttons for it: a list of (str, function)."""
        server = self.server
        if self._work is not None:
            return self._busy_text, []
        if self._error is not None:
            return self._error, [('OK', self._confirm)]
        if server is None or not server.is_connected:
            return '', []
        location, distance, clock_error = server.kstars_location, server.location_distance, server.clock_error
        if distance is not None and location != self._kept:
            return 'KStars is set to {}, {:,.0f} km from the location here'.format(
                format_location(location), max(1, distance)), \
                [('Use that of KStars', self.use_location_callback), ('Keep this one', self._keep_location)]
        if self._info is not None:
            return 'The location was taken from KStars: {}. Is it right?'.format(format_location(self._info)), \
                [('Yes', self._confirm)]
        if clock_error is not None:
            return "KStars' clock is {} {}, so it shows satellites in the wrong place. Tracking doesn't use it".format(
                format_seconds(abs(clock_error)), 'ahead' if clock_error > 0 else 'behind'), \
                [("Correct KStars' clock", lambda: self._in_background(server.correct_kstars_clock,
                                                                       "Setting KStars' clock..."))]
        return '', []

    def _show(self):
        """PRIVATE: Show the present state."""
        if self._work is not None and not self._work.is_alive():
            self._work = None
        is_located = self.sys.alignment.is_located
        if is_located and not self._had_location and self.server is not None and self.server.is_connected \
                and self.server.location_distance is None:
            self._info = self.server.kstars_location
        self._had_location = is_located
        is_connected = self.server is not None and self.server.is_connected
        self.button['text'] = 'KStars connected' if is_connected else 'Open KStars'
        self.button.state(['disabled' if is_connected or self._work is not None else '!disabled'])
        text, actions = self.get_notice()
        self.notice_label['text'] = text
        for i, button in enumerate(self.action_buttons):
            if i < len(actions):
                button.configure(text=actions[i][0], command=actions[i][1])
                button.grid(row=0, column=2+i, padx=(5, 0))
            else:
                button.grid_forget()
        if not self._has_button and self.winfo_manager() != ('grid' if text else ''):
            if text: self.grid()
            else: self.grid_remove()
        if self.winfo_width() > 1:  # Long texts get more lines, not a wider window
            others = [self.button] * self._has_button + self.action_buttons[:len(actions)]
            self.notice_label['wraplength'] = max(200, self.winfo_width() - 40
                                                  - sum(button.winfo_reqwidth() for button in others))

    def update(self):
        """Update once. Auto update with start() and stop() instead."""
        try:
            self._show()
        except Exception:  # E.g. KStars disconnected at the same moment. Try again next time
            self.logger.debug('Could not update the KStars bar', exc_info=True)
        if not self._update_stop:
            self.after(self._update_after, self.update)

    def start(self, after=None):
        """Give number of milliseconds to wait between updates."""
        if after is not None: self._update_after = after
        self._update_stop = False
        self.update()

    def stop(self):
        """Stop updating, and stop the server if it was created here."""
        self._update_stop = True
        if self._own_server is not None:
            self._own_server.stop()
            self._own_server = None
