Supported hardware
==================

OpenPOGS drives each device through a driver chosen by its ``model``. How to install the drivers is in the
`installation guide <https://github.com/qrbit-labs/openpogs/blob/main/docs/installation.rst>`_, and
``ARCHITECTURE.md`` describes the drivers' design.

=========  ======================================  ============================================================
Model      Devices                                 Notes
=========  ======================================  ============================================================
indi       INDI cameras and mounts                 See `INDI`_ below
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

- **Celestron** mounts with a NexStar or StarSense hand controller (CPC, Evolution, NexStar SE, CGEM, CGX, AVX):
  ``indi_celestron_gps`` with an axis-rate custom tracking mode, from `our INDI fork
  <https://github.com/karampitsos/indi/tree/celestron-custom-track-rate>`_, to be contributed to INDI. Needs hand
  controller firmware 2.3 or later; rates up to 4.55°/s per axis. Field-tested on a CPC 800 in alt-azimuth mode
  (see ``EXPERIMENTS.md``).
- **Meade LX200 GPS** protocol mounts that accept the ``:RA#``/``:RE#`` axis-rate commands: ``indi_lx200gps`` with
  the same mode. In development; tested in simulation only.
- **SatTrack Mount Simulator** (``indi_sattrack_simulator``): an INDI driver that simulates an alt-azimuth mount with
  signed axis rates, optionally with acceleration limits and command delays. Used to test the INDI path without
  hardware.

Other INDI drivers with custom rates, from their source (INDI 2.2.6 and indi-3rdparty, December 2026):

===================================  ====================================  ===========================================
Driver                               Custom rates                          With OpenPOGS
===================================  ====================================  ===========================================
OnStepX                              RA/Dec offsets from sidereal          Needs a sky-rate mode in OpenPOGS
                                     tracking, up to about 0.5°/s (INDI    (planned); then for passes slower than
                                     2.2.6)                                about 0.5°/s
Celestron AUX                        Signed azimuth and altitude motor     On alt-azimuth mounts the driver's own
                                     rates, up to 4.55°/s                  tracking overrides them; equatorial setups
                                                                           only. Not tested
EQMod (SkyWatcher, Orion)            Signed RA and Dec motor rates,        Equatorial only. Won't change direction or
                                     0.05–800× sidereal                    cross 128× sidereal (0.53°/s) while moving
AstroTrac                            Signed rate per axis                  Equatorial travel mount. Not tested
Astro-Physics, Paramount, PlaneWave  RA/Dec offsets from sidereal          Need the sky-rate mode; limits differ per
                                     tracking                              mount
iOptron, PMC8                        RA rate only                          No
INDI telescope simulator             Alt-azimuth mode: azimuth only, no    No: use the SatTrack Mount Simulator
                                     negative rates
===================================  ====================================  ===========================================

INDI drivers refuse to reverse a rate while tracking. OpenPOGS then switches tracking off, sets the rate and switches
it on again, which stops the mount for a moment (about 0.3 s on the CPC 800).

Only alt-azimuth mounts have been tested. Equatorial mounts (on a wedge or a German mount) need pypogs' alignment
checked with a tilted mount frame first.

**Adding a mount.** Add the same axis-rate mode to the mount's INDI driver: the Celestron branch above is an example,
with its documentation page. Or write an OpenPOGS driver: a subclass of ``Mount`` in ``pypogs/hardware/`` (see the
*Hardware abstraction layer* section of ``ARCHITECTURE.md``).

ASCOM Alpaca (in development)
-----------------------------

`ASCOM Alpaca <https://ascom-standards.org/About/Alpaca.htm>`_ is the network protocol of the ASCOM standard. It will
bring Alpaca mounts and cameras and, through ASCOM Remote, the Windows ASCOM drivers. Mounts will be driven with
``MoveAxis``, which takes signed axis rates directly. It is tested against the ASCOM simulators, not yet on
hardware.

Simulated devices
-----------------

``model='sim'`` gives a simulated mount and cameras. The cameras draw the satellite and the star field where the mount
points, with motion blur and noise. See ``examples/sim_pass.py`` and the *Simulator* section of ``ARCHITECTURE.md``.
