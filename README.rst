OpenPOGS
========

*OpenPOGS is an automated closed-loop satellite tracker for portable telescopes, written in Python.*

It controls an optical ground station: aligns the telescope to the stars, then acquires and tracks a satellite,
first in open loop from its TLE and then with closed-loop feedback from a coarse and a fine camera. A GUI manages
alignment, tracking and hardware settings, and everything can also be scripted.

OpenPOGS is a fork of ESA's `pypogs <https://github.com/esa/pypogs>`_ (see `Based on pypogs`_). The Python package
is still called ``pypogs``, so most existing scripts keep working; the changelog lists the differences.

What OpenPOGS adds
------------------

- **Hardware abstraction layer**: common ``Mount`` and ``Camera`` interfaces with one driver per model, so new
  hardware is added as a driver without touching the tracking code.
- **INDI support** (model ``indi``): INDI cameras (ZWO, QHY, …) and mounts with continuous axis-rate control.
- **Simulator** (model ``sim``): a simulated mount and cameras that draw the satellite and stars with motion blur
  and noise, so closed-loop tracking can be tested without hardware or a clear night.
- **Tests**: unit tests, comparisons with the original pypogs code, and end-to-end runs of simulated passes.
- Runs on current Python and libraries (tested on Python 3.14).

`CHANGELOG.md <https://github.com/qrbit-labs/openpogs/blob/main/CHANGELOG.md>`_ lists every change from pypogs,
including what may need changing in existing scripts.
`ARCHITECTURE.md <https://github.com/qrbit-labs/openpogs/blob/main/ARCHITECTURE.md>`_ explains the design and the
reasons.

Supported hardware
------------------

=========  ======================================  ===========================================================
Model      Devices                                 Notes
=========  ======================================  ===========================================================
celestron  Celestron, Orion and SkyWatcher mounts  Through the hand controller (NexStar protocol); from pypogs
ptgrey     FLIR (Point Grey) cameras               Needs the Spinnaker SDK; from pypogs
ni_daq     National Instruments DAQ receiver       Needs NI-DAQmx; from pypogs
indi       INDI cameras and mounts                 Mounts need signed axis-rate control
sim        Simulated mount and cameras             For testing, see ARCHITECTURE.md
=========  ======================================  ===========================================================

Testing on real hardware is still in progress.

Installation
------------

::

    git clone https://github.com/qrbit-labs/openpogs.git
    cd openpogs
    pip install -r requirements.txt

Hardware drivers need their own packages (for example the Spinnaker SDK, or an INDI server with the device's
driver). Then start the GUI::

    cd examples
    python run_pypogsGUI.py

To try it without hardware, track a simulated satellite pass in the GUI (then click *Start Tracking*)::

    python sim_pass.py

``indi_GUI.py`` starts the GUI with INDI devices, and ``sim_pass.py --indi-mount`` tracks the simulated pass
with an INDI mount (the installation guide shows how to try both with INDI's simulators).
``satellite_pass.py --tle FILE`` is ``sim_pass.py`` with the next pass of a real satellite.
``setupCLI_runGUI.py`` shows how to configure the hardware in code first.

The ``docs/`` folder has the full documentation: installation (including hardware drivers), the GUI guide, building
the Focal Plane Assembly, and the API reference. The GUI and Focal Plane Assembly guides come from pypogs.

Testing
-------

Run the unit tests (about a minute and a half, no hardware needed)::

    python -m unittest discover -s tests -t .

Check the code for bugs with `ruff <https://docs.astral.sh/ruff/>`__ (settings in ``ruff.toml``)::

    ruff check .

GitHub Actions runs both on every pull request (``.github/workflows/ci.yml``).

Track a simulated satellite pass end to end, from open loop to fine tracking (about a minute)::

    python tests/regression/closed_loop_sim.py

The *Testing* and *Simulator* sections of
`ARCHITECTURE.md <https://github.com/qrbit-labs/openpogs/blob/main/ARCHITECTURE.md>`__ describe every test and the
expected results; its *INDI* section explains how to run the INDI tests against INDI's own simulators and the
SatTrack Mount Simulator.

Based on pypogs
---------------

OpenPOGS started from ESA's pypogs (``master`` at commit ``a0340bf``, March 2022). pypogs was written by the European
Space Agency and released under the Apache License 2.0; see
`NOTICE.txt <https://github.com/qrbit-labs/openpogs/blob/main/NOTICE.txt>`_ for the license, and the
headers of the original source files for their copyright notices. OpenPOGS is not affiliated with or endorsed by
ESA.

pypogs was described at IEEE ICSOS 2019 (`paper <https://ieeexplore.ieee.org/abstract/document/8978992>`_,
preprint in ``article_preprint.pdf``). If OpenPOGS is useful in your work, please cite it:

G. M. Pettersson, J. Perdigues, and Z. Sodnik, "Unmodified Portable Telescope for Space-to-Ground Optical Links,"
in *Proc. IEEE International Conference on Space Optical Systems and Applications (ICSOS)*, 2019.
