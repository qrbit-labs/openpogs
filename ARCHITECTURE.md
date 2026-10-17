# OpenPOGS architecture (baseline)

This describes the code as inherited from ESA's pypogs (the `main` branch, released March 2022), after the
baseline work in KAN-13. It is the starting point for the hardware abstraction layer (KAN-14).

## Repository layout

| Path | Lines | What it is |
|---|---|---|
| `pypogs/system.py` | ~1,900 | `System` (the top-level object), `Alignment` (location and mount orientation), `Target` (TLE or RA/Dec target) |
| `pypogs/tracking.py` | ~3,200 | `ControlLoopThread` (the closed-loop controller), `TrackingThread` (one per camera), `SpotTracker` (finds and follows the spot in images) |
| `pypogs/hardware.py` | ~2,400 | `Camera`, `Mount`, `Receiver`: one class per device type, with every supported model inside it |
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

Each class selects the model with `if self._model == ...` branches inside its methods. There is no common
interface yet: adding a model means editing the class.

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
