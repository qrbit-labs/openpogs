# Changelog

OpenPOGS is a fork of ESA's [pypogs](https://github.com/esa/pypogs), taken from its `master` branch at commit
`a0340bf` (11 March 2022). This file lists what has changed since then. [ARCHITECTURE.md](ARCHITECTURE.md) explains
the design and the reasons in more detail.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/). Each pull request adds its changes under the next version, with a
link to the pull request.

## [Unreleased]

### Added

- ASCOM Alpaca cameras and mounts, model `alpaca` (`AlpacaCamera`, `AlpacaMount`), with identity
  `'[device@]host[:port]'`, through a small Alpaca client that uses only the standard library and numpy
  (`openpogs.hardware.alpaca_client`, with ImageBytes, the management API and discovery). Mounts move with
  `MoveAxis`, within the rates from `AxisRates`, and must be in alt-az mode. Cameras take exposures one after
  another, download them as ImageBytes, and timestamp them mid-exposure. Rate-controlled slews send a new rate every
  0.2 s, as for INDI mounts. Tested against ASCOM's Alpaca simulators and, on two real satellites, with a Celestron
  CPC behind INDI's Alpaca server and the cameras over INDI; real cameras over Alpaca are not proven in closed loop
  yet. `examples/alpaca_GUI.py` starts the GUI with Alpaca devices. ([#13])
- `tests/alpaca_sim_server.py`, a test tool: an Alpaca server that serves the simulated mount and cameras as Alpaca
  devices, so the Alpaca path can be tried and tested without hardware. It passes ASCOM's ConformU conformance
  checks. Alpaca tests (`tests/test_alpaca.py`; against ASCOM's simulators when `ASCOM_ALPACA_SIMULATORS` is set),
  `closed_loop_sim.py --mount alpaca --cameras alpaca`, and `tests/regression/alpaca_check.py` to check a real Alpaca
  mount or camera. ([#13])
- **Equatorial mounts over INDI (experimental)**: `IndiMount.equatorial` for drivers whose `TELESCOPE_TRACK_RATE` is a
  rate in hour angle and declination, and `Alignment.set_alignment_equatorial()` for a polar aligned mount. Rate
  reversals go through zero, so tracking isn't switched off. While INDI sends no new RA/Dec (following a star), the
  hour angle follows from the last RA and the time. Tested on the sky with an EQ-3 on OnStepX 10.29a: a star was held
  in coarse closed loop for 5 minutes, with a median error of 4″ in right ascension and 86″ in declination, where the
  mount has about 0.45° of backlash. Not yet tested on a satellite or with other equatorial mounts; `docs/hardware.rst`
  lists what is known about each driver. ([#29])

- **Satellites from KStars**: right-click a satellite in KStars and pick *Track satellite* to make it OpenPOGS'
  target. `openpogs.kstars.KStarsServer` shows OpenPOGS to KStars as an INDI mount, finds the pass, and sends the
  mount's position back; KStars' *Abort* stops OpenPOGS. Tracking is started in OpenPOGS, or by KStars with
  `auto_start`. Off until *Open KStars* is clicked or a script is run with `--kstars`. Tested with KStars 3.8.6 and
  simulated mounts. ([#30])
- **Stars from KStars**: right-click a star and pick *Goto* to make it OpenPOGS' target. KStars only sends the position, so
  OpenPOGS follows a fixed position in the sky; use *Track satellite* for satellites. Positions near the Sun or below the
  horizon are refused. Tested with KStars 3.8.6 and a simulated mount. ([#30])
- **Open KStars**: one click in the GUI opens KStars and connects it (on Linux). OpenPOGS takes the location from KStars
  if it has none, asks which one to use if they differ, and warns if KStars' clock is wrong. ([#30])

- **The GUI says what is happening**: a line at the top of the window tells what OpenPOGS is doing and what to do next
  ("ISS arrives in 4:10. Click Start Tracking"). It also shows when the telescope is aligning or moving, and when the
  mount doesn't answer. `openpogs.status.StatusWatcher` gives the same in a script. `Target.name` is the satellite's
  name, set by KStars and `satellite_pass.py`. ([#31])
- **Setup in one window, with profiles**: the location, the alignment and all devices with their settings are in
  *Setup and profiles*, instead of seven windows. They can be saved under a name and loaded at once, together with the
  tracking settings. `openpogs.profiles` does the same in a script. ([#32])
- **The main window is clearer**: with *Auto*, the coarse camera is shown as soon as it is connected, not only while
  tracking. *Check alignment* is next to the alignment, and *Open KStars* next to *Set Target*. The *Camera tools* say
  what a click on the image does. The marks on the image are brighter, the error and time are hidden when there are none,
  and the image doesn't move when the controls on the left get a scrollbar. ([#37])
- *Manual control* starts with the present position instead of 0, 0, says what is wrong with a position, and refuses to move
  the telescope while tracking. ([#37])
- *Setup and profiles* is clearer: it says what is missing before the telescope can be aligned, messages are at the bottom
  of the window, a button is blue while something that was typed is not used yet, the *Settings* button of the device
  that is shown is lighter, and types have names (*Simulated*). A typed location is no longer lost when a device is
  connected. ([#36])
- **Get from KStars**, next to the location in *Setup and profiles*, takes the location that is set in KStars. KStars has to
  be open, but on Linux not connected. `openpogs.kstars.read_kstars_location` does the same in a script. ([#36])
- **Check alignment**, in *Setup and profiles*: centre a star or planet in the camera and click *Check* to see how far off
  the mount is, and if that is inside the view of the coarse camera. *Correct* removes the error: one object corrects
  mostly the azimuth, two or more also the tilt. *Start again* undoes it.
  The alignment is green once a star that wasn't used for the correction is close enough, and red if targets may be
  outside the view.
  It needs no plate solving, so it works with a small coarse field.
  `openpogs.pointing` and `Alignment.set_alignment_from_objects` do the same in a script. With observations from three
  nights with a CPC 800, up to 1.7 arcminutes was left after the correction. Not yet used on the sky. ([#36])
- *Align on the stars* says what the telescope will do before it moves, and if the star camera's view is too small for it.
  ([#36])
- **Aligned by default**: with a mount and a location, the GUI takes the mount's angles as they are (alt-az, or equatorial
  if the mount has that set) and says *Alignment not checked* until that is done. `System.use_mount_angles` does this in a
  script; without it, or another alignment, `System` still refuses to track. ([#36])
- **Without a star camera, the GUI uses the coarse camera** to align on the stars. Connect a star camera only if it is a
  separate one. ([#31])
- **The devices that can be connected are listed** in *Which one*, in *Setup and profiles*: the mounts or cameras of the
  INDI server and of Alpaca servers on the network, serial ports, and simulated devices. If only one is left, it is
  filled in. A name can still be typed. `find_devices()` of a driver does the same in a script, e.g.
  `Mount.get_driver('indi').find_devices()`. ([#31])
- **Calibrate the cameras** in *Setup and profiles*: with a star in view, OpenPOGS makes small moves and measures the
  rotation and plate scale of each camera, whether its image is mirrored, and where the target has to be in the coarse
  camera to be seen in the fine camera. The values are shown next to the old ones and only used after a click.
  `System.calibrate_cameras()` does the same in a script. Not tested with a real telescope yet. ([#34])
- **The error and the time left in large numbers** above *Start Tracking*, always in view. The error is green while a
  camera confirms it. ([#32])
- **Graph of the tracking error** over the last minute, in altitude and azimuth. Point at it to read the values.
  `ControlLoopThread.error_history` has them for scripts. ([#32])
- `Alignment.method`, `Alignment.set_alignment` and `Alignment.clear_alignment`. `IndiMount.equatorial` can be set in the
  GUI. ([#32])
- The live view has *Auto*, the new default: it shows the camera used for tracking once tracking starts. ([#31])

### Changed

- The window can be resized, and fits on small screens. The camera image and the graph grow and shrink with it. On
  high-resolution screens the image, its markers and the selection buttons are as large as the text. ([#32])
- The GUI shows the mode, position, error and time left; all other values are under *Details*. Tracking modes and
  controller properties are under *Advanced settings*. Opening one closes the other. ([#31])
- Buttons can be read when a device is ready, not ready, or under the mouse. *Start Tracking* and *Stop Tracking* are
  larger, and *Start Tracking* is disabled until tracking can start. Abbreviations are spelled out. ([#31])
- The controls are in the order of use: setup, target, telescope. *Manual control* and the *Camera tools* (*Manual
  Acquire*, *Add Offset*, *Align Cameras*) are hidden until clicked. ([#32])
- Azimuths are shown from 0 to 360 degrees, as in KStars. *Set Manual* is now *Set Target*. ([#32])
- *Details* is a table with names and units, such as "Search radius (″)" instead of `ct_search_rad`. ([#32])
- Settings of devices, the control loop and the trackers have names and units, such as "Exposure time (ms)", with a field
  for each number, checkboxes, and lists for fixed choices. An empty field is `None`. The plate scale is shown without
  binning, as it has to be typed; before, retyping it with binning 2 made it twice too large. Its name says of
  which pixels it is. Numbers are centred in their fields. ([#32], [#31])
- For an equatorial mount over INDI, the settings say *Declination limits* and *Hour angle limits*. Switching
  `IndiMount.equatorial` off restores the altitude limits, and setting it again no longer resets the declination limits.
  ([#31])
- The Setup window can be resized, and stays the same size when the settings of a device are shown. ([#32])
- The settings that only a simulated mount or camera has are in a *Simulation* section. ([#32])
- Setup has one button for each device, *Connect* or *Disconnect*, and says "Connected", "Not connected" or "Connection
  failed". A device that is disconnected stays filled in and gets its settings back when it is connected again. ([#32])
- *Set Target* has clearer titles and buttons, and shows its times to the second. ([#32])
- The settings of a tracker are those of the camera that is connected now, not of the first one. ([#32])
- Flat buttons, dark entry fields and one font. ([#32])
- *Set from File* is gone from the window: it was never implemented. ([#32])
- The stop button is always enabled, but red only while the telescope tracks or moves. ([#32])

### Fixed

- `Alignment.get_enu_altaz_from_com_altaz` called itself without end. ([#37])
- Stopping while the telescope aligns on the stars stops it at once, also with *Abort* in KStars. Before, it first finished
  the move to the next place, and the GUI froze until then. ([#36])
- If tracking fails, the GUI shows why. The error that ended it is no longer replaced by "cannot join current thread",
  and the mount gets its second stop command. ([#31])
- Stopping while the mount slews to the start of a pass, or waits for the satellite to rise, takes effect at once.
  Before, the GUI froze until the slew ended or the pass began. ([#30])
- `IndiMount` reverses the rates of alt-az mounts through zero too, instead of switching tracking off and on. That also
  stopped the axis that didn't reverse: at the top of a satellite pass, where the altitude reverses, the azimuth of a
  CPC 800 fell about 350″ behind. ([#35])
- Changing the exposure time of a running `IndiCamera` could make it take single exposures from then on, with fewer images
  per second: if an image was still on its way, the driver's answer to stopping the exposures was taken for a failure.
  And after a real refusal of fast exposure, one late image could keep it from being tried again at longer exposures.
  ([#33])
- `IndiMount` can connect to a mount that is already tracking, for example after a GoTo. ([#29])
- `IndiMount` sets the rates to zero before it switches tracking off. A mount can keep the last ones and use
  them when tracking is next switched on. ([#29])
- Open-loop and spiral offsets in azimuth are now also scaled correctly at negative altitudes (declinations). ([#29])

## [0.1.0] - 2026-12-20

The first release of OpenPOGS: everything since the fork.

### Highlights

- **Simulation**: a simulated mount and cameras that draw the satellite and the star field with motion blur and
  noise, so that a whole pass can be tracked, from open loop to fine closed loop, without hardware or a clear night.
- **Open protocols (INDI)**: INDI cameras and mounts, behind common `Mount` and `Camera` interfaces. Field-tested
  with a Celestron CPC 800 (through a modified `indi_celestron_gps`) and ZWO cameras: 464 s of unbroken fine closed
  loop on a rocket body, 3.8″ RMS on the sky once settled ([EXPERIMENTS.md](EXPERIMENTS.md)).
- **Tests and verification**: 136 unit tests, comparisons with the original pypogs code, end-to-end closed-loop
  runs on the simulator, and CI on every pull request.
- **Modernised** for current Python (3.14) and libraries.

### Upgrading from pypogs

The Python package is now `openpogs`: change `import pypogs` to `import openpogs` and `pypogs.` to `openpogs.` in
your scripts ([#18]). Otherwise scripts and the GUI work as before: `openpogs.Mount`, `openpogs.Camera` and
`openpogs.Receiver`, the models `celestron`, `ptgrey` and `ni_daq`, and their settings are unchanged
(`tests/test_pypogs_equivalence.py` compares the mount and camera with the original code; `Receiver` is the original
code, moved to `openpogs/hardware/receiver.py`).
Check your scripts for these differences:

- pypogs' `hardware.py` is now the package `openpogs/hardware/`. `from openpogs.hardware import Mount, Camera,
  Receiver` works; the drivers are in their own modules (`celestron.CelestronMount`, `ptgrey.PtGreyCamera`). The lists
  of models are `Mount.supported_models()` and `Camera.supported_models()` instead of `_supported_models`
  (`Receiver` is unchanged). ([#2])
- The GUI example is `examples/run_openpogsGUI.py` (was `run_pypogsGUI.py`). Data and debug logs go to
  `openpogs/data/` and `openpogs/debug/` (the log file is `openpogs.txt`), and the loggers are named
  `openpogs.…`. ([#18])
- Image timestamps are timezone-aware UTC `datetime`s; they were naive UTC. Comparing them with naive `datetime`s
  raises TypeError. ([#2])
- An unknown or missing mount or camera model raises ValueError; it was AssertionError, or an empty, unusable
  device when no model was given. ([#2])
- A mount that stops answering raises AssertionError from `get_alt_az()` and `is_moving`. Before, `get_alt_az()`
  raised TypeError, which the alignment routine doesn't catch, and `is_moving` returned True, so waiting for a
  move ran into its 120 s timeout. ([#2])
- `max_rate` can't be set above the mount's `rate_limit` (Celestron: 4.55°/s). ([#2])
- tetra3 is part of the repository instead of a git submodule, so `git submodule` commands aren't needed.
  ([#1])
- `requirements.txt` gives minimum versions instead of exact pins. ([#1])

### Added

- Common `Mount` and `Camera` interfaces (`openpogs/hardware/base.py`). A driver is a subclass in its own module,
  registered by its model name, and `Mount.rate_limit` gives the fastest rate it allows. ARCHITECTURE.md lists what
  a driver implements. ([#2])
- A simulated mount and camera, model `sim` (`SimMount`, `SimCamera`), to run OpenPOGS and its GUI without hardware.
  The camera draws the System's target and the tetra3 stars where the mount points, with motion blur, noise and
  configurable errors (mount misalignment, TLE timing, camera offset); `attach(system)` connects them. The sky and
  exposure simulation and the simulation clock are in `openpogs.sim`, which doesn't depend on the rest of OpenPOGS.
  ([#3])
- INDI cameras and mounts, model `indi` (`IndiCamera`, `IndiMount`), with identity `'Device name'` or
  `'Device name@host:port'`, through a small INDI client that uses only the standard library
  (`openpogs.hardware.indi_client`). Cameras work with INDI CCD drivers (field-tested with ZWO's) and take
  mid-exposure timestamps from `DATE-OBS`; they fall back to single exposures when the driver refuses fast exposure,
  ask again for an exposure that never returns, and capture in 16 bits. Mounts need a driver that sets signed axis
  rates through `TELESCOPE_TRACK_RATE`, such as the modified Celestron driver; rate-controlled slews are sent at
  5 Hz. [Supported hardware](docs/hardware.rst) lists the tested devices and which mount drivers qualify.
  ([#4], [#14], [#15])
- Examples that track a pass without hardware: `examples/sim_pass.py`, a simulated pass, and
  `examples/satellite_pass.py --tle FILE`, the next pass of a real satellite. With `--indi-mount NAME`, both track
  through an INDI mount while the simulated cameras draw what it points at. `examples/indi_GUI.py` starts the GUI
  with INDI devices given by name. ([#8], [#10], [#12])
- Tests, run with `python -m unittest discover -s tests -t .`: unit tests with fake Celestron, FLIR and INDI
  hardware (and INDI's simulators and the SatTrack Mount Simulator when installed), comparisons with the original
  pypogs code, and the simulator. Scripts in `tests/regression/`, run by hand, compare open-loop tracking with the
  original code, run a simulated pass closed loop (directly, through a fake INDI mount, or through indiserver and
  the SatTrack Mount Simulator, a C++ INDI driver of an alt-az mount with signed axis rates), and measure an INDI
  camera's frame rate and latency. ([#2], [#3], [#4], [#5])
- CI with GitHub Actions on every pull request: `ruff check .`, checking for bugs only (settings in `ruff.toml`),
  and the unit tests. ([#11])
- Documentation of what OpenPOGS adds: the installation guide's INDI sections (building the Celestron driver with
  custom tracking, and trying INDI without hardware with the SatTrack Mount Simulator and KStars as a second
  client), `docs/hardware.rst` (supported devices, what an INDI mount driver needs, and how other drivers' custom
  rates compare), ARCHITECTURE.md (a developer guide), and EXPERIMENTS.md (the simulator results and the latest
  field test), with a timelapse and plots in `docs/media/`. ([#1], [#8], [#9], [#17])
- CONTRIBUTING.md, with issue forms for bug reports and hardware reports. ([#17])
- `LICENSE`: the Apache License 2.0, the license of pypogs, which OpenPOGS keeps. `NOTICE.txt` gives the copyright
  (QRBIT) and the notices of pypogs, tetra3 and Tetra; it held a copy of the license before. `AUTHORS` names the
  author. ([#17])

### Changed

- Celestron serial exchanges are serialised, so commands from the control loop and the GUI can't interleave on the
  serial line. ([#2])
- The GUI lists the mount's `zero_altitude` setting last instead of first. ([#2])
- tetra3 is patched for numpy 1.24 and later and for current scipy. Tested on Python 3.14. ([#1])
- README.rst describes OpenPOGS instead of pypogs: a timelapse and the results of a pass tracked on the sky,
  simulation, open protocols (INDI, ASCOM Alpaca next), applications, quick start, tests, and links to pypogs'
  documentation for what OpenPOGS hasn't changed, with pypogs' attribution and citation under *Based on pypogs*.
  pypogs' own performance figures are left out, as they were measured with ESA's hardware. ([#6], [#17])
- The installation guide (`docs/installation.rst`) is for OpenPOGS: its repository, tetra3 included, current
  Python, and INDI and simulator setup. The Sphinx documentation builds from any directory and is titled OpenPOGS.
  ([#7])
- `examples/setupCLI_runGUI.py` has its hardware and location settings (camera serial numbers, mount port,
  location) at the top, saves images in `examples/saved_images` instead of a Windows path on ESA's laptop, and
  runs from any directory, as does `run_openpogsGUI.py`. ([#8])

### Removed

- The GUI guide (`docs/gui_instructions.rst`) and the focal plane assembly guide (`docs/fpa_build.rst`), with their
  figures. They were pypogs' own and still apply, so the README and the documentation's contents link to them in
  [pypogs' documentation](https://pypogs.readthedocs.io/en/latest/) instead. ([#17])

### Fixed

- `set_rate_alt_az` checked the azimuth rate against the altitude limit; each axis is now checked against its own.
  ([#2])
- Rates above the Celestron's 16-bit limit wrapped around (4.6°/s became about 0.05°/s); they are now clamped.
  ([#2])
- `Mount(..., auto_init=False)` was ignored. ([#2])
- `azi_limit = None` failed with AssertionError; it now clears the limits, as `alt_limit = None` did. ([#2])
- Warnings from current Python and astropy (an invalid escape sequence in a docstring, astropy's deprecated
  `in_units`). ([#1])
- `from pypogs import *` failed with AttributeError, because of missing commas in `__all__`; it now also exports
  `GUI`. ([#11])
- Setting `System.tetra3` raised NameError (a typo, after the instance was already set). ([#11])

[Unreleased]: https://github.com/qrbit-labs/openpogs/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/qrbit-labs/openpogs/releases/tag/v0.1.0
[#1]: https://github.com/qrbit-labs/openpogs/pull/1
[#2]: https://github.com/qrbit-labs/openpogs/pull/2
[#3]: https://github.com/qrbit-labs/openpogs/pull/3
[#4]: https://github.com/qrbit-labs/openpogs/pull/4
[#5]: https://github.com/qrbit-labs/openpogs/pull/5
[#6]: https://github.com/qrbit-labs/openpogs/pull/6
[#7]: https://github.com/qrbit-labs/openpogs/pull/7
[#8]: https://github.com/qrbit-labs/openpogs/pull/8
[#9]: https://github.com/qrbit-labs/openpogs/pull/9
[#10]: https://github.com/qrbit-labs/openpogs/pull/10
[#11]: https://github.com/qrbit-labs/openpogs/pull/11
[#12]: https://github.com/qrbit-labs/openpogs/pull/12
[#13]: https://github.com/qrbit-labs/openpogs/pull/13
[#14]: https://github.com/qrbit-labs/openpogs/pull/14
[#15]: https://github.com/qrbit-labs/openpogs/pull/15
[#17]: https://github.com/qrbit-labs/openpogs/pull/17
[#18]: https://github.com/qrbit-labs/openpogs/pull/18
[#29]: https://github.com/qrbit-labs/openpogs/pull/29
[#30]: https://github.com/qrbit-labs/openpogs/pull/30
[#31]: https://github.com/qrbit-labs/openpogs/pull/31
[#32]: https://github.com/qrbit-labs/openpogs/pull/32
[#34]: https://github.com/qrbit-labs/openpogs/pull/34
[#36]: https://github.com/qrbit-labs/openpogs/pull/36
[#37]: https://github.com/qrbit-labs/openpogs/pull/37
[#35]: https://github.com/qrbit-labs/openpogs/pull/35
[#33]: https://github.com/qrbit-labs/openpogs/pull/33
