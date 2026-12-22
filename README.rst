OpenPOGS
========

.. image:: https://github.com/qrbit-labs/openpogs/actions/workflows/ci.yml/badge.svg?branch=main
   :target: https://github.com/qrbit-labs/openpogs/actions/workflows/ci.yml
   :alt: CI status

*Closed-loop tracking for optical ground stations.*

OpenPOGS points a telescope at a satellite and keeps it there. It aligns the mount, follows the satellite in open
loop from its TLE, then closes the loop on a wide coarse camera and a narrow fine camera, all from a GUI or a
script. Closed-loop tracking with commodity hardware lets teams rehearse optical space-to-ground links, and brings
narrow-field observation of satellites and debris, for space surveillance and tracking (SST) and space domain
awareness (SDA), within reach of small observatories and citizen scientists. OpenPOGS is a fork of ESA's
`pypogs <https://github.com/esa/pypogs>`_ that keeps its tracking and adds three things: interfaces to hardware
through open protocols, starting with INDI; a simulator of the mount, cameras and sky; and a modernised code base
with tests that compare it with the original. It is developed in the open under the Apache License 2.0, with CI on
every pull request and contributions welcome.

.. image:: docs/media/sl14-20262-timelapse.gif
   :alt: Coarse and fine camera views while tracking the SL-14 rocket body 20262: the satellite stays at the centre
         of the fine camera while the stars streak past.
   :width: 100%

*SL-14 rocket body, 2026-12-16: an 8-inch Celestron CPC 800 and two ZWO cameras, all through INDI drivers; coarse
camera left, fine camera right, 5× speed. 464 s of unbroken fine lock, 3.8″ RMS once settled (16.3″ with the
culmination jumps). Details in* `EXPERIMENTS.md
<https://github.com/qrbit-labs/openpogs/blob/main/EXPERIMENTS.md>`__.

Interfacing through open protocols
----------------------------------

OpenPOGS drives cameras and mounts through `INDI <https://www.indilib.org>`_, the open protocol behind KStars/Ekos,
so it works with the drivers amateur astronomers already use and can share the hardware with other INDI clients.
INDI cameras serve as the coarse and fine cameras, and mounts whose INDI driver supports continuous axis-rate
control can track satellites. `Supported hardware
<https://github.com/qrbit-labs/openpogs/blob/main/docs/hardware.rst>`__ lists which ones. OpenPOGS also drives
`ASCOM Alpaca <https://ascom-standards.org/About/Alpaca.htm>`__ cameras and mounts over the network, including Windows
ASCOM drivers through ASCOM Remote; so far it has been tested against ASCOM's simulators. On the
`roadmap <https://github.com/qrbit-labs/openpogs/issues?q=is%3Aissue+label%3Aroadmap>`__:
`equatorial mounts <https://github.com/qrbit-labs/openpogs/issues/20>`__.

Simulation
----------

OpenPOGS can track a whole pass, from open loop to fine closed loop, without a telescope or a clear night. Simulated
cameras draw the satellite and the real star field where the mount points, with motion blur, noise and deliberate
errors, and the simulator reports the true tracking error, which no camera can measure on the sky. The simulated
cameras also work with a real mount, to rehearse a pass indoors with the hardware.

.. image:: docs/media/sim-pass-indi-kstars.gif
   :alt: The OpenPOGS GUI tracking a simulated pass through an INDI mount simulator, with KStars showing the mount.
   :width: 100%

*OpenPOGS tracking a simulated pass through an INDI mount simulator, with KStars following the same mount as a
second INDI client.*

Applications
------------

Optical space-to-ground links
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Laser communication and quantum key distribution (QKD) downlinks need a ground telescope that acquires a fast-moving
satellite and holds it to a few arcseconds, which is what pypogs was built for at ESA. With OpenPOGS a team can
rehearse the whole sequence (alignment, acquisition, coarse and fine tracking) on any sunlit satellite with
off-the-shelf equipment, or on the simulator, before a link campaign.

Space surveillance (SST and SDA)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Optical observations of satellites and debris feed space surveillance and tracking (SST) and space domain awareness
(SDA). OpenPOGS brings closed-loop tracking to small telescopes: the target stays centred in a narrow field for
minutes, instead of drifting away from its TLE prediction. This lets observatories, astronomers and citizen
scientists image and monitor satellites and debris, record their light curves, and collect data to check them
against their predicted orbits.

Quick start
-----------

OpenPOGS is tested on Python 3.14 on Linux. Track a simulated pass, without any hardware::

    git clone https://github.com/qrbit-labs/openpogs.git
    cd openpogs
    python -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt
    python examples/sim_pass.py

and click *Start Tracking* in the GUI within a minute, before the simulated pass begins. The Python package is
``openpogs``; pypogs scripts work after changing their imports from ``pypogs`` to ``openpogs`` (the changelog lists
the few other differences).

Documentation
-------------

For the GUI, alignment, tracking and optics, which OpenPOGS keeps from pypogs, see pypogs' documentation:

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
- `EXPERIMENTS.md <https://github.com/qrbit-labs/openpogs/blob/main/EXPERIMENTS.md>`__: the simulator results and
  the latest field test.

Tests and verification
----------------------

OpenPOGS changes pypogs' hardware layer under a tracking loop that has to keep working, so every change is checked:

- **Unit tests** of the mount and camera drivers against fake hardware: a NexStar hand controller, a FLIR camera,
  an INDI server.
- **Equivalence tests** that run the same scenarios through the original pypogs code and the new drivers, and compare
  every command sent, every result and every exception.
- **End-to-end runs** of a simulated pass with deliberate errors, checked against the true pointing error, also
  through INDI.
- **CI** on every pull request: the linter and the unit tests.

Run the unit tests (about a minute and a half, no hardware needed) with::

    python -m unittest discover -s tests -t .

The *Testing* section of ARCHITECTURE.md describes every test, including the end-to-end runs. Bugs, questions and
hardware requests: `open an issue <https://github.com/qrbit-labs/openpogs/issues>`_. Contributions are welcome: see
`CONTRIBUTING.md <https://github.com/qrbit-labs/openpogs/blob/main/CONTRIBUTING.md>`__.

License
-------

Copyright 2026 QRBIT. OpenPOGS is released under the
`Apache License 2.0 <https://github.com/qrbit-labs/openpogs/blob/main/LICENSE>`_, like pypogs;
`NOTICE.txt <https://github.com/qrbit-labs/openpogs/blob/main/NOTICE.txt>`_ gives the notices of the code it
includes. Its author is Nikolaos Karampitsos (QRBIT).

Based on pypogs
---------------

OpenPOGS started from ESA's pypogs (``master`` at commit ``a0340bf``, March 2022). pypogs was written by the
European Space Agency and released under the Apache License 2.0; the headers of the original source files keep its
copyright notices. OpenPOGS is not affiliated with or endorsed by ESA.

pypogs was described at IEEE ICSOS 2019 (`paper <https://ieeexplore.ieee.org/abstract/document/8978992>`_, preprint
in ``article_preprint.pdf``). If OpenPOGS is useful in your work, please cite pypogs' paper:

G. M. Pettersson, J. Perdigues, and Z. Sodnik, "Unmodified Portable Telescope for Space-to-Ground Optical Links,"
in *Proc. IEEE International Conference on Space Optical Systems and Applications (ICSOS)*, 2019.
