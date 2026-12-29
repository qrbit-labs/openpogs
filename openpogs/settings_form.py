"""The settings of a device, tracker or control loop as fields to fill in, for the GUI.

SettingsForm shows the settings in available_properties of an item. Each has a name with its unit, and a field for each
number, a checkbox for on/off or a list for a fixed choice. An empty field is None.
"""

# Standard imports:
import logging
import tkinter as tk
from ast import literal_eval
from tkinter import ttk

_ALT_AZ = ('altitude', 'azimuth')
_LOW_HIGH = ('low', 'high')
_WIDTH_HEIGHT = ('width', 'height')

# What the settings are called in the window
SETTING_NAMES = {
    # Mounts
    'home_alt_az': 'Home position (\u00b0)',
    'max_rate': 'Highest speed (\u00b0/s)',
    'alt_limit': 'Altitude limits (\u00b0)',
    'azi_limit': 'Azimuth limits (\u00b0)',
    'zero_altitude': 'Altitude when switched on (\u00b0)',
    'equatorial': 'Equatorial mount',
    'rate_signs': 'Axis directions (1 or -1)',
    # Cameras
    'flip_x': 'Flip left-right',
    'flip_y': 'Flip up-down',
    'rotate_90': 'Turn the image',
    'plate_scale': 'Plate scale (\u2033/pixel)',
    'rotation': 'Rotation to the mount\'s axes (\u00b0)',
    'exposure_time': 'Exposure time (ms)',
    'exposure_time_auto': 'Automatic exposure time',
    'frame_rate': 'Images per second',
    'frame_rate_auto': 'As many images as possible',
    'gain': 'Gain',
    'gain_auto': 'Automatic gain',
    'binning': 'Binning (pixels)',
    'size_readout': 'Image size (pixels)',
    'bayer_bin': 'Combine the pixels of a colour camera',
    # Receiver
    'sample_rate': 'Samples per second',
    'measurement_range': 'Measurement range',
    'smoothing_parameter': 'Smoothing (samples)',
    # Simulated mount and cameras, in a section of their own
    'start_alt_az': 'Start position (\u00b0)',
    'sky_offset': 'Pointing error (\u00b0)',
    'command_delay': 'Delay of commands (s)',
    'satellite_magnitude': 'Satellite brightness (magnitude)',
    'sky_brightness': 'Sky brightness (mag/arcsec\u00b2)',
    'seeing': 'Seeing (\u2033)',
    'true_pixel_scale': 'True plate scale (\u2033/pixel)',
    'true_rotation': 'True rotation (\u00b0)',
    'boresight_offset': 'Offset of the camera (\u2033)',
    'tle_time_offset': 'TLE time error (s)',
    'timestamp_error': 'Clock error (s)',
    # Control loop
    'max_frequency': 'Most updates per second',
    'reset_integral_if_saturated': 'Reset accumulated error at the speed limit',
    'integral_max_add': 'Most error to add at once (\u2033)',
    'integral_max_subtract': 'Most error to subtract at once (\u2033)',
    'integral_min_rate': 'Accumulate only above target speed (\u2033/s)',
    'OL_P': 'Proportional gain',
    'OL_I': 'Integral time (s)',
    'OL_speed_limit': 'Fastest correction (\u2033/s)',
    'CCL_enable': 'Allowed',
    'CCL_P': 'Proportional gain',
    'CCL_I': 'Integral time (s)',
    'CCL_speed_limit': 'Fastest correction (\u2033/s)',
    'CCL_transition_th': 'Start when scatter is below (\u2033)',
    'FCL_enable': 'Allowed',
    'FCL_P': 'Proportional gain',
    'FCL_I': 'Integral time (s)',
    'FCL_speed_limit': 'Fastest correction (\u2033/s)',
    'FCL_transition_th': 'Start when scatter is below (\u2033)',
    'CTFSP_enable': 'Allowed',
    'CTFSP_spacing': 'Distance between turns (\u2033)',
    'CTFSP_speed': 'Speed (\u2033/s)',
    'CTFSP_max_radius': 'Largest radius (\u2033)',
    'CTFSP_transition_th': 'Start when RMS error is below (\u2033)',
    'CTFSP_auto_update_CCL_goal': 'Save the alignment when found',
    'CTFSP_auto_update_CCL_goal_th': 'Save when RMS error is below (\u2033)',
    'CTFSP_disable_integral': 'Ignore accumulated error',
    'CTFSP_disable_after_goal_update': 'Turn off when aligned',
    'CTFSP_delay': 'Wait before the spiral (s)',
    'CTFSP_ramp': 'Time to reach full speed (s)',
    # Trackers
    'successes_to_track': 'Images with the target to start',
    'fails_to_drop': 'Images without it to give up',
    'failure_sd_penalty': 'Widen search after a miss (%)',
    'max_search_radius': 'Largest search radius (\u2033)',
    'min_search_radius': 'Smallest search radius (\u2033)',
    'position_sigma': 'Position: allowed change (\u03c3)',
    'sum_sigma': 'Brightness: allowed change (\u03c3)',
    'sum_max_sd': 'Brightness: largest \u03c3',
    'sum_min_sd': 'Brightness: smallest \u03c3',
    'area_sigma': 'Area: allowed change (\u03c3)',
    'area_max_sd': 'Area: largest \u03c3 (pixels)',
    'area_min_sd': 'Area: smallest \u03c3 (pixels)',
    'crop': 'Use only this part (pixels)',
    'downsample': 'Binning in software (pixels)',
    'filtsize': 'Filter size, odd (pixels)',
    'sigma_mode': 'Noise estimate',
    'bg_subtract_mode': 'Subtract background',
    'image_sigma_th': 'Threshold above noise (\u03c3)',
    'image_th': 'Fixed threshold instead',
    'binary_open': 'Remove single bright pixels',
    'centroid_window': 'Window to refine position (pixels)',
    'active_crop_enable': 'Process only the search area',
    'active_crop_padding': 'Margin around search area (pixels)',
    'spot_min_sum': 'Lowest brightness',
    'spot_max_sum': 'Highest brightness',
    'spot_min_area': 'Smallest area (pixels)',
    'spot_max_area': 'Largest area (pixels)',
    'spot_max_axis_ratio': 'Most elongated (length/width)'}

# What each number is, for settings with more than one
SETTING_PARTS = {
    'home_alt_az': _ALT_AZ, 'max_rate': _ALT_AZ, 'rate_signs': _ALT_AZ, 'start_alt_az': _ALT_AZ, 'sky_offset': _ALT_AZ,
    'boresight_offset': _ALT_AZ, 'alt_limit': _LOW_HIGH, 'azi_limit': _LOW_HIGH, 'measurement_range': _LOW_HIGH,
    'size_readout': _WIDTH_HEIGHT, 'crop': _WIDTH_HEIGHT + ('right', 'down')}

# The same for an equatorial mount, where the axes are others
EQUATORIAL_NAMES = {'alt_limit': 'Declination limits (\u00b0 north)', 'azi_limit': 'Hour angle limits (\u00b0 west)'}
EQUATORIAL_PARTS = {'altitude': 'declination', 'azimuth': 'hour angle'}

# The values a setting can have, and what they are called
SETTING_CHOICES = {
    'rotate_90': {0: 'No', 1: '90\u00b0 left', 2: '180\u00b0', 3: '90\u00b0 right'},
    'sigma_mode': {'global_median_abs': 'Median, whole image', 'local_median_abs': 'Median, around each pixel',
                   'global_root_square': 'RMS, whole image', 'local_root_square': 'RMS, around each pixel'},
    'bg_subtract_mode': {'global_median': 'Median, whole image', 'local_median': 'Median, around each pixel',
                         'global_mean': 'Mean, whole image', 'local_mean': 'Mean, around each pixel'}}

# How the settings are grouped: title, and how the names begin. The longest beginning counts
DEVICE_GROUPS = (('', ('',)),
                 ('Simulation', ('start_alt_az', 'sky_offset', 'command_delay', 'satellite_magnitude', 'sky_brightness',
                                 'seeing', 'true_', 'boresight_offset', 'tle_time_offset', 'timestamp_error')))
CONTROL_GROUPS = (('Open loop', ('OL_',)), ('Coarse camera', ('CCL_',)), ('Fine camera', ('FCL_',)),
                  ('Spiral search', ('CTFSP_',)), ('All modes', ('',)))
TRACKER_GROUPS = (('Which spots count', ('spot_',)),
                  ('Following the target', ('successes_', 'fails_', 'failure_', 'max_search_', 'min_search_',
                                            'position_', 'sum_', 'area_')),
                  ('Image', ('',)))


def setting_name(name):
    """str: What a setting is called in the window. A driver's setting that isn't in SETTING_NAMES shows its own name."""
    return SETTING_NAMES.get(name, name.replace('_', ' ').capitalize())


def _to_text(value):
    """PRIVATE: str: A number, or empty for None."""
    if value is None:
        return ''
    return '{:.10g}'.format(value) if isinstance(value, float) else str(value)


def _to_number(text, title):
    """PRIVATE: int, float or None: The number that was typed, or None if empty."""
    text = text.strip()
    if not text:
        return None
    try:
        value = literal_eval(text)
    except (ValueError, SyntaxError):
        value = None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError('{}: {!r} is not a number'.format(title, text))
    return value


class SettingField(ttk.Frame):
    """One setting: a checkbox, a list, or a field for each number.

    Args:
        master (tkinter widget): Where to put it.
        name (str): Name of the setting in the code.
        value: Its value now.
    """
    def __init__(self, master, name, value):
        super().__init__(master)
        self.name = name
        self.title = setting_name(name)
        self.part_labels = []
        self.choices = SETTING_CHOICES.get(name)
        self.parts = SETTING_PARTS.get(name)
        if self.parts is None and isinstance(value, (tuple, list)):
            self.parts = ('',) * len(value)
        self.variables = []
        if isinstance(value, bool):
            self._add(tk.BooleanVar(self, value))
            ttk.Checkbutton(self, variable=self.variables[0]).grid(sticky=tk.W)
        elif self.choices is not None:
            self._add(tk.StringVar(self, self.choices.get(value, value)))
            ttk.Combobox(self, textvariable=self.variables[0], values=list(self.choices.values()), state='readonly',
                         justify=tk.CENTER, width=max(map(len, self.choices.values()))).grid(sticky=tk.W)
        elif self.parts is not None:
            values = tuple(value or ())
            for i, part in enumerate(self.parts):
                self._add(tk.StringVar(self, _to_text(values[i] if i < len(values) else None)))
                row, column = i // 2, 2 * (i % 2)
                label = ttk.Label(self, text=part, style='small.TLabel', width=8 if part else 0, anchor=tk.E)
                label.grid(row=row, column=column, sticky=tk.E, padx=(10 if column else 0, 4))
                self.part_labels.append(label)
                ttk.Entry(self, textvariable=self.variables[-1], width=7, justify=tk.CENTER) \
                    .grid(row=row, column=column+1, pady=1)
        elif isinstance(value, str):
            self._add(tk.StringVar(self, value))
            ttk.Entry(self, textvariable=self.variables[0], width=15, justify=tk.CENTER).grid(sticky=tk.W)
        else:
            self._add(tk.StringVar(self, _to_text(value)))
            ttk.Entry(self, textvariable=self.variables[0], width=10, justify=tk.CENTER).grid(sticky=tk.W)
        self.is_text = isinstance(value, str)
        self._shown = self._get_shown()
        for variable in self.variables:
            variable.trace_add('write', lambda *_: self.event_generate('<<Edited>>'))

    def _add(self, variable):
        self.variables.append(variable)

    def _get_shown(self):
        return [variable.get() for variable in self.variables]

    def set_equatorial(self, is_equatorial):
        """Name the axes as those of an equatorial mount, or as altitude and azimuth."""
        self.title = EQUATORIAL_NAMES.get(self.name, self.title) if is_equatorial else setting_name(self.name)
        for label, part in zip(self.part_labels, self.parts or ()):
            text = EQUATORIAL_PARTS.get(part, part) if is_equatorial else part
            label.configure(text=text, width=max(8, len(text)) if text else 0)

    def set(self, *values):
        """Fill in, as if typed."""
        for variable, value in zip(self.variables, values, strict=True):
            variable.set(value)

    def set_done(self):
        """What is filled in is the value now."""
        self._shown = self._get_shown()

    def is_changed(self):
        """bool: If something else is filled in than at the start."""
        return self._get_shown() != self._shown

    def get(self):
        """The value that is filled in. Raises ValueError if it can't be one."""
        shown = self._get_shown()
        if isinstance(shown[0], bool):
            return shown[0]
        if self.choices is not None:
            return {text: value for value, text in self.choices.items()}.get(shown[0], shown[0])
        if self.is_text:
            return shown[0]
        numbers = tuple(_to_number(text, self.title) for text in shown)
        if self.parts is None:
            return numbers[0]
        if self.name == 'crop':  # None, (width, height) or with (right, down) as well
            if numbers == (None,) * 4:
                return None
            numbers = numbers[:2] if numbers[2:] == (None, None) else numbers[:2] + tuple(x or 0 for x in numbers[2:])
            if None in numbers:
                raise ValueError(self.title + ': needs both width and height')
        return numbers


class SettingsForm(ttk.Frame):
    """The settings of an item, to change.

    Args:
        master (tkinter widget): Where to put it.
        item: Has available_properties: a device, SpotTracker or ControlLoopThread.
        on_error (function): Is called with each exception when a setting can't be set.
        groups (tuple, optional): Title and beginnings of the names for each group of settings.
        skip (tuple of str, optional): Settings to leave out.
    """
    def __init__(self, master, item, on_error, groups=DEVICE_GROUPS, skip=()):
        super().__init__(master)
        self.logger = logging.getLogger('openpogs.gui.settings')
        self.item, self.on_error = item, on_error
        self.fields = {}
        self.labels = {}
        self.columnconfigure((1, 3), weight=1)
        names = [name for name in item.available_properties if name not in skip]
        def match(name, group):  # Length of the beginning
            return max((len(beginning) for beginning in group[1] if name.startswith(beginning)), default=-1)
        row = 0
        for group in groups:
            title = group[0]
            members = [name for name in names if group is max(groups, key=lambda other: match(name, other))]
            if title and members:
                ttk.Label(self, text=title, style='title.TLabel').grid(row=row, column=0, columnspan=4, sticky=tk.W,
                                                                       pady=(10 if row else 0, 3))
                row += 1
            i = 0
            for name in members:
                try:
                    value = self._read(name)
                except Exception:
                    self.logger.debug('Could not read ' + name, exc_info=True)
                    continue
                column = 2 * (i % 2)
                self.labels[name] = ttk.Label(self, text=setting_name(name))
                self.labels[name].grid(row=row + i//2, column=column, sticky=tk.W, padx=(20 if column else 0, 8))
                self.fields[name] = SettingField(self, name, value)
                self.fields[name].grid(row=row + i//2, column=column+1, sticky=tk.W, pady=1)
                i += 1
            row += (i + 1) // 2
        for field in self.fields.values():
            field.bind('<<Edited>>', lambda event: self.event_generate('<<Edited>>'))
        for name, func in (('equatorial', self._name_axes), ('bayer_bin', self._name_plate_scale)):
            if name in self.fields:
                self.fields[name].variables[0].trace_add('write', func)
        self._name_axes()
        self._name_plate_scale()

    def _name_axes(self, *_):
        """PRIVATE: Call the axes what they are with what is filled in. Makes the event <<Renamed>>, as the form can get
        wider."""
        if 'equatorial' in self.fields:
            for name, field in self.fields.items():
                field.set_equatorial(self.fields['equatorial'].get())
                self.labels[name]['text'] = field.title
            self.event_generate('<<Renamed>>')

    def _name_plate_scale(self, *_):
        """PRIVATE: Say of which pixels the plate scale is: binning is taken into account later, but combining the pixels of
        a colour camera is not. Makes the event <<Renamed>>."""
        if 'plate_scale' in self.fields:
            title = 'Plate scale'
            if 'binning' in self.fields:
                title += ' at binning 1'
            if 'bayer_bin' in self.fields and self.fields['bayer_bin'].get():
                title += ', combined'
            title += ' (\u2033/pixel)'
            self.fields['plate_scale'].title = self.labels['plate_scale']['text'] = title
            self.event_generate('<<Renamed>>')

    def _read(self, name):
        """PRIVATE: The value as it has to be set."""
        value = getattr(self.item, name)
        if name == 'plate_scale':  # Is set without binning but read with it
            value /= self.item.binning
        elif name == 'rotate_90' and value is not None:
            value %= 4  # Can be any number of turns
        return value

    def is_changed(self):
        """bool: If something was filled in that is not set yet. The event <<Edited>> is made when this can change."""
        return any(field.is_changed() for field in self.fields.values())

    def apply(self):
        """bool: Set the settings that were changed. False if one can't be: what was typed is kept, to correct it."""
        is_ok = True
        for name, field in sorted(self.fields.items(), key=lambda item: item[0] != 'equatorial'):  # Changes alt_limit
            if not field.is_changed():
                continue
            try:
                value = field.get()
                try:
                    setattr(self.item, name, value)
                except (TypeError, AssertionError) as err:
                    if value is None or isinstance(value, tuple) and None in value:
                        raise ValueError(field.title + ': can\'t be empty') from err
                    raise
                self.logger.debug('Set {} to {}'.format(name, value))
                field.set_done()
            except Exception as err:
                is_ok = False
                self.on_error(err)
        return is_ok
