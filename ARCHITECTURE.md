# OpenPOGS architecture (baseline)

This describes the code inherited from ESA's pypogs (the `main` branch, released March 2022), with the baseline
work of KAN-13 and the hardware abstraction layer of KAN-14.

## Repository layout

| Path | Lines | What it is |
|---|---|---|
| `pypogs/system.py` | ~1,900 | `System` (the top-level object), `Alignment` (location and mount orientation), `Target` (TLE or RA/Dec target) |
| `pypogs/tracking.py` | ~3,200 | `ControlLoopThread` (the closed-loop controller), `TrackingThread` (one per camera), `SpotTracker` (finds and follows the spot in images) |
| `pypogs/hardware/` | ~2,100 | Device interfaces and drivers, see [Hardware abstraction layer](#hardware-abstraction-layer) |
| `pypogs/gui.py` | ~1,800 | The Tkinter GUI (`GUI` and its frames) |
| `tetra3/` | ~1,350 | ESA's tetra3 plate solver and star database, included directly (pinned version, patched for current numpy/scipy) |
| `examples/` | | `run_pypogsGUI.py` (start the GUI), `setupCLI_runGUI.py` (configure hardware in code, then start the GUI) |
| `docs/` | | Sphinx documentation from pypogs (installation, optics build, GUI guide, API) |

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

In pypogs each class selected the model with `if self._model == ...` branches inside its methods. Since KAN-14
each model is a separate driver class (see below).

## What the rest of the code uses from the devices

This is the de facto interface that a new backend (INDI, Alpaca) must provide. It was found by searching
`system.py`, `tracking.py` and `gui.py` for every use of a device.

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

KAN-14 split `hardware.py` into a package, so that each device can use a different backend (native driver, INDI,
Alpaca) without the tracking code knowing which.

| File | Contents |
|---|---|
| `pypogs/hardware/base.py` | `Mount` and `Camera`: the interfaces, plus everything that doesn't depend on the hardware |
| `pypogs/hardware/celestron.py` | `CelestronMount`, model `celestron` (NexStar serial protocol) |
| `pypogs/hardware/ptgrey.py` | `PtGreyCamera`, model `ptgrey` (Spinnaker/PySpin) |
| `pypogs/hardware/receiver.py` | `Receiver`, unchanged from pypogs (optional photodetector, not part of this work) |
| `tests/` | Unit tests (`python -m unittest discover -s tests -t .`), including a simulated NexStar hand controller |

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

### Fixes made while moving the code

- `set_rate_alt_az` checked the azimuth rate against the altitude limit; each axis is now checked against its own.
- `Mount(..., auto_init=False)` was ignored; it's now respected.
- Celestron serial exchanges are now serialised with a lock, so commands from the control loop and the GUI can't
  interleave on the serial line.

The Celestron driver was checked against the original code with the simulated hand controller: the same sequence of
calls (connect, read position, rates, stop, zero offset, goto, disconnect) sends identical bytes.

### Open questions (for KAN-15, KAN-16 and field testing)

- **What INDI and Alpaca report as position.** pypogs wants the gimbal's own axis angles and does its own
  alignment. Alpaca and INDI report alt/az or RA/Dec computed with the mount's own model. For an alt-az mount
  without a pointing model these are close to the axis angles; for equatorial mounts the driver will have to
  convert RA/Dec to hour angle/Dec.
- **Equatorial mounts**: check pypogs' alignment maths with a tilted (equatorial) mount frame, in simulation first.
- **Timestamps**: a camera with hardware timestamps (or a known exposure start) should report mid-exposure; check
  what INDI and Alpaca give.
- **Rate limits for INDI/Alpaca**: Alpaca reports `AxisRates`; INDI has no standard property, so it may need to be
  set per mount.

## Baseline changes (KAN-13)

- tetra3 is included directly instead of as a git submodule.
- tetra3 is patched for numpy ≥ 1.24 and current scipy (`np.int` → `int`, `scipy.ndimage.filters` →
  `scipy.ndimage`).
- Two warnings fixed (a docstring escape sequence, and astropy's deprecated `in_units`).
- Dependency pins relaxed to minimum versions; tested on Python 3.14 (see `requirements.txt`).

## Not merged from ESA

ESA's repository has unmerged work, kept in this repository as the branch `pypogs/hw_ascom`: hardware split into
separate files, native ZWO ASI camera support (`zwoasi`), an iOptron AZ Mount Pro driver, frame-rate measurement
and a newer tetra3. Despite its name it contains no ASCOM code. Useful parts can be taken from it deliberately.
