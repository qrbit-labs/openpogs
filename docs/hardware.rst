Supported hardware
==================

OpenPOGS drives each device through a driver chosen by its ``model``. How to install the drivers is in the
`installation guide <https://github.com/qrbit-labs/openpogs/blob/main/docs/installation.rst>`_, and
``ARCHITECTURE.md`` describes the drivers' design.

=========  ======================================  ============================================================
Model      Devices                                 Notes
=========  ======================================  ============================================================
indi       INDI cameras and mounts                 See `INDI`_ below
alpaca     ASCOM Alpaca cameras and mounts         See `ASCOM Alpaca`_ below
sim        Simulated mount and cameras             For development and rehearsal, no hardware needed
celestron  Celestron, Orion and SkyWatcher mounts  Directly through the hand controller (NexStar protocol); from
                                                   pypogs
ptgrey     FLIR (Point Grey) cameras               Needs the Spinnaker SDK; from pypogs
ni_daq     National Instruments DAQ receiver       Needs NI-DAQmx; from pypogs
=========  ======================================  ============================================================

INDI
----

`INDI <https://www.indilib.org>`__ is the open protocol behind KStars/Ekos. OpenPOGS has a small INDI client built in,
so it needs no extra Python packages, and it can share the INDI server with other clients. A device is given by its
INDI name, optionally with the server: ``'ZWO CCD ASI662MC'`` or ``'Celestron GPS@localhost:7624'``.

Cameras
^^^^^^^

Any INDI camera driver that sends FITS images should work (ZWO, QHY, Player One, ToupTek, …). OpenPOGS uses the
driver's fast exposure mode when the driver allows it, otherwise single exposures. It selects 16-bit capture on
connect, bins colour (Bayer) sensors 2×2, and stamps each image at mid-exposure from the driver's ``DATE-OBS``. A lost
exposure is asked for again.

=================================  =============  ==========================================================
Camera                             Used as        Result
=================================  =============  ==========================================================
ZWO ASI662MC (colour)              Fine camera    3.5–4.3 frames/s at full frame (single exposures; the
                                                  driver refuses fast exposure under 0.18 s). Field-tested
ZWO ASI120MM Mini                  Coarse camera  1.6–2 frames/s at full frame over USB 2. Field-tested
INDI CCD simulator                 Any            Up to 19.5 frames/s at 640×480. Used by the tests
=================================  =============  ==========================================================

Closed-loop tracking works better with faster frames, so a small region of interest helps.

Mounts
^^^^^^

Tracking a satellite needs a mount driver that takes **continuous, signed rates on each axis**, changed several
times a second. OpenPOGS sends them through INDI's ``TELESCOPE_TRACK_RATE`` in custom tracking mode, as axis rates in
arcseconds per second: ``TRACK_RATE_RA`` for the azimuth (primary) axis and ``TRACK_RATE_DE`` for the altitude
(secondary) axis.

Few INDI drivers do this fully. Most have no custom rates, and others take sky rates (RA/Dec) added to sidereal
tracking, with limits below what a low satellite needs near the zenith (up to several degrees per second). Drivers that
work with OpenPOGS today:

- **Celestron** mounts: ``indi_celestron_gps`` with an axis-rate custom tracking mode, proposed to INDI in
  `indilib/indi#2591 <https://github.com/indilib/indi/pull/2591>`_ (the installation guide shows how to build it).
  Needs hand controller firmware 2.3 or later; rates up to 4.55°/s per axis. Field-tested on a CPC 800 in
  alt-azimuth mode (see `EXPERIMENTS.md <https://github.com/qrbit-labs/openpogs/blob/main/EXPERIMENTS.md>`__). Other
  Celestron mounts with a NexStar or StarSense hand controller use the same protocol and should work, but haven't
  been tried.
- **SatTrack Mount Simulator** (``indi_sattrack_simulator``): an INDI driver that simulates an alt-azimuth mount with
  signed axis rates, optionally with acceleration limits and command delays. Used to test the INDI path without
  hardware.

Other INDI drivers with custom rates, from their source (INDI 2.2.6 and indi-3rdparty, December 2026):

===================================  ====================================  ===========================================
Driver                               Custom rates                          With OpenPOGS
===================================  ====================================  ===========================================
OnStepX                              Signed hour angle and declination     Works (experimental), tested on a star. Use
                                     rates, up to about 0.5°/s (INDI       ``max_rate`` 0.16°/s: above it, firmware
                                     2.2.6)                                10.29a can run the wrong way on reversals
Celestron AUX                        Signed azimuth and altitude motor     On alt-azimuth mounts the driver's own
                                     rates, up to 4.55°/s                  tracking overrides them; equatorial setups
                                                                           only. Not tested
EQMod (SkyWatcher, Orion)            Signed RA and Dec motor rates,        Not yet: refuses a rate of zero, and won't
                                     0.05–800× sidereal                    change direction or cross 128× sidereal
                                                                           (0.53°/s) while moving
AstroTrac                            Signed rate per axis                  Should work. Not tested
Astro-Physics                        Signed hour angle and declination     Should work; check which way declination
                                     rates                                 turns. Not tested
Paramount (TheSkyX)                  RA and Dec rates, passed to TheSkyX   Unclear if the RA rate includes sidereal.
                                                                           Not tested
PlaneWave, INDI's Alpaca telescope   RA/Dec rates added to sidereal        No: OpenPOGS would send the sidereal rate
                                     tracking                              twice
iOptron, PMC8                        RA rate only                          No
INDI telescope simulator             Alt-azimuth mode: azimuth only, no    No: use the SatTrack Mount Simulator
                                     negative rates
===================================  ====================================  ===========================================

INDI drivers refuse to reverse a rate while tracking, but not to go through zero. OpenPOGS does that, so tracking stays
on and the other axis keeps moving. If a driver refuses that too, OpenPOGS switches tracking off, sets the rate and
switches it on again, which stops both axes for a moment (about 0.3 s on the CPC 800).

**Equatorial mounts.** ``mount.equatorial = True`` with ``System.alignment.set_alignment_equatorial()`` isn't tied to
one mount. The driver must take rates for both axes, including zero, with 15.04″/s in RA to follow the stars and 0 to
stand still, positive to the west and north. With a new mount, first check the direction of each axis and reversals at
low rates, and set ``max_rate`` to what it does reliably.

Only alt-azimuth mounts have tracked satellites. Support for equatorial mounts is experimental: an EQ-3 on OnStepX has
followed a star in closed loop, but not yet a satellite (`roadmap issue <https://github.com/qrbit-labs/openpogs/issues/20>`__).

**Adding a mount.** Add the same axis-rate mode to the mount's INDI driver: the Celestron pull request above is an
example. Or write an OpenPOGS driver: a subclass of ``Mount`` in ``openpogs/hardware/`` (see the
*Hardware abstraction layer* section of ``ARCHITECTURE.md``).

ASCOM Alpaca
------------

`ASCOM Alpaca <https://ascom-standards.org/About/Alpaca.htm>`__ is the network protocol of the ASCOM standard.
OpenPOGS is an Alpaca client (``model='alpaca'``): it works with devices that have Alpaca built in, and with Windows
ASCOM drivers made available on the network by ASCOM Remote. Tested so far:

- **Simulators**: ASCOM's own Alpaca simulators, and the Alpaca simulator server in OpenPOGS' tests.
- **A real mount**: a Celestron CPC 800 behind INDI's Alpaca server, with `a patch for exact MoveAxis rates
  <https://github.com/karampitsos/indi/pull/4>`__. It tracked two satellites in fine closed loop, at 7.7″ and 8.6″ RMS
  (December 2026), with the cameras over INDI.
- **Real cameras**: not yet usable in closed loop. ZWO cameras behind INDI's Alpaca server connected, but their images
  came upside down (``flip_y`` corrects it) and too slowly for a stable loop. Use ``model='indi'`` for cameras on INDI.

Mounts and cameras with Alpaca built in, and ASCOM Remote, have not been tested yet.

What OpenPOGS needs from a device:

- **Cameras**: any Alpaca camera. Images come in Alpaca's binary ImageBytes format and are timestamped mid-exposure.
- **Mounts**: must support ``MoveAxis`` on both axes and be in alt-az mode; OpenPOGS reads the allowed rates from
  ``AxisRates``. Equatorial mounts are refused for now. ASCOM doesn't define which way a positive rate turns an axis,
  so check it once with ``tests/regression/alpaca_check.py --move`` (``rate_signs`` reverses an axis if needed).

The installation guide's *ASCOM Alpaca cameras and mounts* and *Trying Alpaca without hardware* show how to connect
a device and how to try it with a simulator. ``tests/regression/alpaca_check.py`` checks what a real mount or camera
reports and how fast it answers; reports from real Alpaca hardware are welcome.

Simulated devices
-----------------

``model='sim'`` gives a simulated mount and cameras. The cameras draw the satellite and the star field where the mount
points, with motion blur and noise. See ``examples/sim_pass.py`` and the *Simulator* section of ``ARCHITECTURE.md``.
