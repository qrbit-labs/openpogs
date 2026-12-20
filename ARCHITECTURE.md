# OpenPOGS architecture

This describes the code inherited from ESA's pypogs (the `master` branch at commit `a0340bf`, March 2022) and the
work on it since: the baseline, the hardware abstraction layer, the simulator, INDI support and the INDI mount
simulator. [CHANGELOG.md](CHANGELOG.md) lists every change from pypogs, including what may need changing in existing
scripts. [EXPERIMENTS.md](EXPERIMENTS.md) reports the results on the simulator and the latest field test.

## Repository layout

| Path | Lines | What it is |
|---|---|---|
| `pypogs/system.py` | ~1,900 | `System` (the top-level object), `Alignment` (location and mount orientation), `Target` (TLE or RA/Dec target) |
| `pypogs/tracking.py` | ~3,200 | `ControlLoopThread` (the closed-loop controller), `TrackingThread` (one per camera), `SpotTracker` (finds and follows the spot in images) |
| `pypogs/hardware/` | ~3,600 | Device interfaces and drivers, see [Hardware abstraction layer](#hardware-abstraction-layer) |
| `pypogs/sim/` | ~400 | Sky and camera simulation, see [Simulator](#simulator) |
| `pypogs/gui.py` | ~1,800 | The Tkinter GUI (`GUI` and its frames) |
| `tetra3/` | ~1,350 | ESA's tetra3 plate solver and star database, included directly (pinned version, patched for current numpy/scipy) |
| `examples/` | | `run_pypogsGUI.py` (start the GUI), `setupCLI_runGUI.py` (configure hardware in code, then start the GUI), `sim_pass.py` (track a simulated pass in the GUI), `satellite_pass.py` (the same with a real satellite's next pass), `indi_GUI.py` (start the GUI with INDI devices) |
| `docs/` | | Sphinx documentation: installation, supported hardware and API reference; the GUI and optics guides are pypogs' own, linked from the README. `docs/media/` holds the README's images |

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

## Supported hardware today

| Device | `model` | Hardware | Requires |
|---|---|---|---|
| Camera | `ptgrey` | FLIR / Point Grey machine-vision cameras (tested: Blackfly S BFS-U3-31S4M) | Spinnaker SDK + PySpin (proprietary, installed by the user) |
| Mount | `celestron` | Celestron, Orion, SkyWatcher via the NexStar serial protocol (tested: Celestron CPC800) | pyserial |
| Receiver | `ni_daq` | National Instruments DAQ cards (tested: USB-6211) | NI-DAQmx + nidaqmx (proprietary, installed by the user) |
| Camera | `indi` | Any INDI CCD driver (so far measured with INDI's CCD simulator, see [INDI](#indi)) | indiserver and the device's INDI driver |
| Mount | `indi` | INDI mount drivers with signed axis rates through `TELESCOPE_TRACK_RATE` (see [INDI](#indi)) | indiserver and the device's INDI driver |
| Mount, Camera | `sim` | Simulated mount and cameras (see [Simulator](#simulator)) | Nothing extra |

The `ptgrey`, `celestron` and `ni_daq` hardware was tested by ESA with pypogs. OpenPOGS has been tested on real
hardware through INDI (a Celestron CPC 800 and ZWO cameras, see [EXPERIMENTS.md](EXPERIMENTS.md)), not yet through
these native drivers.

In pypogs each class selected the model with `if self._model == ...` branches inside its methods. In OpenPOGS
each model is a separate driver class (see below).

## What the rest of the code uses from the devices

This is the de facto interface that a backend (such as INDI, or Alpaca in the future) must provide. It was found by
searching `system.py`, `tracking.py` and `gui.py` for every use of a device.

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

## Hardware abstraction layer

OpenPOGS splits pypogs' `hardware.py` into a package, so that each device can use a different backend (native
driver, INDI, Alpaca) without the tracking code knowing which.

| File | Contents |
|---|---|
| `pypogs/hardware/base.py` | `Mount` and `Camera`: the interfaces, plus everything that doesn't depend on the hardware |
| `pypogs/hardware/celestron.py` | `CelestronMount`, model `celestron` (NexStar serial protocol) |
| `pypogs/hardware/ptgrey.py` | `PtGreyCamera`, model `ptgrey` (Spinnaker/PySpin) |
| `pypogs/hardware/receiver.py` | `Receiver`, unchanged from pypogs (optional photodetector, not part of this work) |
| `pypogs/hardware/simulated.py` | `SimMount` and `SimCamera`, model `sim` (see [Simulator](#simulator)) |
| `pypogs/hardware/indi.py`, `indi_client.py` | `IndiCamera` and `IndiMount`, model `indi`, and a small INDI client (see [INDI](#indi)) |
| `tests/` | Unit tests and comparisons with the original pypogs code, see [Testing](#testing) |

**Creating devices is unchanged.** `Mount(model='celestron', identity=...)` returns a `CelestronMount`, so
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

### Decisions

- **Rates are the mount interface.** The control loop only ever sends per-axis angular rates in degrees/second
  (`set_rate_alt_az`). Every mount backend must support continuous variable rates; position gotos are optional.
- **Rate limits.** A driver reports the fastest rate its protocol or hardware allows as `rate_limit` (Celestron:
  65535/4 arcsec/s ≈ 4.55°/s, the 16-bit limit). `max_rate`, which the control loop clips to, defaults to
  4°/s or `rate_limit` if lower, and can't be set above `rate_limit`. Rates above the 16-bit limit are clamped by
  the Celestron driver instead of wrapping around.
- **Two gimbal axes, any mount type.** The interface is two axes called altitude and azimuth. pypogs' alignment
  estimates the orientation of the mount frame from star observations, so an equatorial mount can be described as
  a tilted alt-az gimbal (declination axis as "altitude", hour-angle axis as "azimuth"). This still has to be
  checked in practice (see open questions).
- **Image timestamps** are timezone-aware UTC `datetime`s. The aim is the middle of the exposure; each driver
  documents what it actually gives. The Point Grey driver still gives the arrival time of the image (as in pypogs).
- **Mount communication** errors still raise `AssertionError`, because `System`'s alignment routine catches that.

### Changes in behaviour

Everything else behaves as in pypogs (see [Testing](#testing)). These changes are deliberate, and each is tested in
`TestIntendedDifferences` (`tests/test_pypogs_equivalence.py`), except the Celestron serial lock, which has no test
yet:

- `set_rate_alt_az` checked the azimuth rate against the altitude limit; each axis is now checked against its own.
- `Mount(..., auto_init=False)` was ignored; it's now respected.
- `azi_limit = None` failed with AssertionError; it now clears the limits (as `alt_limit = None` already did).
- `max_rate` could be set above the Celestron's 16-bit limit, and faster rates then wrapped around (4.6°/s became
  about 0.05°/s). `max_rate` can no longer exceed `rate_limit`.
- When the mount stopped answering, `get_alt_az()` failed with TypeError (which the alignment routine doesn't catch)
  and `is_moving` returned True, so waiting for a move ran into its 120 s timeout. Both now raise AssertionError.
- Celestron serial exchanges are serialised with a lock, so commands from the control loop and the GUI can't
  interleave on the serial line.
- An unknown or missing model raises ValueError (was AssertionError, or an empty unusable device for no model).
- Image timestamps are timezone-aware UTC (were naive UTC).
- The GUI lists the mount's `zero_altitude` setting last instead of first.

### Open questions (for Alpaca and field testing)

INDI support answered these for INDI (see [INDI](#indi)): `IndiMount` takes positions from `MOUNT_AXES`,
`HORIZONTAL_COORD` or `EQUATORIAL_EOD_COORD`, `IndiCamera` timestamps are `DATE-OBS` plus half the exposure, and the
rate limit comes from the `TELESCOPE_TRACK_RATE` limits. Still open:

- **What Alpaca reports as position.** pypogs wants the gimbal's own axis angles and does its own alignment.
  Alpaca reports alt/az or RA/Dec computed with the mount's own model. For an alt-az mount without a pointing model
  these are close to the axis angles; for equatorial mounts the driver will have to convert RA/Dec to hour
  angle/Dec.
- **Equatorial mounts**: check pypogs' alignment maths with a tilted (equatorial) mount frame, in simulation first.
- **Timestamps**: check what Alpaca cameras give; a camera with hardware timestamps (or a known exposure start)
  should report mid-exposure.
- **Rate limits for Alpaca**: Alpaca reports `AxisRates`.

## Simulator

OpenPOGS adds a simulator so that closed-loop satellite tracking can be tested without hardware or a clear night.

| File | Contents |
|---|---|
| `pypogs/sim/render.py` | Draws an exposure of moving point sources: Gaussian PSF, **motion blur** (each source is drawn along its path during the exposure), sky background, shot and read noise, digitisation. numpy/scipy only. |
| `pypogs/sim/sky.py` | Satellite positions from a TLE (Skyfield, matches pypogs' target to 0.05″) and star positions from a catalogue (tetra3's database by default, or random stars). |
| `pypogs/sim/clock.py` | The simulation clock: real speed, settable start time, and a patch so pypogs (astropy `Time.now`) uses it too. |
| `pypogs/hardware/simulated.py` | The pypogs drivers: `SimMount` and `SimCamera` (model `sim`), and `attach(system)`. |

`pypogs/sim/` doesn't import the rest of pypogs, so it can become a separate `openpogs-sim` package.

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

### What the simulator showed

`tests/regression/closed_loop_sim.py` tracks a 58° pass with a misaligned mount (180″, −360″), the satellite 0.2 s
ahead of its TLE and the fine camera 25″ off the mount axis. The control loop runs on the real clock, so the times
vary a little from run to run:

| Time | Mode | True fine-camera error |
|---|---|---|
| 0 s | OL (open loop) | ~730″ (the deliberate errors) |
| ~7.6–8 s | CCL (coarse camera) | down to ~60″ |
| ~17.3–17.9 s | FCL (fine camera) | median 7″, final 5″ |

On the coarse camera the stars streak (about 8 px: 1.6°/s in azimuth is 0.85°/s on the sky at 58°) while the satellite stays round, which is what lets
pypogs' shape filter pick it out. With pypogs' default gains, fine tracking lags by 5–8″ near culmination, where
the azimuth rate changes fastest; the integral term (10 s time constant) follows slowly. This is a candidate for
tuning before field tests.

## INDI

INDI devices use model `indi`, with identity `'Device name'` or `'Device name@host:port'` and default server
`localhost:7624`. Start the server first, e.g. `indiserver indi_asi_ccd`.

**Client.** `pypogs/hardware/indi_client.py` is a small thread-based INDI client using only the standard library.
`indipyclient` (MIT) was considered: it is asyncio-based, and its thread interface copies a snapshot of *all*
properties into a queue on every event, which is too heavy at camera frame rates; `pyINDI` is not on PyPI. The
client handles quirks seen with real drivers: properties that stay Busy while an activity runs (tracking), duplicate
and stale updates (an optional settle time), refusals sent only as a message, and timestamps with one-second
resolution (each update is also stamped with its arrival time).

**Cameras (`IndiCamera`)** work with any INDI CCD driver (ZWO `indi_asi_ccd`, QHY `indi_qhy_ccd`, …):

- FITS images over the `CCD1` BLOB; rows put top-down; colour planes summed; raw Bayer images passed on as they are
  or binned 2×2 (`bayer_bin`).
- **Timestamps** are mid-exposure: `DATE-OBS` (exposure start, set by the driver) plus half of `EXPTIME`.
- **Fast exposure** (`CCD_FAST_TOGGLE`, offered by ZWO and the CCD simulator): the driver exposes back to back.
  Otherwise, or with a `frame_rate` cap, each exposure starts when the previous image arrives. INDI's CCD base
  class refuses fast exposure after the first frame when the exposure is shorter than the upload time ("Rapid
  exposure not possible since upload time is 0.18 seconds while exposure time is 0.01 seconds", ASI662MC); the
  camera then switches to single exposures, and tries fast exposure again only for exposures longer than the
  image latency.
- **Stalled exposures.** In the field test of 2026-12-08 the ASI662MC once never answered an exposure (no image, no
  error); with single exposures the next one is only asked for when an image arrives, so the camera stopped for
  good. A monitor thread per acquisition run now asks again when no image arrives within the exposure time plus
  `stall_timeout` (3 s), counting it in `stalled_exposures`; after `max_stall_restarts` (5) in a row it logs an
  error and stops the camera, so the GUI shows it as not running.
- **16-bit capture.** ZWO drivers keep the capture format (`CCD_CAPTURE_FORMAT`) between runs; an 8-bit format left
  by another program made the spot trackers, whose thresholds are absolute, miss everything. On connect the camera
  selects the driver's 16-bit format (raw or mono first, e.g. `ASI_IMG_RAW16`), otherwise `INDI_MONO`, and logs
  the format.
- Centred region of interest (`CCD_FRAME`), binning that keeps the sensor area, gain (`CCD_GAIN` or ZWO's
  `CCD_CONTROLS`).

Measured with INDI 2.2.5's CCD simulator on Laptop 1 (`tests/regression/indi_camera_rates.py`, fast mode, 100 ms
polling period):

| Readout | Exposure | Frames/s | Image arrives after the exposure ends (median) |
|---|---|---|---|
| 320×240 | 50 ms | 19.5 | 17 ms |
| 640×480 | 50 ms | 19.5 | 33 ms |
| 1280×1024 | 10 ms | 1.5 | 152 ms (the simulator draws catalogue stars slowly) |

The simulator's own limits: its fast mode stalls at its 10 ms minimum exposure, and its `POLLING_PERIOD` (default
1 s) delays single exposures.

**ZWO ASI662MC** (USB 3, `indi_asi_ccd` 2.7, ZWO SDK 1.41, INDI 2.2.5, 16-bit raw, 2026-12-07). Fast exposure is
refused for exposures under 0.18 s, so these are single exposures. ZWO's single-snap overhead dominates: raising the
USB bandwidth from 40 to 95 % and HighSpeedMode changed little (full frame 4.1 → 4.3 frames/s at 1 ms).

| Readout | 1 ms | 10 ms | 50 ms | 300 ms | Latency (median) |
|---|---|---|---|---|---|
| 1920×1080 | 4.1 | 4.3 | 3.7 | 2.0 frames/s | 220-233 ms |
| 1024×768 | 4.7 | 4.7 | 4.0 | 2.1 | 200-210 ms |
| 640×480 | 5.1 | 5.0 | 4.2 | 2.1 | 190-195 ms |
| 320×240 | 5.3 | 5.2 | 4.3 | 2.1 | 182-187 ms |

Faster frames from ZWO cameras would need INDI's video streaming (`CCD_VIDEO_STREAM`) instead of exposures. Other
cameras can be measured with:

    indiserver indi_asi_ccd &
    python tests/regression/indi_camera_rates.py "ZWO CCD ASI662MC" --exposures 1,10,50

**Mounts (`IndiMount`).** INDI's standard mount interface can't do what pypogs needs, which is continuous, signed
rate control of each axis:

- Custom track rates (`TELESCOPE_TRACK_RATE`) are RA/Dec *sky* rates, and INDI's base class refuses to reverse a
  rate while tracking ("Cannot reverse tracking while tracking is engaged"). pypogs' controller reverses rates all
  the time.
- `indi_celestron_gps` has no custom rates at all. `indi_celestron_aux` has a custom tracking mode and its own
  axis controls, but no simulation mode, so it has to be tried on a real mount.
- The telescope simulator in alt-az mode moves only the azimuth axis with custom rates (at ~0.92× the RA rate),
  and ignores negative rates. In equatorial mode its two axes follow `TRACK_RATE_RA`/`TRACK_RATE_DE`, but at most
  about 3°/s. So the INDI telescope simulator can't stand in for a pypogs mount; `SimMount` does that.

`IndiMount` is therefore for drivers whose `TELESCOPE_TRACK_RATE` sets **axis rates** in ″/s, signed:
`TRACK_RATE_RA` for azimuth (primary axis), `TRACK_RATE_DE` for altitude (secondary). That is how the modified
Celestron driver works. When the driver refuses a reversal, tracking is switched off, the rate set,
tracking switched on and the rate sent again (one reversal takes a few ms locally). Positions come from
`MOUNT_AXES`, `HORIZONTAL_COORD` or `EQUATORIAL_EOD_COORD` (converted with the driver's location), and are
extrapolated with the commanded rates between the driver's updates, which may come only once a second. The rate
limit comes from the `TELESCOPE_TRACK_RATE` limits (16384″/s ≈ 4.55°/s).

**Slews are paced.** pypogs' rate-controlled slew (`move_to_alt_az`, used by the GUI, *Start Tracking* and the star
alignment) sends a new rate as soon as the previous one returns. With the native Celestron driver each pass waited
for the serial answer; with `IndiMount` a rate command returns in about a millisecond and the position is
extrapolated locally, so a 5° slew of the modified Celestron driver in simulation sent about 90,000 rate commands,
each of which the driver passes on to the hand controller at 9600 baud. `Mount.slew_update_period` sets the time
between rate commands in a slew: 0 (as in pypogs) for the native drivers, 0.2 s (5 Hz, as the tracking loop) for
`IndiMount`, which brought the same slew down to about 90 commands.

`closed_loop_sim.py --mount indi` runs the closed-loop pass with pypogs driving the fake axis-rate INDI mount through
`IndiMount` (positions reported every 0.5 s, reversals refused while tracking). It performs like `SimMount` (one run
each; times vary a little between runs):

| Mount | Coarse camera from | Fine camera from | Final true error |
|---|---|---|---|
| `SimMount` | 8.0 s | 17.9 s | 5.1″ |
| `IndiMount` + fake INDI mount | 8.0 s | 17.4 s | 4.8″ |
| `IndiMount` + indiserver + SatTrack Mount Simulator | 7.6 s | 17.1 s | 4.8″ |
| the same, 2°/s² acceleration and 50 ms command delay | 10.0 s | 19.9 s | 6.0″ |

### INDI mount simulator

The **SatTrack Mount Simulator** is a C++ INDI driver (`indi_sattrack_simulator`, kept in the private repository
[qrbit-labs/indi-sattrack-simulator](https://github.com/qrbit-labs/indi-sattrack-simulator)) that simulates an
alt-az mount with the interface `IndiMount` expects: signed axis rates through `TELESCOPE_TRACK_RATE` in custom
tracking mode, positions in `HORIZONTAL_COORD` every second. It is built on INDI's `INDI::Telescope` base class,
like the modified Celestron driver will be, so pypogs is tested against INDI's own behaviour (refusing reversals
while tracking, property states) through a real `indiserver`. Its `SIM_SETTINGS` add an acceleration limit, a delay
before rate commands take effect, the 0.25″/s rate step of the NexStar protocol and a misalignment; `SIM_TRUTH`
gives its exact motion, which `tests/sattrack_sim.py` reads to check pypogs' positions and to draw the simulated
camera images. INDI's CCD simulator can follow it (its `ACTIVE_TELESCOPE`), drawing stars where it really points.

Build it (needs `libindi-dev libnova-dev cmake`; tested with INDI 2.2.5 from the INDI PPA) and point openpogs at it.
The installation guide's *Trying INDI without hardware* walks through the whole setup.

    cmake -B build && cmake --build build      # in indi-sattrack-simulator
    export INDI_SATTRACK_SIM=$PWD/build/indi_sattrack_simulator
    python -m unittest tests.test_indi.TestSatTrackSimulator     # in openpogs
    python tests/regression/closed_loop_sim.py --mount indi-server [--acceleration 2 --rate-delay 50]

What it found in `IndiMount` and the INDI client (fixed):

- **40 ms per command.** indiserver sends its answers in several small writes without `TCP_NODELAY`; with the
  client's delayed TCP acknowledgements, each answer waited 40 ms. A rate command took 42 ms and a reversal 130 ms.
  The client now acknowledges at once (`TCP_QUICKACK`, Linux): 1.1 ms per rate command, 3.3 ms per reversal. Camera
  images were not affected (same latency with and without).
- **Position during a reversal.** While tracking is switched off to reverse a rate, the mount stops; the position
  extrapolation now knows this. With reversals every 0.5 s at 1°/s, the worst position error went from 450″ to 7″
  (it lasted until the next position report).

With acceleration limited to 2°/s², the open-loop error briefly reaches about 1400″ at the start, while the mount
speeds up from standstill to the satellite's 1.6°/s; the cameras still find the satellite.

## Testing

Run all unit tests with `python -m unittest discover -s tests -t .` (about 1.5 minutes, no hardware needed). Most of
the time is the INDI tests, two of which wait out 10 s timeouts; the mount, camera and equivalence tests take about
5 s. The SatTrack Mount Simulator tests run only with `INDI_SATTRACK_SIM` set (about 17 s more).

**CI** (`.github/workflows/ci.yml`, GitHub Actions) runs on every pull request and push to `main`: `ruff check .` and
the unit tests on Python 3.14 with `requirements.txt`. Ruff checks only for bugs (pyflakes and syntax errors, see
`ruff.toml`), not style, so the code from pypogs and tetra3 isn't rewritten. CI checks out the full git history,
because the equivalence tests read the original pypogs code from it, and fails if the reference commit is missing
rather than letting them skip. INDI isn't installed on the CI machines, so the tests against INDI's own simulators
and the SatTrack Mount Simulator are skipped there; the fake INDI server tests run.

| Test | What it checks |
|---|---|
| `tests/test_hardware_base.py` | The `Mount` and `Camera` base classes, with in-memory drivers |
| `tests/test_celestron.py` | The Celestron driver against a simulated NexStar hand controller (`tests/fake_nexstar.py`) |
| `tests/test_pypogs_equivalence.py` | **Old vs new**: each scenario runs through pypogs' original `hardware.py` (read from git at the fork's baseline commit) and the new drivers, against the same simulated hardware |
| `tests/regression/compare_open_loop.py` | **Old vs new, whole system**: open-loop tracking of simulated satellite passes (about 1.5 minutes, run by hand) |
| `tests/test_simulator.py` | The simulator: geometry, flux, motion blur (streak cases), noise, sky positions vs pypogs and astropy, the simulated mount and camera, and that pypogs' tracker reads the images with the right signs |
| `tests/test_indi.py` | The INDI client and drivers against a fake INDI server (`tests/fake_indi.py`), against INDI's own simulators when installed (`indiserver`, `indi_simulator_ccd` and `indi_simulator_telescope` on the `PATH`), and `IndiMount` against the SatTrack Mount Simulator when `INDI_SATTRACK_SIM` is set |
| `tests/regression/closed_loop_sim.py` | **Closed loop, end to end**: a simulated pass from open loop to fine tracking with deliberate errors (about 1 minute, run by hand). `--mount indi` drives the mount through `IndiMount` and the fake INDI mount, `--mount indi-server` through indiserver and the SatTrack Mount Simulator |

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

## Baseline changes

- tetra3 is included directly instead of as a git submodule.
- tetra3 is patched for numpy ≥ 1.24 and current scipy (`np.int` → `int`, `scipy.ndimage.filters` →
  `scipy.ndimage`).
- Two warnings fixed (a docstring escape sequence, and astropy's deprecated `in_units`).
- Dependency pins relaxed to minimum versions; tested on Python 3.14 (see `requirements.txt`).

## Not merged from ESA

ESA's repository has unmerged work, kept in this repository as two branches. Useful parts can be taken from them
deliberately.

- `pypogs/hw_ascom`: hardware split into separate files, native ZWO ASI camera support (`zwoasi`), an iOptron AZ
  Mount Pro driver, frame-rate measurement and a newer tetra3. Despite its name it contains no ASCOM code.
- `pypogs/tetra3_update`: a `System.tetra3_parameters` property to set the plate-solving parameters (by default
  the star camera's field of view from its plate scale, with a 10% maximum error).
