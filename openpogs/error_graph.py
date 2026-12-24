"""The GUI's graph of the tracking error over the last minute, to see if it settles, drifts or swings."""

import tkinter as tk
import tkinter.font as tk_font
import tkinter.ttk as ttk
from time import monotonic

from .status import MODE_NAMES

SECONDS = 60
SCALE_SECONDS = 20
"""int: The scale fits the errors of this many last seconds, in the present mode. Moving to the start and changing to a
finer camera have errors that are many times larger, and would flatten the rest for a minute."""
# Told apart also with colour blindness
SERIES = (('Altitude', 2, '#3987e5'), ('Azimuth', 3, '#d95926'))


def get_text_scale():
    """float: How large text is compared to an ordinary screen: about 2 on a high-resolution one. Sizes in pixels have to
    be multiplied by it, as Tkinter only does so for text."""
    return max(1.0, tk_font.nametofont('TkDefaultFont').metrics('linespace') / 19)


def get_scale(history, now):
    """float: The error (arcseconds) at the top of the graph: 1, 2 or 5 times a power of ten."""
    mode = history[-1][1]
    largest = 0
    for t, m, *errors in reversed(history):
        if m != mode or now - t > SCALE_SECONDS:
            break
        largest = max(largest, *(abs(e) for e in errors if e is not None), 0)
    scale = 1
    while True:
        for step in (1, 2, 5):
            if step * scale >= largest:
                return step * scale
        scale *= 10


def get_lines(history, index):
    """list of list: The points (time, error) of one axis, split where there was no error and where the mode changed."""
    lines, last_mode = [[]], None
    for row in history:
        if (row[index] is None or row[1] != last_mode) and lines[-1]:
            lines.append([])
        if row[index] is not None:
            lines[-1].append((row[0], row[index]))
        last_mode = row[1]
    return [line for line in lines if len(line) > 1]


class ErrorGraphFrame(ttk.Frame):
    """Extends tkinter.Frame for showing ControlLoopThread.error_history"""
    LEFT, RIGHT, TOP, BOTTOM = 64, 12, 22, 24  # Room around the plot, for the labels. Times text_scale
    HEIGHT, MIN_HEIGHT = 180, 110

    def __init__(self, master, pypogs_system, logger):
        super().__init__(master)
        self.sys = pypogs_system
        self.logger = logger
        self._update_after = 1000
        self._update_stop = True
        self._mouse_x = None
        self.text_scale = scale = get_text_scale()
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)
        ttk.Label(self, text='Tracking error', style='title.TLabel').grid(row=0, column=0, sticky=tk.W)
        self.value_labels = {}
        for i, (name, _, colour) in enumerate(SERIES):
            tk.Frame(self, width=round(16*scale), height=round(3*scale), bg=colour) \
                .grid(row=0, column=2+2*i, padx=(round(20*scale), round(5*scale)))
            self.value_labels[name] = ttk.Label(self, width=20, anchor=tk.W)
            self.value_labels[name].grid(row=0, column=3+2*i)
        self.canvas = tk.Canvas(self, height=round(self.HEIGHT*scale), width=round(300*scale), bg='#262626', highlightthickness=0)
        self.canvas.grid(row=1, column=0, columnspan=6, sticky=tk.W+tk.E+tk.N+tk.S, pady=(3, 0))
        self.canvas.bind('<Configure>', lambda event: self.draw())
        self.canvas.bind('<Motion>', self._mouse_callback)
        self.canvas.bind('<Leave>', self._mouse_callback)

    @property
    def min_height(self):
        """int: The height (pixels) below which the graph can't be read."""
        return self.winfo_reqheight() - round((self.HEIGHT - self.MIN_HEIGHT) * self.text_scale)

    def _mouse_callback(self, event):
        """PRIVATE: Show the values at the mouse."""
        self._mouse_x = event.x if event.type == tk.EventType.Motion else None
        self.draw()

    def draw(self):
        """Draw the graph and the present values."""
        canvas = self.canvas
        canvas.delete('all')
        width, height = canvas.winfo_width(), canvas.winfo_height()
        px = self.text_scale
        left, right, top, bottom = self.LEFT*px, width - self.RIGHT*px, self.TOP*px, height - self.BOTTOM*px
        loop = self.sys.control_loop_thread
        history = loop.error_history
        # When tracking has ended its last minute stays
        now = monotonic() if loop.is_running or not history else history[-1][0]
        history = [row for row in history if now - row[0] <= SECONDS]
        shown = history[-1] if history else None
        if not history:
            canvas.create_text(width/2, height/2, fill='gray65', text='Shown here while tracking')
        elif right > left and bottom > top:
            scale = get_scale(history, now)
            def get_x(t): return right - (now - t) / SECONDS * (right - left)
            def get_y(error): return (top + bottom)/2 - error / scale * (bottom - top)/2
            for error in (scale, 0, -scale):
                canvas.create_line(left, get_y(error), right, get_y(error), fill='gray45' if error == 0 else 'gray30')
            for _, index, colour in SERIES:
                for line in get_lines(history, index):
                    canvas.create_line([(get_x(t), get_y(error)) for t, error in line], fill=colour, width=2*px,
                                       capstyle=tk.ROUND, joinstyle=tk.ROUND)
            # Errors outside the scale leave the plot. A line along its edge would look like a constant error
            for area in ((0, 0, width, top - px), (0, bottom + 2*px, width, height)):
                canvas.create_rectangle(*area, fill=canvas['bg'], width=0)
            for error in (scale, 0, -scale):
                canvas.create_text(left - 6*px, get_y(error), anchor=tk.E, fill='gray75',
                                   text='{:+g}\u2033'.format(error) if error else '0')
            for seconds in (60, 40, 20, 0):
                anchor = {60: tk.NW, 0: tk.NE}.get(seconds, tk.N)
                canvas.create_text(get_x(now - seconds), bottom + 4*px, anchor=anchor, fill='gray75',
                                   text='{} s ago'.format(seconds) if seconds else 'now' if loop.is_running else 'end')
            self._draw_modes(history, get_x, top, bottom)
            if self._mouse_x is not None and left <= self._mouse_x <= right:
                shown = min(history, key=lambda row: abs(get_x(row[0]) - self._mouse_x))
                canvas.create_line(get_x(shown[0]), top, get_x(shown[0]), bottom, fill='gray65')
        for name, index, _ in SERIES:
            error = None if shown is None else shown[index]
            self.value_labels[name]['text'] = name + ('' if error is None else ' {:+.1f}\u2033'.format(error))

    def _draw_modes(self, history, get_x, top, bottom):
        """PRIVATE: Name each mode, with a line where it starts."""
        starts = [row for i, row in enumerate(history) if i == 0 or row[1] != history[i-1][1]]
        ends = [get_x(row[0]) for row in starts[1:]] + [get_x(history[-1][0])]
        for i, (row, end) in enumerate(zip(starts, ends)):
            x, gap = get_x(row[0]), 3*self.text_scale
            if i > 0:
                self.canvas.create_line(x, top, x, bottom, fill='gray45')
            text = self.canvas.create_text(x + gap, 2, anchor=tk.NW, fill='gray75',
                                           text=MODE_NAMES.get(row[1], row[1]).split(' (')[0])
            if self.canvas.bbox(text)[2] > end and i < len(starts) - 1:  # No room before the next one
                self.canvas.delete(text)
            elif self.canvas.bbox(text)[2] > self.canvas.winfo_width():
                self.canvas.itemconfig(text, anchor=tk.NE)
                self.canvas.coords(text, x - gap if i > 0 else self.canvas.winfo_width() - gap, 2)

    def update(self):
        """Update the graph once. Auto update with start() and stop() instead."""
        try:
            self.draw()
        except Exception:
            self.logger.debug('Could not draw the error graph', exc_info=True)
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
