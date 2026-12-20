OpenPOGS
========

*Closed-loop satellite tracking for portable optical ground stations, in Python.*

OpenPOGS points a commercial telescope at a satellite and keeps it there. It aligns the mount, follows the satellite
in open loop from its TLE, then closes the loop on a wide coarse camera and a narrow fine camera, all from a GUI or
a script. It is a fork of ESA's `pypogs <https://github.com/esa/pypogs>`_ that interfaces with hardware through open
protocols and adds a simulator. It also modernises the code for current Python and libraries, with test coverage
that makes further development easier.

.. image:: docs/media/sl14-20262-timelapse.gif
   :alt: Coarse and fine camera views while tracking the SL-14 rocket body 20262: the satellite stays at the centre
         of the fine camera while the stars streak past.
   :width: 100%

*SL-14 rocket body (NORAD 20262), 2026-12-16, tracked with an 8-inch Celestron CPC 800 and two ZWO cameras, all
driven through INDI drivers (the Celestron GPS driver with our axis-rate custom tracking mode, and the ZWO camera
driver); 5× speed. Left: coarse camera (1.8° field). Right: fine camera (15′ field) through the telescope. The fine
loop held the satellite for 464 s without a break, with 3.8″ RMS on the sky once settled (16.3″ including three
rate-reversal jumps at culmination). See* `EXPERIMENTS.md
<https://github.com/qrbit-labs/openpogs/blob/main/EXPERIMENTS.md>`__.

Interfacing through open protocols
----------------------------------

OpenPOGS drives cameras and mounts through `INDI <https://www.indilib.org>`_, the open protocol behind KStars/Ekos,
so it works with the drivers amateur astronomers already use and can share the hardware with other INDI clients. Any
INDI camera can be the coarse or the fine camera. Mounts need continuous, signed rates on each axis, which few INDI
drivers offer fully, so we add this mode to INDI drivers, starting with Celestron's (field-tested on a CPC 800). On
the roadmap: drivers that take sky rates, such as OnStepX, and `ASCOM Alpaca
<https://ascom-standards.org/About/Alpaca.htm>`_, which brings Alpaca devices and, through ASCOM Remote, Windows
ASCOM drivers.

`Supported hardware <https://github.com/qrbit-labs/openpogs/blob/main/docs/hardware.rst>`__ lists the tested cameras
and mounts, what a mount driver needs, and how to add one.

Simulation
----------

OpenPOGS can track a whole pass, from open loop to fine closed loop, without a telescope or a clear night. A simulated
mount and simulated cameras (model ``sim``) draw the satellite and the real star field where the mount actually
points, with motion blur and noise. Deliberate errors can be added (mount misalignment, TLE timing, camera boresight)
to test acquisition and the control loop. Because the simulator knows where the telescope really points, it reports
the true tracking error, which no camera can measure on the sky. ``examples/sim_pass.py`` starts the GUI on a
simulated pass, and ``examples/satellite_pass.py`` on the next pass of any real satellite, from its TLE. The simulated
cameras can also be combined with a real mount, to rehearse a pass indoors with the hardware.

.. image:: docs/media/sim-pass-indi-kstars.gif
   :alt: The OpenPOGS GUI tracking a simulated pass through an INDI mount simulator, with KStars showing the mount.
   :width: 100%

*OpenPOGS tracking a simulated pass through an INDI mount simulator, with KStars following the same mount as a
second INDI client.*

Applications
------------

- **Rehearsing optical space-to-ground links.** Laser communication and quantum key distribution downlinks need a
  ground telescope that acquires a fast-moving satellite and holds it to a few arcseconds. pypogs was built at ESA
  for exactly this. With OpenPOGS a team can rehearse the full sequence (alignment, acquisition, coarse and fine
  tracking) on any sunlit satellite with off-the-shelf equipment, or on the simulator, before a link campaign.
- **Closed-loop tracking for optical astronomers and citizen scientists.** Small telescopes usually follow satellites
  in open loop from the TLE, and TLE and pointing errors of a few arcminutes easily put a narrow field off the
  satellite. In closed loop the satellite stays
  centred in the fine camera for minutes, which makes imaging, light curves of rocket bodies and debris, and
  narrow-field instruments practical. Every run logs, at 5 Hz, where the mount points, where the TLE puts the
  satellite and where the camera sees it: the raw material for measuring satellites against their TLEs and
  refining them. Turning these logs into standard astrometric observations is not part of OpenPOGS yet.
  Contributions are welcome.

Quick start
-----------

OpenPOGS is tested on Python 3.14 on Linux. Track a simulated pass, without any hardware::

    git clone https://github.com/qrbit-labs/openpogs.git
    cd openpogs
    python -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt
    python examples/sim_pass.py

and click *Start Tracking* in the GUI. The Python package is still called ``pypogs``, so pypogs scripts keep working
(the changelog lists the few differences).

Documentation
-------------

OpenPOGS keeps pypogs' GUI, alignment, tracking and optics, so their documentation is pypogs':

- `pypogs documentation <https://pypogs.readthedocs.io/en/latest/>`_: how pypogs works.
  `Using the GUI <https://pypogs.readthedocs.io/en/latest/gui_instructions.html>`_ walks through hardware setup,
  alignment, targets and tracking.
  `Building the focal plane assembly <https://pypogs.readthedocs.io/en/latest/fpa_build.html>`_ covers the optics.
- pypogs' paper (see `Based on pypogs`_) describes the system and its control loop.

What is specific to OpenPOGS is documented here:

- `Installation <https://github.com/qrbit-labs/openpogs/blob/main/docs/installation.rst>`__: Python, hardware
  drivers, INDI, and trying INDI and real satellites without hardware.
- `Supported hardware <https://github.com/qrbit-labs/openpogs/blob/main/docs/hardware.rst>`__: devices, tested
  cameras and mounts, and adding a mount.
- `ARCHITECTURE.md <https://github.com/qrbit-labs/openpogs/blob/main/ARCHITECTURE.md>`__: the design, the hardware
  abstraction layer, the simulator, INDI and the tests.
- `CHANGELOG.md <https://github.com/qrbit-labs/openpogs/blob/main/CHANGELOG.md>`__: every change from pypogs,
  including what may need changing in existing scripts.
- `EXPERIMENTS.md <https://github.com/qrbit-labs/openpogs/blob/main/EXPERIMENTS.md>`__: the simulator and field
  results so far.

Tests and verification
----------------------

OpenPOGS changes pypogs' hardware layer under a tracking loop that has to keep working, so every change is checked:

- **Unit tests** of every driver against fake hardware: a NexStar hand controller, a FLIR camera, an INDI server.
- **Equivalence tests** that run the same scenarios through the original pypogs code and the new drivers, and compare
  every command sent, every result and every exception.
- **End-to-end runs** of a simulated pass with deliberate errors, checked against the true pointing error. They can
  drive the mount directly, through a fake INDI mount, or through a real indiserver and the SatTrack Mount Simulator.
- **CI** on every pull request: the linter and the unit tests.

Run the unit tests (about a minute and a half, no hardware needed) and the linter::

    python -m unittest discover -s tests -t .
    ruff check .

GitHub Actions runs both on every pull request. Track a simulated pass end to end, from open loop to fine tracking,
and check the true pointing error that only the simulator knows (about a minute)::

    python tests/regression/closed_loop_sim.py [--mount sim|indi|indi-server]

The *Testing* section of ARCHITECTURE.md describes every test and its expected results. Bugs, questions and
hardware requests: `open an issue <https://github.com/qrbit-labs/openpogs/issues>`_.

Based on pypogs
---------------

OpenPOGS started from ESA's pypogs (``master`` at commit ``a0340bf``, March 2022). pypogs was written by the European
Space Agency and released under the Apache License 2.0; see
`NOTICE.txt <https://github.com/qrbit-labs/openpogs/blob/main/NOTICE.txt>`_ for the license, and the headers of the
original source files for their copyright notices. OpenPOGS is not affiliated with or endorsed by ESA.

pypogs was described at IEEE ICSOS 2019 (`paper <https://ieeexplore.ieee.org/abstract/document/8978992>`_, preprint
in ``article_preprint.pdf``). If OpenPOGS is useful in your work, please cite it:

G. M. Pettersson, J. Perdigues, and Z. Sodnik, "Unmodified Portable Telescope for Space-to-Ground Optical Links,"
in *Proc. IEEE International Conference on Space Optical Systems and Applications (ICSOS)*, 2019.
