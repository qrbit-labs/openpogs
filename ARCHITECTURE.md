# OpenPOGS developer guide

How OpenPOGS is built, for anyone changing it or adding hardware: how the pieces fit, the device interfaces and how
to write a driver, the simulator, INDI, and the tests. [CHANGELOG.md](CHANGELOG.md) lists what changed from pypogs,
and [EXPERIMENTS.md](EXPERIMENTS.md) the results on the simulator and on the sky.

## Repository layout

| Path | What it is |
|---|---|
| `openpogs/pointing.py` | Where stars and planets are, and the correction of the alignment with them |
| `openpogs/system.py` | `System` (the top-level object), `Alignment` (location and mount orientation), `Target` (TLE or RA/Dec target) |
| `openpogs/tracking.py` | `ControlLoopThread` (the closed-loop controller), `TrackingThread` (one per camera), `SpotTracker` (finds and follows the spot in images) |
| `openpogs/hardware/` | Device interfaces and drivers, see [Hardware abstraction layer](#hardware-abstraction-layer) |
| `openpogs/sim/` | Sky and camera simulation, see [Simulator](#simulator) |
| `openpogs/gui.py` | The Tkinter GUI (`GUI` and its frames) |
| `openpogs/error_graph.py` | The GUI's graph of the tracking error |
| `openpogs/profiles.py` | Saving a setup under a name and loading it (`Profiles`, `get_profile`, `apply_profile`) |
| `openpogs/calibration.py` | `Calibration`: measures the rotation and plate scale of the cameras, see [Calibrating the cameras](#calibrating-the-cameras) |
| `openpogs/calibration_window.py` | The GUI's window for that |
| `openpogs/status.py` | `get_status`: what the system is doing and what to do next, in plain words. The GUI shows it |
| `openpogs/kstars.py` | `KStarsServer`: takes satellites to track from KStars, see [KStars](#kstars) |
| `openpogs/kstars_frame.py` | The GUI's bar with *Open KStars* |
| `openpogs/settings_form.py` | The fields for the settings of devices, the control loop and trackers |
| `tetra3/` | ESA's tetra3 plate solver and star database, included directly (pinned version, patched for current numpy/scipy) |
| `examples/` | `run_openpogsGUI.py` (start the GUI), `setupCLI_runGUI.py` (configure hardware in code, then start the GUI), `sim_pass.py` (track a simulated pass in the GUI), `satellite_pass.py` (the same with a real satellite's next pass), `indi_GUI.py` and `alpaca_GUI.py` (start the GUI with INDI or Alpaca devices) |
| `tests/` | Unit tests, comparisons with the original pypogs code, and end-to-end scripts in `tests/regression/`, see [Testing](#testing) |
| `docs/` | Sphinx documentation: installation, supported hardware and API reference. `docs/media/` holds the README's images |

## How the pieces fit

```
                         ┌──────────────── System ────────────────┐
                         │  Alignment   Target (TLE / RA-Dec)     │
                         │                                        │
  star_camera ──┐        │   ControlLoopThread  (PI controller,   │
  coarse_camera ┼──► TrackingThread ──► SpotTracker   modes OL /  │──► mount.set_rate_alt_az(alt, azi)
  fine_camera ──┘   (one per camera)   (tetra3 centroids) CCL/FCL)│
                         │                                        │
  receiver (optional) ───┘                                        │
                         └────────────────────────────────────────┘
```

- **`System`** owns the devices (`star_camera`, `coarse_camera`, `fine_camera`, `mount`, `receiver`), the
  `Alignment`, the `Target`, the `ControlLoopThread`, and one `TrackingThread` each for the coarse and fine cameras.
  Devices are added with `add_star_camera()`, `add_coarse_camera()`, `add_fine_camera()`, `add_mount()` and
  `add_receiver()`, each taking a `model` and an `identity`.
- **`Target`** turns a TLE (via Skyfield) or RA/Dec into a position in the Earth-fixed ITRF frame.
- **`Alignment`** converts between ITRF, local east-north-up (ENU), the mount's own frame (MNT) and the mount's
  reported angles (COM). Auto-alignment plate-solves star camera images with tetra3.
- **`TrackingThread` / `SpotTracker`** read each new camera image (through the camera's event callback), find
  spots with tetra3's `get_centroids_from_image`, filter them by area, brightness and shape (`spot_max_axis_ratio`,
  default 1.5) and keep a smoothed track.
- **`ControlLoopThread`** runs the control loop (up to 5 Hz by default). It computes the target's planned alt/az
  rates and adds a PI correction from the best available source: mount encoders (open loop, OL), coarse camera
  (CCL) or fine camera (FCL). It switches modes automatically and sends the result as **angular rates** with
  `mount.set_rate_alt_az()`.

## Hardware abstraction layer

pypogs' `hardware.py` is split into a package, so that each device can use a different backend (native driver,
INDI, Alpaca) without the tracking code knowing which.

| File | Contents |
|---|---|
| `openpogs/hardware/base.py` | `Mount` and `Camera`: the interfaces, plus everything that doesn't depend on the hardware |
| `openpogs/hardware/celestron.py` | `CelestronMount`, model `celestron` (NexStar serial protocol) |
| `openpogs/hardware/ptgrey.py` | `PtGreyCamera`, model `ptgrey` (Spinnaker/PySpin) |
| `openpogs/hardware/receiver.py` | `Receiver`, unchanged from pypogs (optional photodetector) |
| `openpogs/hardware/simulated.py` | `SimMount` and `SimCamera`, model `sim` (see [Simulator](#simulator)) |
| `openpogs/hardware/indi.py`, `indi_client.py` | `IndiCamera` and `IndiMount`, model `indi`, and a small INDI client (see [INDI](#indi)) |
| `openpogs/hardware/alpaca.py`, `alpaca_client.py` | `AlpacaCamera` and `AlpacaMount`, model `alpaca`, and a small Alpaca client (see [Alpaca](#alpaca)) |

### What the rest of the code uses from the devices

This is what a driver must provide, found by searching `system.py`, `tracking.py` and `gui.py` for every use of a
device.

**Mount** (`hardware.Mount`)

| Member | Used for |
|---|---|
| `initialize()`, `deinitialize()`, `is_init` | Lifecycle |
| `set_rate_alt_az(alt, azi)` | **Tracking: commanded rates in degrees/second.** The control loop's only output. |
| `get_alt_az()` | Encoder angles (open-loop feedback, alignment) |
| `move_to_alt_az(alt, azi, block, rate_control)`, `wait_for_move_to()`, `is_moving`, `stop()`, `move_home()` | Slews, alignment, GUI controls |
| `max_rate`, `alt_limit`, `azi_limit` | Rate and range limits (default `max_rate` 4°/s per axis) |
| `state_cache` | Cached position/state for the GUI |
| `available_properties` | Names of settings the GUI shows and edits with `getattr`/`setattr` |

**Camera** (`hardware.Camera`)

| Member | Used for |
|---|---|
| `initialize()`, `deinitialize()`, `is_init` | Lifecycle |
| `start()`, `stop()`, `is_running` | Continuous image acquisition |
| `add_event_callback(method)`, `remove_event_callback(method)` | **New image → `method(image, timestamp)`**: how tracking threads receive frames |
| `get_latest_image()`, `get_next_image(timeout)` | Single images (alignment, live view) |
| `plate_scale`, `rotation` | Image geometry (arcsec/pixel, rotation) |
| `exposure_time`, `frame_rate` | Acquisition settings |
| `model`, `identity`, `name` | Identification |
| `available_properties` | Names of settings the GUI shows and edits (binning, gain, region of interest, flips, …) |

**Receiver** (`hardware.Receiver`, optional): `initialize()`, `deinitialize()`, `is_init`, `start()`, `stop()`,
`is_running`, `instant_power`, `smooth_power`, `available_properties`.

### Writing a driver

**Creating devices.** `Mount(model='celestron', identity=...)` returns a `CelestronMount`, so
`System`, the GUI's Model field and existing scripts work as before. `Mount.supported_models()` lists the models.
A driver registers itself by naming its model in the class statement:

```python
class CelestronMount(Mount, model='celestron'):
    ...
```

**What the base classes do** (shared by all drivers): name, identity, logging, `initialize()`/`deinitialize()`,
`available_properties`, and

- `Mount`: rate checks against `max_rate` per axis, position limits, `home_alt_az`, the rate-controlled slew
  (`move_to_alt_az`), `stop()`, `wait_for_move_to()`, angle wrapping to (-180, 180], `state_cache`.
- `Camera`: flips and 90° rotations, `plate_scale` and `rotation`, event callbacks, the latest-image cache,
  `get_next_image()`, `get_new_image()`, `get_latest_image()`, `start()`/`stop()`.

**What a driver implements** (abstract methods; Python refuses to create a driver that misses one):

| | Mount | Camera |
|---|---|---|
| All devices | `_check_identity(identity)`, `_connect()`, `_disconnect()` | same |
| Device-specific | `_get_alt_az()`, `_set_rate_alt_az(alt, azi)` | `_start()`, `_stop()`, `is_running`, `exposure_time`, `frame_rate`, `size_max`, `size_readout` |
| Optional | `_rate_limit`, `_move_to_alt_az(alt, azi)` + `_is_slewing()` (the mount's own goto), extra settings in `_driver_properties` | `binning` (default 1), extra settings in `_driver_properties` |

A camera driver delivers each image by calling `self._new_image(image, timestamp)` from any thread.

To add a driver:

1. Subclass `Mount` or `Camera` in a new module in `openpogs/hardware/`, naming its model in the class statement, and
   import the module in `openpogs/hardware/__init__.py` so it registers.
2. Implement the abstract methods above. A mount must give continuous, signed rates on both axes; raise
   `AssertionError` on communication errors.
3. Test it against fake hardware, as `tests/test_celestron.py` (a fake NexStar hand controller) and
   `tests/test_indi.py` (a fake INDI server) do, and run `tests/regression/closed_loop_sim.py` if it can drive the
   simulated pass.
4. Add it to `docs/hardware.rst`.

### Decisions

- **Rates are the mount interface.** The control loop only ever sends per-axis angular rates in degrees/second
  (`set_rate_alt_az`). Every mount backend must support continuous variable rates; position gotos are optional.
- **Rate limits.** A driver reports the fastest rate its protocol or hardware allows as `rate_limit` (Celestron:
  65535/4 arcsec/s ≈ 4.55°/s, the 16-bit limit). `max_rate`, which the control loop clips to, defaults to
  4°/s or `rate_limit` if lower, and can't be set above `rate_limit`. Rates above the 16-bit limit are clamped by
  the Celestron driver instead of wrapping around.
- **Two gimbal axes, any mount type.** The interface is two axes called altitude and azimuth. pypogs' alignment
  estimates the orientation of the mount frame from star observations, so an equatorial mount can be described as
  a tilted alt-az gimbal (declination axis as "altitude", hour-angle axis as "azimuth").
  `Alignment.set_alignment_equatorial()` sets this frame for a polar aligned mount, without star observations. It
  has been checked on the sky on a star (EQ-3 on OnStepX), not yet on a satellite. The automatic star alignment isn't
  suitable: two of its eight points would be below the horizon.
- **Image timestamps** are timezone-aware UTC `datetime`s. The aim is the middle of the exposure; each driver
  documents what it actually gives. The Point Grey driver still gives the arrival time of the image (as in pypogs).
- **Mount communication** errors still raise `AssertionError`, because `System`'s alignment routine catches that.

Deliberate differences from pypogs' behaviour are listed in CHANGELOG.md (*Upgrading from pypogs* and *Fixed*)
and tested in `TestIntendedDifferences` (`tests/test_pypogs_equivalence.py`).

## Simulator

The simulator lets closed-loop satellite tracking run without hardware or a clear night.

| File | Contents |
|---|---|
| `openpogs/sim/render.py` | Draws an exposure of moving point sources: Gaussian PSF, **motion blur** (each source is drawn along its path during the exposure), sky background, shot and read noise, digitisation. numpy/scipy only. |
| `openpogs/sim/sky.py` | Satellite positions from a TLE (Skyfield, matches pypogs' target to 0.05″) and star positions from a catalogue (tetra3's database by default, or random stars). |
| `openpogs/sim/clock.py` | The simulation clock: real speed, settable start time, and a patch so pypogs (astropy `Time.now`) uses it too. |
| `openpogs/hardware/simulated.py` | The pypogs drivers: `SimMount` and `SimCamera` (model `sim`), and `attach(system)`. |

`openpogs/sim/` doesn't import the rest of pypogs, so it could become a separate package.

**SimMount** moves at exactly the commanded rates (no acceleration limit, 6°/s maximum) and remembers its path, so
the camera can draw exactly what it saw during each exposure.

**SimCamera** has presets `coarse` (1280×960, 40.6″/px, 14.4°×10.8°), `fine` (1920×1080, 0.6″/px,
19′×11′) and `star` (the same as `coarse`). Each frame covers *t* to *t* + exposure on the simulation clock and
is delivered with the mid-exposure timestamp. It draws the System's target (`attach(system)`) and the tetra3 stars
where the mount points. Coarse frames take about 55 ms to draw and full fine frames about 80 ms; a smaller
`size_readout` is faster.

**Deliberate errors** for testing acquisition and the controllers: `SimMount.sky_offset` (alignment error),
`SimCamera.boresight_offset` (camera not parallel to the mount axis), `SimCamera.tle_time_offset` (satellite ahead
of or behind its TLE), `SimCamera.timestamp_error`.

Image geometry follows pypogs: x right with azimuth, y up with altitude, rotated by the camera's rotation, centred on
`shape/2`. `tests/test_simulator.py` checks this with pypogs' own `TrackingThread`, at several rotations.

**Not included yet:** acceleration limits and backlash in `SimMount`, binning, hot pixels, clouds, Earth shadow
(the satellite always has the same brightness), annual aberration of the stars (up to 20″, the same for a whole
field), and use from the GUI without a script (`examples/sim_pass.py` is that script).

## INDI

INDI devices use model `indi`, with identity `'Device name'` or `'Device name@host:port'` and default server
`localhost:7624`. Start the server first, e.g. `indiserver indi_asi_ccd`.

**Client.** `openpogs/hardware/indi_client.py` is a small thread-based INDI client using only the standard library
(`indipyclient` copies a snapshot of all properties on every event, too heavy at camera frame rates). It handles
quirks seen with real drivers: properties that stay Busy while an activity runs (tracking), duplicate and stale
updates (an optional settle time), refusals sent only as a message, and timestamps with one-second resolution (each
update is also stamped with its arrival time). It acknowledges TCP packets at once (`TCP_QUICKACK`, Linux), because
indiserver's small writes otherwise cost 40 ms per command.

**Cameras (`IndiCamera`)** work with any INDI CCD driver (ZWO `indi_asi_ccd`, QHY `indi_qhy_ccd`, …):

- FITS images over the `CCD1` BLOB; rows put top-down; colour planes summed; raw Bayer images passed on as they are
  or binned 2×2 (`bayer_bin`).
- **Timestamps** are mid-exposure: `DATE-OBS` (exposure start, set by the driver) plus half of `EXPTIME`.
- **Fast exposure** (`CCD_FAST_TOGGLE`): the driver exposes back to back. Otherwise, or with a `frame_rate` cap,
  each exposure starts when the previous image arrives. INDI refuses fast exposure when the exposure is shorter than
  the upload time (under 0.18 s on a ZWO ASI662MC); the camera then switches to single exposures, and tries fast
  exposure again only for exposures longer than the refused one (not than the image latency: one late image would set
  the limit too high). The driver also answers with Alert when OpenPOGS stops
  the exposures to change a setting. That one is ignored: it comes before the first image taken after the change.
- **Stalled exposures.** When no image arrives within the exposure time plus `stall_timeout` (3 s), a monitor thread
  asks again, counting it in `stalled_exposures`; after `max_stall_restarts` (5) in a row it logs an error and stops
  the camera, so the GUI shows it as not running.
- **16-bit capture.** Drivers can keep an 8-bit capture format (`CCD_CAPTURE_FORMAT`) between runs, which makes the
  spot trackers, whose thresholds are absolute, miss everything. On connect the camera selects the driver's 16-bit
  format (raw or mono first, e.g. `ASI_IMG_RAW16`), otherwise `INDI_MONO`, and logs it.
- Centred region of interest (`CCD_FRAME`), binning that keeps the sensor area, gain (`CCD_GAIN` or ZWO's
  `CCD_CONTROLS`).

Measure a camera's frame rate and latency with:

    indiserver indi_asi_ccd &
    python tests/regression/indi_camera_rates.py "ZWO CCD ASI662MC" --exposures 1,10,50

**Mounts (`IndiMount`).** INDI's custom track rates are usually RA/Dec sky rates added to sidereal tracking, and
INDI's base class refuses to reverse a rate while tracking; pypogs' controller reverses rates all the time.
`IndiMount` is therefore for drivers whose `TELESCOPE_TRACK_RATE` sets **axis rates** in ″/s, signed:
`TRACK_RATE_RA` for azimuth (primary axis), `TRACK_RATE_DE` for altitude (secondary), as the modified Celestron
driver does, or, for equatorial mounts, rates in hour angle and declination (see below).
[docs/hardware.rst](docs/hardware.rst) lists which drivers qualify.

- **Reversals** are sent through zero (only for the axis that reverses), which INDI's base class accepts while
  tracking, so the other axis keeps moving. At the top of a pass the altitude reverses while the azimuth is at its
  fastest. If the driver refuses, tracking is switched off, the rate set, tracking switched on and the rate sent
  again. Both axes stop meanwhile (about 0.3 s on a CPC 800), and the position extrapolation knows this.
- **Positions** come from `MOUNT_AXES`, `HORIZONTAL_COORD` or `EQUATORIAL_EOD_COORD` (converted with the driver's
  location), and are extrapolated with the commanded rates between the driver's updates, which may come only once
  a second.
- **Equatorial mounts** (`IndiMount.equatorial = True`): for any driver that takes rates in hour angle
  (`TRACK_RATE_RA`: 15.04″/s follows the stars, 0 stands still) and declination, which is INDI's convention. These are
  the axes of the tilted gimbal, so the rates pass unchanged and the position is hour angle (from RA and sidereal time)
  and declination. The mount's firmware or driver handles the pier side and the meridian; the camera image turns by
  180° on the other side. INDI sends no new RA/Dec while they don't change, so between updates the hour angle grows at
  the sidereal rate and only the commanded motion relative to the stars is added.
  Nothing here depends on the mount model: set `max_rate` to what the mount can do. What is known about each driver is
  in [docs/hardware.rst](docs/hardware.rst).
- **Rate limit** from the `TELESCOPE_TRACK_RATE` limits (16384″/s ≈ 4.55°/s).
- **Slews are paced.** pypogs' rate-controlled slew (`move_to_alt_az`, used by the GUI, *Start Tracking* and the
  star alignment) sends a new rate as soon as the previous one returns, which through INDI meant thousands of
  commands a second to a 9600-baud hand controller. `Mount.slew_update_period` sets the time between rate commands
  in a slew: 0 (as in pypogs) for the native drivers, 0.2 s (5 Hz, as the tracking loop) for `IndiMount` and
  `AlpacaMount`. Alpaca needs it as much: a Celestron behind INDI's Alpaca server takes about 70 ms for each rate,
  and an unpaced slew queued so many in the driver that the mount kept moving at old rates.

### INDI mount simulator

The **SatTrack Mount Simulator** (`indi_sattrack_simulator`, a C++ INDI driver from
[qrbit-labs/indi-sattrack-simulator](https://github.com/qrbit-labs/indi-sattrack-simulator)) simulates an alt-az
mount with the interface `IndiMount` expects: signed axis rates through `TELESCOPE_TRACK_RATE` in custom tracking
mode, positions in `HORIZONTAL_COORD` every second. It is built on INDI's `INDI::Telescope` base class, like the
modified Celestron driver, so OpenPOGS is tested against INDI's own behaviour (refusing reversals while tracking,
property states) through a real `indiserver`. Its `SIM_SETTINGS` add an acceleration limit, a delay before rate
commands take effect, the 0.25″/s rate step of the NexStar protocol and a misalignment; `SIM_TRUTH` gives its exact
motion, which `tests/sattrack_sim.py` reads to check OpenPOGS' positions and to draw the simulated camera images.
INDI's CCD simulator can follow it (its `ACTIVE_TELESCOPE`), drawing stars where it really points.

Build it (needs `libindi-dev libnova-dev cmake`) and point OpenPOGS at it; the installation guide's *Trying INDI
without hardware* walks through the whole setup.

    cmake -B build && cmake --build build      # in indi-sattrack-simulator
    export INDI_SATTRACK_SIM=$PWD/build/indi_sattrack_simulator
    python -m unittest tests.test_indi.TestSatTrackSimulator     # in openpogs
    python tests/regression/closed_loop_sim.py --mount indi-server [--acceleration 2 --rate-delay 50]


## Calibrating the cameras

`System.calibrate_cameras()` (`openpogs/calibration.py`) measures `Camera.rotation`, `Camera.plate_scale`, whether the
image is mirrored, and `goal_x_y` of the coarse camera for a target that is at the goal of the fine camera.

- The target is a star. The mount follows it by rate and stops at five places in an L shape around it. At each, the
  difference between where the star is and where the mount points is compared with where the spot is in the images; a
  least-squares fit of the two gives a 2×2 matrix and an offset for each camera. An alignment error is part of the offset.
- Each axis only moves in the direction in which the star moves, so the gears stay on one side. The way to the first place
  takes up the backlash, up to half the span.
- The first moves span 130″, whatever plate scale is set, as that may be wrong. If the star moved less than 60 pixels in a
  camera, it is measured again with larger moves.
- The angles are those of the mount's axes, so an equatorial mount works the same way.
- Nothing is changed before `Calibration.apply()`. A camera is refused if the star is lost or near the edge, or if it
  didn't move as the mount did. The brightest spot is taken to be the target; that isn't checked.
- Profiles save the rotation and plate scale but not the goal, like all goals.


## GUI

- **Status line.** The line at the top of the window and whether *Start Tracking* is enabled both come from
  `get_status` (`openpogs/status.py`). It has no window code, so it is tested without a display. It only reads cached
  state. `StatusWatcher` reads the mount once a second, in a thread, but not while tracking or aligning.
  A failed control loop keeps its exception in `ControlLoopThread.error`.
- **Star camera.** Without one, `SetupWindow.fill` makes the coarse camera `System.star_camera` too, and its row says so.
  What is written in that row is always a separate camera. `System` itself doesn't do this, so scripts still call
  `add_star_camera_from_coarse()`. Clearing a shared star camera disconnects the coarse camera, so `_unshare` connects it
  again.
- **The stop button is never disabled**, whatever the status says. It is red only if there is something to stop, or if
  that isn't known.
- **Camera view.** With *Auto*, the view follows the tracking mode. When nothing is tracked it starts the coarse camera,
  or the fine one if there is no other, to show where the telescope points. It tries that once: a camera that can't start
  would keep the window busy. While tracking or aligning it starts nothing. It doesn't change while the next click on the image has a meaning
  (*Manual Acquire*, *Add Offset*, *Align Cameras*), and goes back from the fine camera only after 3 s without its track.
- **Window size.** The camera image takes the room that is left. The controls on the left scroll if the window is too low
  (`ScrollableFrame`), but the large numbers (`ReadoutFrame`), *Start Tracking* and *Stop* are outside the scrolling
  part. The corner of the image is always (0, 0) in canvas coordinates; clicks are converted with `canvasx`/`canvasy`, `image_size` and `image_scale`.
- **High-resolution screens.** Tkinter makes only text larger there. Multiply sizes in pixels by `get_text_scale()`.
- **Error graph.** `ControlLoopThread.error_history` has the signed error of every loop, as the window updates too
  slowly to show a swing. The azimuth error is multiplied by the cosine of the altitude. The scale fits the last 20 s in
  the present mode; larger errors leave the plot.
- **Alignment.** Without another one, `SetupWindow.fill`, `apply_profile` and `use_kstars_location` call
  `System.use_mount_angles()`, which is `set_alignment_enu()` or, if the mount has `equatorial` set,
  `set_alignment_equatorial()`. The status line says that it isn't checked. `System` itself has no default.
- **Checking the alignment** (`pointing.py`, `pointing_window.py`). `Alignment.check_object` compares the mount's angles with
  where a star or planet is, and `set_alignment_from_objects` fits the rotation of the mount's axes to them (Kabsch).
  Directions have no refraction, like those of the targets. The main axis is also one of the directions, with a weight of
  1 for one object, else 0.01; with 0.1 it left 1 to 2 arcminutes on a mount that was tilted by 0.5°. While tracking,
  the angles come from `Mount.state_cache`. With two objects, what is left only shows if their distance is right: a third
  one tells more. `get_alignment_state` gives its text and colour; checking
  a star that was used for the correction doesn't make it green. *Start again* goes back to `use_mount_angles()`, also after an alignment on the
  stars. A correction isn't saved, like an alignment on the stars.
- **Setup window.** `SetupWindow` replaces a window for each device, the location and the alignment. Changes there are
  refused while tracking, except for device settings.
- **Finding devices.** `find_devices()` of a driver returns identities for the list in *Which one*. It must only ask for
  names: no connecting, and no opening of serial ports, as that restarts some mounts. INDI devices are chosen by the
  type in their `DRIVER_INFO`. The search takes up to seconds, so it runs in a thread that doesn't use Tkinter; the
  window checks for its result.
- **Profiles** are JSON files in `~/.openpogs/profiles`, outside the repository as they contain the location. They have
  what `available_properties` lists for each device, tracker and the control loop, so a new setting is saved if it is
  listed there. `plate_scale` is saved without binning, as its setter takes it. An alignment on the stars is not saved:
  an old one would point the telescope the wrong way.
- **Setting names.** `settings_form.py` shows the settings of devices, the control loop and trackers. A new one needs a name
  with its unit in `SETTING_NAMES`, and if it is a tuple what each number is in `SETTING_PARTS`; a test checks the names.
- **Manual control** starts with the present position, so that a click on *Move the telescope* doesn't send it far away.
- **Camera tools.** A line below them says what a click on the image does. Only one can be on. Hiding them also switches them off, or the next click on the image would do something unseen.
- **Colours** are set in `GUI._set_styles`, for each widget also under the mouse and disabled. Buttons are flat, so leave
  a gap of 2 pixels between them. Section titles have the style `title.TLabel`.

## KStars

`KStarsServer` (`openpogs/kstars.py`) is a small INDI *server* with one mount, "OpenPOGS". It uses only the `System`'s
public functions, so it works with any mount and no INDI driver has to change. It is off unless started.

- **Requests.** For *Track satellite*, KStars sends the TLE (`SAT_TLE_TEXT`, with a name line), then a pass window
  (`SAT_PASS_WINDOW`), then `SAT_TRACKING_STAT`, each once the one before is answered with Ok. The window is always
  the next minute, so it is accepted but ignored, and `find_pass` finds the pass from the TLE.
- **Stars.** For *Goto*, KStars sends only `EQUATORIAL_EOD_COORD` (apparent coordinates of date), with no name. The menu
  has *Goto* for satellites, planets and the Moon too, and OpenPOGS can't tell them apart, so its answer says "a fixed
  position". It is refused while the `System` is busy, within 10° of the Sun when that is up, and below the horizon.
- **Only what works is defined.** KStars builds its menu from the properties a mount defines. `ON_COORD_SET` only has
  `TRACK`, so there is *Goto* but no Sync, and without `TELESCOPE_PARK` there is no Park.
- **Satellites that are up already.** The control loop slews to where the target is at its start time. With
  `auto_start` that time is set to when the mount can get there; otherwise it would arrive degrees behind.
- **Position.** The mount's angles are converted through the `Alignment` to RA/Dec of date. While tracking they come
  from `state_cache`, to add no traffic to the mount.
- **Opening KStars.** `open_kstars` starts KStars and has it connect, over D-Bus with `gdbus`, so only on Linux. KStars
  answers on D-Bus a few seconds before `/KStars/INDI` exists, so wait for that.
- **Location and time.** KStars sends `GEOGRAPHIC_COORD` and `TIME_UTC` when it connects, and `TIME_UTC` again whenever
  its clock is set, but not a location that is changed later, nor that its clock is paused or sped up. The location is
  used only if OpenPOGS has none or the operator asks for it. *Get from KStars* in Setup asks for the present one
  over D-Bus (`read_kstars_location`), and falls back to the one that was sent. The time is only compared: one second is up to a degree
  of a satellite's path, and KStars' clock can show any date.
- **Safety.** Listens on 127.0.0.1 by default; sets the target only, unless `auto_start`; refuses a new target while
  tracking; disconnects a client that doesn't read within 2 s, so that it can't hold up an abort.

## Alpaca

ASCOM Alpaca is ASCOM's network protocol: HTTP requests to `/api/v1/{device type}/{number}/{member}`, answered with
JSON. OpenPOGS is an Alpaca **client**; the servers belong to the hardware (devices with Alpaca built in, Windows
ASCOM drivers through ASCOM Remote, simulators). The identity is `'[device@]host[:port]'`: the device number or name
on the server (default 0) and the server (default port 11111), e.g. `'0@192.168.1.20:11111'`.

**Client.** `openpogs/hardware/alpaca_client.py` uses the standard library (`http.client`) and numpy. ASCOM's Python
library, `alpyca`, was considered but not used: one lock is held for every request of every device, image downloads
included and without a timeout, so a mount command from the control loop waits while a camera downloads an image
(measured: up to 17 ms on one computer, and about a third of a second for a 4 MB frame at 100 Mbit/s); it also returns
images as nested lists and needs five more packages. This client keeps one connection open per device (keep-alive,
Nagle's algorithm off), so a request costs one round trip (0.2–0.6 ms on the same computer). Errors come back as
`AlpacaError` with the Alpaca error number, or the HTTP status for refused requests. It also reads the management API
(`find_device()` finds a device by name) and finds servers on the network (`discover()`, UDP broadcast). Protocol
details that matter: PUT parameter names must have exactly the API's case (`Axis`, `Rate`), GET parameter names any
case; a refused request is HTTP 400 with a plain-text body, while a device error is HTTP 200 with `ErrorNumber` set.

**Mounts (`AlpacaMount`)** move with `MoveAxis`: `set_rate_alt_az(alt, azi)` sends `MoveAxis(1, alt)` and
`MoveAxis(0, azi)` in °/s. MoveAxis rates are absolute (tracking is suspended on an axis while it moves), so tracking
is switched off when connecting, and a parked mount is unparked.

- The mount must report `CanMoveAxis` for both axes and be in **alt-az mode**. Equatorial mounts are refused for now:
  the driver would have to turn RA/Dec into axis angles, taking the pier side into account.
- **Rate limits** come from `AxisRates`, a list of allowed ranges per axis. `rate_limit` is where the ranges stop
  being continuous from the slowest (ASCOM's simulator reports 0–6.67 and 10–20°/s, so 6.67°/s). A rate between
  ranges is moved to the nearest allowed one, or to 0.
- **Position**: `Altitude` and `Azimuth`, one request each, both moved on to the same moment with the commanded
  rates. Alpaca has no raw axis angles, so these come after the mount's own pointing model: they are the axis angles
  OpenPOGS' alignment expects only if the mount applies no model of its own (at most a sync).
- **Direction**: ASCOM leaves the direction of a positive `MoveAxis` rate undefined. `rate_signs` reverses an axis
  if needed; `tests/regression/alpaca_check.py --move` measures it.
- The mount's own goto (`move_to_alt_az(..., rate_control=False)`) uses `SlewToAltAzAsync`. Interface version 4
  devices are connected with `Connect()`, older ones by setting `Connected`. Communication errors raise
  AssertionError, as for the other mounts.

**Cameras (`AlpacaCamera`)** take one exposure after another: `StartExposure`, `ImageReady` checked every 5 ms after
the exposure time, then the image in **ImageBytes**, Alpaca's binary format (a 44-byte header, then the `[x][y]`
array, turned into rows here), or JSON from devices without it.

- **Timestamps** are mid-exposure: the start plus half of `LastExposureDuration`. The start is the camera's
  `LastExposureStartTime` if it has fractions of a second and agrees with this computer's clock to 2 s, otherwise the
  time `StartExposure` was sent. In a simulation, the `clock` attribute puts local times on the simulation clock.
- Centred region of interest (in binned pixels), binning that keeps the sensor area, gain, colour planes summed, raw
  Bayer images optionally binned 2×2 (`bayer_bin`), and a `frame_rate` cap. A camera that reports an error
  (`CameraState` 5) is retried, as is a failed request.

**Alpaca simulator server**, a test tool. `tests/alpaca_sim_server.py` stands in for Alpaca hardware, as the
SatTrack Mount Simulator does for INDI; it is not part of the `openpogs` package. It serves an OpenPOGS `Mount` as a
telescope (`ITelescopeV4`, alt-az, `MoveAxis`, `SlewToAltAzAsync`, RA/Dec of date) and cameras (`ICameraV4`) whose
exposures are drawn by a `SimCamera` for the exact exposure time on the simulation clock, with the management API,
discovery, and ImageBytes or JSON images. The tests run it in the same process; `python tests/alpaca_sim_server.py
[--tle FILE]` serves the simulated mount (telescope 0) and coarse and fine cameras (camera 0 and 1) on port 11111.
ASCOM's conformance checker ConformU 4.5.0 passes the telescope and the camera with no errors or warnings in its
conformance checks.

**Checked against ASCOM's Alpaca simulators** (v0.5.0, the cross-platform "OmniSim", on Linux without a display;
`tests/ascom_simulators.py` switches its telescope from German equatorial to alt-az): rates commanded at ±1°/s were
measured at ±0.998°/s on both axes, a position read or rate command (two requests each) takes about 2 ms, and its
camera gives about 33 frames per second at 10 ms exposures, each image 18 ms after the exposure. Its
`LastExposureStartTime` has whole seconds only, so the timestamps fall back to the time `StartExposure` was sent.

**Closed loop.** `closed_loop_sim.py --mount alpaca` tracks the simulated pass through `AlpacaMount` and the server's
telescope, and `--cameras alpaca` also takes both cameras' images over Alpaca. Over Alpaca, the loop reaches the fine
camera in 15–16 s with a final true error of 4.8″, against 17.9 s and 5.1″ with the simulated devices directly.

## Testing

Run all unit tests with `python -m unittest discover -s tests -t .` (about 1.5 minutes, no hardware needed). Most of
the time is the INDI tests, two of which wait out 10 s timeouts; the mount, camera and equivalence tests take about
5 s, and the Alpaca tests about 15 s. The SatTrack Mount Simulator tests run only with `INDI_SATTRACK_SIM` set (about
17 s more), and the tests against ASCOM's Alpaca simulators only with `ASCOM_ALPACA_SIMULATORS` set (about 6 s more).

**CI** (`.github/workflows/ci.yml`, GitHub Actions) runs on every pull request and push to `main`: `ruff check .` and
the unit tests on Python 3.14 with `requirements.txt`. Ruff checks only for bugs (pyflakes and syntax errors, see
`ruff.toml`), not style, so the code from pypogs and tetra3 isn't rewritten. CI checks out the full git history,
because the equivalence tests read the original pypogs code from it, and fails if the reference commit is missing
rather than letting them skip. INDI isn't installed on the CI machines, so the tests against INDI's own simulators
and the SatTrack Mount Simulator are skipped there; the fake INDI server tests run, and so do the Alpaca tests
(they use the Alpaca simulator server in `tests/`), except those against ASCOM's simulators.

| Test | What it checks |
|---|---|
| `tests/test_hardware_base.py` | The `Mount` and `Camera` base classes, with in-memory drivers |
| `tests/test_celestron.py` | The Celestron driver against a simulated NexStar hand controller (`tests/fake_nexstar.py`) |
| `tests/test_pypogs_equivalence.py` | **Old vs new**: each scenario runs through pypogs' original `hardware.py` (read from git at the fork's baseline commit) and the new drivers, against the same simulated hardware |
| `tests/regression/compare_open_loop.py` | **Old vs new, whole system**: open-loop tracking of simulated satellite passes (about 1.5 minutes, run by hand) |
| `tests/test_simulator.py` | The simulator: geometry, flux, motion blur (streak cases), noise, sky positions vs pypogs and astropy, the simulated mount and camera, and that pypogs' tracker reads the images with the right signs |
| `tests/test_indi.py` | The INDI client and drivers against a fake INDI server (`tests/fake_indi.py`), against INDI's own simulators when installed (`indiserver`, `indi_simulator_ccd` and `indi_simulator_telescope` on the `PATH`), and `IndiMount` against the SatTrack Mount Simulator when `INDI_SATTRACK_SIM` is set |
| `tests/test_alpaca.py` | The Alpaca client (ImageBytes, errors, keep-alive, management, discovery), `AlpacaMount` and `AlpacaCamera`, and the Alpaca simulator server (`tests/alpaca_sim_server.py`), run in the same process; against ASCOM's Alpaca simulators when `ASCOM_ALPACA_SIMULATORS` is set (see `tests/ascom_simulators.py`) |
| `tests/regression/alpaca_check.py` | Checks a real Alpaca mount (capabilities, `AxisRates`, command times, measured rates and directions with `--move`) or camera (frame rate and latency), run by hand |
| `tests/regression/closed_loop_sim.py` | **Closed loop, end to end**: a simulated pass from open loop to fine tracking with deliberate errors (about 1 minute, run by hand). `--mount indi` drives the mount through `IndiMount` and the fake INDI mount, `--mount indi-server` through indiserver and the SatTrack Mount Simulator, `--mount alpaca` through `AlpacaMount` and the Alpaca simulator server; `--cameras alpaca` takes the images over Alpaca too |

**`test_pypogs_equivalence.py`** compares everything observable. For the mount, that's every byte sent, the final
position and rates, and the result or exception of every call (connect, positions, rates, gotos, rate-controlled
slews, settings, limits, communication errors). For the camera, it uses a recording stand-in for PySpin
(`tests/fake_pyspin.py`) and compares every command that changes the camera, the camera's final settings, results,
exceptions and the delivered images. Pure reads are not compared, because the two versions read some values a
different number of times, with no effect on the camera. Planted changes (rate rounding, slew gain, readout
centring, flip/rotation order) all make it fail.

**`compare_open_loop.py`** runs `System` with the control loop in open-loop mode, tracking a made-up ISS-like orbit
from Athens with the simulated Celestron, for two passes: a moderate one (58°, 1.6°/s) and one near the zenith
(76°, 4.1°/s) where the 4°/s limit clips the azimuth rate. Each pass is tracked by the original code twice and by the
current code once. The control loop runs on the real clock, so runs never match exactly; the difference between the
two original runs is the normal variation, and the current code must stay within it (commanded rates, RMS and
maximum pointing error, control modes). Making the Celestron rates 1% too fast makes it fail.

Not covered by the tests: real hardware (see [EXPERIMENTS.md](EXPERIMENTS.md) for the field tests), and comparing
the closed-loop modes old vs new (the original pypogs has no simulated camera driver, so `closed_loop_sim.py` only
runs the current code).

## Not merged from ESA

ESA's repository has unmerged work, kept in this repository as two branches. Useful parts can be taken from them
deliberately.

- `pypogs/hw_ascom`: hardware split into separate files, native ZWO ASI camera support (`zwoasi`), an iOptron AZ
  Mount Pro driver, frame-rate measurement and a newer tetra3. Despite its name it contains no ASCOM code.
- `pypogs/tetra3_update`: a `System.tetra3_parameters` property to set the plate-solving parameters (by default
  the star camera's field of view from its plate scale, with a 10% maximum error).
