# Closed-loop satellite tracking with an 8-inch commercial telescope: first results of OpenPOGS

*December 2026. Results of OpenPOGS before its first release (0.1.0).*

## Abstract

OpenPOGS is a fork of ESA's pypogs [1], the software of a portable optical ground station. It interfaces with
hardware through open protocols (INDI), adds a satellite and star-field simulator, and modernises the code with test
coverage. We report its verification, first on the simulator and then on the sky with an off-the-shelf setup: an
8-inch Celestron CPC 800 alt-azimuth telescope and two ZWO cameras, all driven through INDI. On the simulator, the
control loop goes from deliberate 12′ errors to fine tracking within about 15 s, with a 5″ final true error. On the
sky, over two nights near Athens, OpenPOGS took low-Earth-orbit satellites and rocket bodies from open loop through
the coarse camera to the fine camera on 6 of 11 passes. The best pass, an SL-14 rocket body (NORAD 20262), stayed in
fine closed loop for 464 s without a break, with a settled error on the sky of 3.8″ RMS (median 3.0″, 95 % within
6.8″), or 16.3″ RMS including three jumps at culmination.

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
This note records how the result was verified: first on the simulator, then in an indoor rehearsal with the real
mount, then on the sky.

## 2. Setup

| | |
|---|---|
| Mount | Celestron CPC Deluxe 800 HD, alt-azimuth, 203 mm SCT with f/6.3 reducer (1280 mm), NexStar+ hand controller |
| INDI drivers | Mount: `indi_celestron_gps`, modified to accept signed custom rates on both axes (to be contributed to INDI). Cameras: INDI's ZWO driver `indi_asi_ccd` |
| Fine camera | ZWO ASI662MC at the telescope's focus, 2×2 binned: 0.93″/px, 15′ × 8′ field |
| Coarse camera | ZWO ASI120MM Mini on a 40 mm f/4 guide scope: 4.95″/px, 1.8° × 1.3° field |
| Software | OpenPOGS (`main`, December 2026) and INDI 2.2 on a Linux laptop; control loop at 5 Hz |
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

### 4.2 Indoor rehearsal (2026-12-07)

This run combined the real CPC through INDI with simulated cameras: `examples/satellite_pass.py --indi-mount` on an
SL-16 rocket body pass (peak 59°). It reached FCL, with a median FCL error of 9.7″. Rate commands took effect at the
mount after a median of 68 ms (90 % within 122 ms), compared with about 1 ms in simulation. A rate reversal took
281 ms, because the driver needs tracking turned off and on to change direction. The tests that day led to two
changes before the first night. INDI rate-controlled slews are paced at 5 Hz, because thousands of commands a
second were flooding the hand controller's 9600-baud line. INDI cameras fall back to single exposures when the
driver refuses fast exposure.

### 4.3 First night (2026-12-08)

The first two passes were missed: the hand controller's alt/az was about 2° off, outside the coarse field. With the
two-object pointing model, the coarse camera locked on SAOCOM 1B (NORAD 46265) and kept it to the end of the pass,
although the fine camera stalled (a lost exposure, since handled by the driver). The first full OL → CCL → FCL chain
on the sky was COSMOS 2151 (NORAD 21422), with 31 s of FCL before the pass ended. The fine image was out of focus,
and after refocusing:

- **SL-14 R/B 20262**, peak 80°, azimuth rate up to 1.28°/s. CCL to FCL in 0.3 s. **FCL for 267.5 s without a
  break**, through culmination. Settled error 13.3″ RMS, median 6.9″, 95 % within 20″.

The analysis of this pass found the mount's **worm-gear periodic error**. It has a period of exactly 2.00° of
altitude-axis rotation (one worm turn), with harmonics, and it repeats with the axis angle, not with time. In
altitude it reaches ±12.7″, and the default loop gain only halves it. The largest other part of the error sits in
the control loop's own 2.5–7 s band, from the untuned gains. The night also made the INDI camera driver more robust:
an exposure that never returns is now asked for again, and the camera's 16-bit format is selected on connect.

### 4.4 Second night (2026-12-16)

Six passes, two of them with the fine-loop proportional gain raised from 1.0 to 2.0:

| Target (NORAD) | Peak | Max az rate | FCL gain | FCL time | Settled RMS | Median | Notes |
|---|---|---|---|---|---|---|---|
| SL-14 R/B (16496) | 52° | 1.0°/s | – | – | – | – | Coarse goal misconfigured, no FCL; CCL for 93 s |
| SL-14 R/B (17567) | 62° | 1.3°/s | 1.0 | 109 s | 10.2″ | 8.7″ | Never lost; altitude worm error 25″ p-p |
| SAOCOM 1A (43641) | 58° | 1.1°/s | 1.0 | 108 s | *(27.6″)* | – | Fine tracker followed a noise speck; not a valid tracking error |
| COSMOS 2242 (22626) | 53° | 1.0°/s | 1.0 | 88 s | 11.6″ | 8.4″ | Two stretches, broken by an obstacle |
| SL-16 R/B (23088) | 45° | 0.5°/s | 2.0 | 224 s | 14.3″ | 3.9″ | One 215″ jump at culmination; 4.3–6.1″ RMS in 30-s windows without it |
| **SL-14 R/B (20262)** | 47° | 0.2°/s | 2.0 | **464 s** | **3.8″** / 16.3″ | **3.0″** | 3.8″ without, 16.3″ with three 150–230″ jumps at culmination; 95 % within 6.8″ |

![Tracking error of SL-14 R/B 20262 on 2026-12-16](docs/media/sl14-20262-tracking-error.png)

*Figure 1. SL-14 R/B 20262, 2026-12-16. Top: tracking error on the sky (log scale), from open loop to fine closed
loop. Middle: fine-loop error in altitude and azimuth. Bottom: the azimuth rate. The spikes near 19:40 are the
rate reversals at culmination. A timelapse of the cameras is at the top of the [README](README.rst).*

At gain 2.0 the altitude worm error was reduced to 2″ p-p on the slow SL-16 pass, about 10 times less, with no sign
of oscillation. Both cameras ran 6 passes without a lost exposure (fine camera 3.5–3.7 frames/s, coarse
1.6 frames/s).

## 5. Discussion and limitations

- **Rate reversals at culmination** are now the largest error. When an axis rate changes sign, the mount driver
  needs tracking turned off and on (about 290 ms with the mount stopped). On 2026-12-16 this produced jumps of
  150–230″ in azimuth, one on SL-16 R/B 23088 and three on SL-14 R/B 20262. Possible fixes are reversals without
  stopping in the driver, or not reversing near-zero rates in OpenPOGS.
- **Worm-gear periodic error** (2.0° period, up to 25″ p-p in altitude) is only partly suppressed by the loop on
  fast passes, where a worm cycle lasts 2–7 s. Gain 2.0 has only been tried on slow passes. A feedforward correction
  fitted from a fine-loop pass is in development.
- **Acquisition** can lock onto noise. On SAOCOM 1A the fine tracker followed a 5-px noise speck, and its brightness
  filter rejected the real, much brighter spot.
- **Alignment** relied on a two-object pointing model in a field script. Built-in two-object alignment and plate
  solving with small fields are still to come.
- **Scope of the evidence.** The results come from two nights at one site with one mount and one pair of cameras.
  The error is the closed-loop residual seen by the fine camera, and the plate scale may be up to 23 % off. No
  independent reference, such as a second camera or a laser return, was used.

## 6. Next steps

Fixes for the rate reversals and for acquisition; periodic-error correction; gain 2.0 on fast passes; built-in
alignment for small fields; and more mounts and sites. Field data and new hardware reports are welcome as issues.

## References

1. G. M. Pettersson, J. Perdigues, and Z. Sodnik, "Unmodified Portable Telescope for Space-to-Ground Optical Links,"
   *Proc. IEEE International Conference on Space Optical Systems and Applications (ICSOS)*, 2019.
   [IEEE Xplore](https://ieeexplore.ieee.org/abstract/document/8978992).
2. INDI Library, [indilib.org](https://www.indilib.org).
3. G. M. Pettersson, tetra3: a fast lost-in-space plate solver, [github.com/esa/tetra3](https://github.com/esa/tetra3).
