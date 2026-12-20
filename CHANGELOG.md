# Changelog

OpenPOGS is a fork of ESA's [pypogs](https://github.com/esa/pypogs), taken from its `master` branch at commit
`a0340bf` (11 March 2022). This file lists what has changed since then. [ARCHITECTURE.md](ARCHITECTURE.md) explains
the design and the reasons in more detail.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/). Each pull request adds its changes under the next version, with its
Jira key.

## [0.1.0] - not released yet

The first release of OpenPOGS: everything since the fork.

### Highlights

- **Simulation**: a simulated mount and cameras that draw the satellite and the star field with motion blur and
  noise, so that a whole pass can be tracked, from open loop to fine closed loop, without hardware or a clear night.
- **INDI**: INDI cameras and mounts, behind common `Mount` and `Camera` interfaces. Field-tested with a Celestron
  CPC 800 (through a modified `indi_celestron_gps`) and ZWO cameras: 464 s of unbroken fine closed loop on a rocket
  body, 3.8″ RMS on the sky once settled ([EXPERIMENTS.md](EXPERIMENTS.md)).
- **Tests and verification**: 136 unit tests, comparisons with the original pypogs code, end-to-end closed-loop
  runs on the simulator, and CI on every pull request.
- Runs on current Python (3.14) and libraries.

### Upgrading from pypogs

Scripts and the GUI work as before: `pypogs.Mount`, `pypogs.Camera` and `pypogs.Receiver`, the models
`celestron`, `ptgrey` and `ni_daq`, and their settings are unchanged (`tests/test_pypogs_equivalence.py` compares
the mount and camera with the original code; `Receiver` is the original code, moved to `pypogs/hardware/receiver.py`).
Check your scripts for these differences:

- `pypogs/hardware.py` is now the package `pypogs/hardware/`. `from pypogs.hardware import Mount, Camera, Receiver`
  still works; the drivers are in their own modules (`celestron.CelestronMount`, `ptgrey.PtGreyCamera`). The lists
  of models are `Mount.supported_models()` and `Camera.supported_models()` instead of `_supported_models`
  (`Receiver` is unchanged). (KAN-14)
- Image timestamps are timezone-aware UTC `datetime`s; they were naive UTC. Comparing them with naive `datetime`s
  raises TypeError. (KAN-14)
- An unknown or missing mount or camera model raises ValueError; it was AssertionError, or an empty, unusable
  device when no model was given. (KAN-14)
- A mount that stops answering raises AssertionError from `get_alt_az()` and `is_moving`. Before, `get_alt_az()`
  raised TypeError, which the alignment routine doesn't catch, and `is_moving` returned True, so waiting for a
  move ran into its 120 s timeout. (KAN-14)
- `max_rate` can't be set above the mount's `rate_limit` (Celestron: 4.55°/s). (KAN-14)
- tetra3 is part of the repository instead of a git submodule, so `git submodule` commands aren't needed.
  (KAN-13)
- `requirements.txt` gives minimum versions instead of exact pins. (KAN-13)

### Added

- Common `Mount` and `Camera` interfaces (`pypogs/hardware/base.py`). A driver is a subclass in its own module,
  registered by its model name; ARCHITECTURE.md lists what a driver implements. (KAN-14)
- `Mount.rate_limit`: the fastest rate the driver allows. (KAN-14)
- Simulated mount and camera, model `sim` (`SimMount`, `SimCamera`), to run pypogs and its GUI without hardware.
  The camera draws the System's target and the tetra3 stars where the mount points, with motion blur, noise and
  configurable errors (mount misalignment, TLE timing, camera offset). `attach(system)` connects them. (KAN-20)
- `pypogs.sim`: sky and exposure simulation (satellite and star positions, image rendering) and a simulation clock
  that can start at any time, e.g. at a satellite pass. It doesn't depend on the rest of pypogs. (KAN-20)
- INDI cameras and mounts, model `indi` (`IndiCamera`, `IndiMount`), with identity `'Device name'` or
  `'Device name@host:port'`. Cameras are written for any INDI CCD driver (ZWO, QHY, …; so far measured with INDI's
  CCD simulator), with mid-exposure timestamps from `DATE-OBS`. Mounts need a driver whose `TELESCOPE_TRACK_RATE`
  sets signed axis rates, such as the modified Celestron driver; INDI's standard drivers and its telescope simulator
  can't do continuous rate control. (KAN-15)
- `pypogs.hardware.indi_client`: a small INDI client using only the standard library. (KAN-15)
- Tests of `IndiMount` through indiserver with the SatTrack Mount Simulator, a C++ INDI driver of an alt-az mount with
  signed axis rates (built separately; see ARCHITECTURE.md), and `closed_loop_sim.py --mount indi-server`. (KAN-24)
- Tests, run with `python -m unittest discover -s tests -t .`: unit tests with fake Celestron and FLIR hardware,
  comparisons with the original pypogs code, the simulator, and the INDI drivers against a fake INDI server. Scripts
  in `tests/regression/`, run by hand, compare open-loop tracking with the original code, run a simulated pass
  closed loop (with `SimMount` or through INDI), and measure an INDI camera's frame rate and latency. (KAN-14,
  KAN-20, KAN-15)
- ARCHITECTURE.md, describing the inherited code and the changes. (KAN-13)
- Examples `examples/sim_pass.py`, which sets up a simulated satellite pass and starts the GUI to track it without
  hardware, and `examples/indi_GUI.py`, which starts the GUI with INDI devices given by name. (KAN-18)
- *Trying INDI without hardware* in the installation guide: installing INDI, building the SatTrack Mount Simulator
  (now in the private repository qrbit-labs/indi-sattrack-simulator), running the GUI and the INDI tests with
  INDI's simulators. (KAN-18)
- An optional step in *Trying INDI without hardware*: watching the mount in KStars, as a second INDI client, while
  OpenPOGS drives it. (KAN-18)
- `examples/sim_pass.py --indi-mount NAME [--server HOST:PORT]`: the simulated pass with an INDI mount, so the
  satellite is tracked through INDI while the simulated cameras draw what that mount points at. (KAN-18)
- `examples/satellite_pass.py --tle FILE [--satellite NAME]`: like `sim_pass.py`, with the next pass of a real
  satellite, found from its TLE; the simulation clock starts a minute before it. The installation guide shows how to
  show the same satellite in KStars. (KAN-18)
- CI with GitHub Actions on every pull request: `ruff check .`, checking for bugs only (settings in `ruff.toml`), and
  the unit tests. (KAN-26)
- `LICENSE`: the Apache License 2.0, the license of pypogs, which OpenPOGS keeps; the README says so. (KAN-18)
- EXPERIMENTS.md: the simulator results and the latest field test (2026-12-16), written up as a short paper
  (setup, method, results, limitations). (KAN-18)
- `docs/hardware.rst`: the supported devices, the tested INDI cameras and mounts, what an INDI mount driver needs
  for tracking, how other INDI mount drivers' custom rates compare (OnStepX, Celestron AUX, EQMod, …), and ASCOM
  Alpaca (in development). (KAN-18)
- `docs/media/`: a timelapse of a pass tracked on the sky, its tracking-error plot, and a simulated pass shown in
  KStars, for the README. (KAN-18)

### Changed

- Celestron serial exchanges are serialised, so commands from the control loop and the GUI can't interleave on the
  serial line. (KAN-14)
- The GUI lists the mount's `zero_altitude` setting last instead of first. (KAN-14)
- tetra3 is patched for numpy 1.24 and later and for current scipy. Tested on Python 3.14. (KAN-13)
- README.rst describes OpenPOGS instead of pypogs: a timelapse and the results of a pass tracked on the sky,
  simulation, open protocols (INDI, ASCOM Alpaca next), applications, quick start, tests, and links to pypogs'
  documentation for what OpenPOGS hasn't changed, with pypogs' attribution and citation under *Based on pypogs*.
  pypogs' own performance figures are left out, as they were measured with ESA's hardware. (KAN-18)
- The installation guide (`docs/installation.rst`) is for OpenPOGS: its repository, tetra3 included, current
  Python, and INDI and simulator setup. The Sphinx documentation builds from any directory and is titled OpenPOGS.
  (KAN-18)
- `examples/setupCLI_runGUI.py` has its hardware and location settings (camera serial numbers, mount port,
  location) at the top, saves images in `examples/saved_images` instead of a Windows path on ESA's laptop, and
  runs from any directory, as does `run_pypogsGUI.py`. (KAN-18)

### Removed

- The GUI guide (`docs/gui_instructions.rst`) and the focal plane assembly guide (`docs/fpa_build.rst`), with their
  figures. They were pypogs' own and still apply, so the README and the documentation's contents link to them in
  [pypogs' documentation](https://pypogs.readthedocs.io/en/latest/) instead. (KAN-18)

### Fixed

- `set_rate_alt_az` checked the azimuth rate against the altitude limit; each axis is now checked against its own.
  (KAN-14)
- Rates above the Celestron's 16-bit limit wrapped around (4.6°/s became about 0.05°/s); they are now clamped.
  (KAN-14)
- `Mount(..., auto_init=False)` was ignored. (KAN-14)
- `azi_limit = None` failed with AssertionError; it now clears the limits, as `alt_limit = None` did. (KAN-14)
- Warnings from current Python and astropy (an invalid escape sequence in a docstring, astropy's deprecated
  `in_units`). (KAN-13)
- `from pypogs import *` failed with AttributeError, because of missing commas in `__all__`; it now also exports
  `GUI`. (KAN-26)
- Setting `System.tetra3` raised NameError (a typo, after the instance was already set). (KAN-26)
- A rate-controlled slew of an INDI mount sent thousands of rate commands a second, each passed on by the driver
  to the mount (a Celestron hand controller at 9600 baud). `IndiMount` slews now send them at 5 Hz, as the tracking
  loop does; the new `Mount.slew_update_period` sets the period (0, as before, for the other drivers). (KAN-17)
- INDI cameras whose driver refuses fast exposure (INDI does when the exposure is shorter than the upload time, e.g.
  a ZWO ASI662MC under 0.18 s) got one frame per retry, about 1 frame/s, or none after a settings change. They now
  switch to single exposures (about 5 frames/s with the ASI662MC). (KAN-17)
- An INDI camera stopped for good when the driver never answered one exposure (no image, no error; a ZWO ASI662MC
  in the field test of 2026-12-08). The exposure is now asked for again after the exposure time plus
  `IndiCamera.stall_timeout` (3 s), counted in `stalled_exposures`; after `max_stall_restarts` (5) in a row the
  camera is stopped with an error. (KAN-17)
- An INDI camera kept the capture format the driver had (ZWO drivers keep it between runs); an 8-bit format made
  the spot trackers miss everything. `IndiCamera` now selects the driver's 16-bit capture format on connect and
  logs it. (KAN-17)
- Wrong figures in ARCHITECTURE.md and this file (the Celestron wrap-around, the unit-test time, line counts), and
  ARCHITECTURE.md brought up to date with INDI and the simulator. (KAN-18)

[0.1.0]: https://github.com/qrbit-labs/openpogs/releases/tag/v0.1.0
