# Closed-loop satellite tracking with an 8-inch commercial telescope: first results of OpenPOGS

*Nikolaos Karampitsos, QRBIT. December 2026. Results of OpenPOGS before its first release (0.1.0).*

## Abstract

OpenPOGS is a fork of ESA's pypogs [1], the software of a portable optical ground station. It interfaces with
hardware through open protocols (INDI), adds a satellite and star-field simulator, and modernises the code with test
coverage. We report its verification on the simulator and in one field test with an off-the-shelf setup: an 8-inch
Celestron CPC 800 alt-azimuth telescope and two ZWO cameras, all driven through INDI. On the simulator, the control
loop goes from deliberate 12′ errors to fine tracking within about 15 s, with a 5″ final true error. On the sky, an
SL-14 rocket body (NORAD 20262) went from open loop through the coarse camera to the fine camera and stayed in fine
closed loop for 464 s without a break, with a settled error of 3.8″ RMS (median 3.0″, 95 % within 6.8″), or 16.3″
RMS including three jumps at culmination.

## 1. Introduction

pypogs [1] showed that an unmodified commercial telescope can track satellites closely enough for space-to-ground
optical links. It acquires a satellite in open loop from its TLE, then closes the loop on a wide-field coarse camera
(CCL) and a narrow-field fine camera (FCL). The control loop sends angular rates to the mount at about 5 Hz. pypogs
supported one mount protocol and one camera family, and had no way to test the control loop without hardware.

Closed-loop tracking with commodity hardware lets teams rehearse optical space-to-ground links, and brings
narrow-field observation of satellites and debris, for space surveillance and tracking (SST) and space domain
awareness (SDA), within reach of small observatories and citizen scientists. OpenPOGS keeps pypogs' tracking and
adds three things: interfaces to hardware through open protocols, starting with INDI; a simulator of the mount,
cameras and sky; and a modernised code base with tests, including tests that compare the new code with the original.
This note reports the simulator baseline and the latest field test, on 2026-12-16.

## 2. Setup

| | |
|---|---|
| Mount | Celestron CPC Deluxe 800 HD, alt-azimuth, 203 mm SCT with f/6.3 reducer (1280 mm), NexStar+ hand controller |
| INDI drivers | Mount: `indi_celestron_gps`, modified to accept signed custom rates on both axes (proposed to INDI in [indilib/indi#2591](https://github.com/indilib/indi/pull/2591)). Cameras: INDI's ZWO driver `indi_asi_ccd` |
| Fine camera | ZWO ASI662MC at the telescope's focus, 2×2 binned: 0.93″/px, 15′ × 8′ field |
| Coarse camera | ZWO ASI120MM Mini on a 40 mm f/4 guide scope: 4.95″/px, 1.8° × 1.3° field |
| Software | OpenPOGS (`main`, December 2026) and INDI 2.2 on a Linux laptop; control loop at 5 Hz, fine-loop gain 2.0 |
| Site | Suburban site near Athens, Greece |

The field runs used OpenPOGS' `System` and GUI through a small field script, not part of this release. Besides the
hardware settings, the script adds two things OpenPOGS doesn't have yet. The first is a two-object pointing model:
the hand controller's alt/az after its own alignment was off by about 2°, so the model was fitted on two objects
(Saturn and Vega on 2026-12-16, with residuals of 2.7′ and 1.7′). The second is the camera rotations and the coarse
camera's goal (where the fine camera points in the coarse image), measured on a bright star. Star alignment by plate
solving was not used, because pypogs' tetra3 database doesn't cover a 1.8° field.

## 3. Method

**Modes.** Each pass starts in open loop (OL) from a recent TLE (CelesTrak). The loop switches to coarse closed loop
(CCL) when the coarse camera tracks the satellite, and to fine closed loop (FCL) when the fine camera does.

**Error metric.** In FCL, the tracking error is the satellite's offset from the fine camera's goal, as measured by the
fine camera at each control step. It is logged in altitude and azimuth; azimuth is multiplied by cos(altitude) to
give the angle on the sky. *Settled* leaves out the first 5 s of FCL, while the loop pulls the satellite in from
the coarse camera's accuracy. This is the residual seen by the camera the loop closes on, not an independent
measurement of where the telescope points. It includes the centroid noise of the spot (a few arcseconds for faint
targets). The arcsecond values scale with the fine plate scale, computed from the focal length and pixel size. A
calibration on a star gave a 23 % larger scale. It was not adopted, but if it is right, the errors here are 23 %
too small.

**Simulator.** `tests/regression/closed_loop_sim.py` tracks a simulated 58° pass in real time with three deliberate
errors: the mount misaligned by (180″, −360″), the satellite 0.2 s ahead of its TLE, and the fine camera 25″ off the
mount axis. The simulator knows the true pointing, so it reports the true error, not only what the cameras see.

## 4. Results

### 4.1 Simulator

| Mode | Starts at | True fine-camera error |
|---|---|---|
| OL | 0 s | ~730″ (the deliberate errors) |
| CCL | 6–8 s | down to ~60″ |
| FCL | 15–18 s | median 7″, last 5 s 5″ |

Times vary a little between runs because the loop runs on the real clock. The same pass runs with the mount driven
through INDI, against a fake INDI mount or through indiserver against a C++ INDI mount simulator. With pypogs'
default gains, fine tracking lags by 5–8″ near culmination, where the azimuth rate changes fastest.

### 4.2 Field test (2026-12-16)

The target was an SL-14 rocket body (NORAD 20262) on a pass peaking at 47°, with an azimuth rate up to 0.2°/s. The
fine loop ran with its proportional gain raised from pypogs' 1.0 to 2.0. The coarse camera found the satellite in
open loop and handed it to the fine camera after 8.6 s of coarse closed loop. The fine loop then held it for 464 s
without a break, until the end of the pass.

| Fine closed loop, settled | RMS on sky | Median | 95 % within |
|---|---|---|---|
| Without the culmination jumps | 3.8″ | 3.0″ | 6.8″ |
| All | 16.3″ | 3.0″ | 7.2″ |

From the second 30-s window on, away from culmination, the RMS was 3.0–5.0″. Near culmination, at 19:40 local time,
the commanded altitude rate crossed zero and changed sign five times in 8 s. At each reversal the mount stopped for
about 0.3 s while the driver turned tracking off and on, and the satellite, moving at 0.2°/s in azimuth, drifted
150–230″ before the loop pulled it back. The table excludes these 15 s (Figure 1).

This was the best of six passes that night. Two others, with the default gain of 1.0 on faster passes (1.0–1.3°/s),
held fine lock for 88–109 s at 10–12″ RMS; there the mount's worm-gear periodic error (2.0° period, up to 25″ peak
to peak in altitude) was only partly suppressed. Gain 2.0 reduced that error about tenfold on a slower pass. Of the
other three, one never reached the fine camera because of a configuration error, one locked onto noise (see Section
5), and one jumped 215″ at a rate reversal, like this one.

![Tracking error of SL-14 R/B 20262 on 2026-12-16](docs/media/sl14-20262-tracking-error.png)

*Figure 1. SL-14 R/B 20262, 2026-12-16. Top: tracking error on the sky (log scale), from open loop to fine closed
loop; the black line is the settled RMS of 3.8″. In open loop the error is measured against the predicted path, not
the satellite. Middle: fine-loop error in altitude and azimuth on a ±15″ scale; the grey band is ±3.8″. Bottom: the
commanded altitude rate. The shaded window near 19:40 is the culmination, where the altitude rate changes sign and
the mount stops briefly at each reversal; its jumps are off the middle panel's scale and excluded from the 3.8″. A
timelapse of the cameras is at the top of the [README](README.rst).*

## 5. Discussion and limitations

- **Rate reversals at culmination** are the largest error. When an axis rate changes sign, the mount driver needs
  tracking turned off and on (about 290 ms with the mount stopped), which produced the 150–230″ jumps. Possible fixes
  are reversals without stopping in the driver, or not reversing near-zero rates in OpenPOGS.
- **Worm-gear periodic error** is only partly suppressed by the loop on fast passes, where a worm cycle lasts
  2–7 s. Gain 2.0 has only been tried on slow passes. A feedforward correction is in development.
- **Acquisition** can lock onto noise: on one pass the same night, the fine tracker followed a noise speck instead of
  the satellite.
- **Alignment** relied on a two-object pointing model in a field script. Built-in two-object alignment and plate
  solving with small fields are still to come.

## 6. Next steps

Fixes for the rate reversals and for acquisition; periodic-error correction; gain 2.0 on fast passes; built-in
alignment for small fields; and more mounts and sites. Field data and new hardware reports are welcome as issues.

## References

1. G. M. Pettersson, J. Perdigues, and Z. Sodnik, "Unmodified Portable Telescope for Space-to-Ground Optical Links,"
   *Proc. IEEE International Conference on Space Optical Systems and Applications (ICSOS)*, 2019.
   [IEEE Xplore](https://ieeexplore.ieee.org/abstract/document/8978992).
2. INDI Library, [indilib.org](https://www.indilib.org).
3. G. M. Pettersson, tetra3: a fast lost-in-space plate solver, [github.com/esa/tetra3](https://github.com/esa/tetra3).
