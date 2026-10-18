Installation
============

Getting Python
--------------
OpenPOGS is tested on Python 3.14. ``requirements.txt`` gives the minimum
versions of the packages it needs. It is recommended to use a separate Python environment for OpenPOGS, to avoid
clashing or out-of-date requirements and to keep your other environments clean. With the ``venv`` module that comes
with Python::

    python -m venv openpogs_env

and activate it each time you open a new terminal window, on Linux and macOS::

    source openpogs_env/bin/activate

or on Windows::

    openpogs_env\Scripts\activate

A conda environment (``conda create --name openpogs_env python pip``, then ``conda activate openpogs_env``) works
as well.

Getting OpenPOGS
----------------
OpenPOGS is not available on PyPI (the Python Package Index). Get the repository from GitHub with Git (see
`installing Git <https://git-scm.com/downloads>`_) and place it where you wish to use it, for example as a folder
next to the Python project you are writing, or alone if you will just use the Graphical User Interface::

    git clone https://github.com/qrbit-labs/openpogs.git
    cd openpogs

While the repository is private, you need access to it and a GitHub login for Git: clone with the GitHub CLI
(``gh repo clone qrbit-labs/openpogs``) or over SSH (``git clone git@github.com:qrbit-labs/openpogs.git``) if the
HTTPS clone asks for a username.

The default branch is ``main``. tetra3, the plate solver used for star alignment, is included in the repository
(``tetra3/``), so no submodules or separate downloads are needed. To update later, type::

    git pull

Changes to tetra3 are made in this repository: the copy here is a pinned version patched for current numpy and
scipy.

The Python package is still called ``pypogs``: scripts use ``import pypogs``.

Installing OpenPOGS
-------------------
In the ``openpogs`` directory, with your environment activated, install the requirements::

    pip install -r requirements.txt

Test that everything works by running the unit tests (about a minute and a half, no hardware needed)::

    python -m unittest discover -s tests -t .

and start the Graphical User Interface with::

    cd examples
    python run_pypogsGUI.py

Adding hardware support
-----------------------
To connect hardware devices you need to install the drivers and Python packages for each device. The models are
listed by ``pypogs.Mount.supported_models()`` and ``pypogs.Camera.supported_models()``.

Missing support for your hardware? `File an issue <https://github.com/qrbit-labs/openpogs/issues>`_.

Mount: Celestron, Orion, or SkyWatcher
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
Use ``model='celestron'``. The mount is controlled through its hand controller with the NexStar serial protocol;
pyserial (in ``requirements.txt``) is all that's needed. The identity is the serial port, e.g. ``'COM3'`` or
``'/dev/ttyUSB0'``, or a number to pick one of the available ports (``0`` for the first).

Camera: FLIR/PointGrey
^^^^^^^^^^^^^^^^^^^^^^
Use ``model='ptgrey'``. You will need both the FLIR Spinnaker drivers and the PySpin Python package. How to install:

    1. Go to `FLIR's Spinnaker page <https://www.flir.com/products/spinnaker-sdk/>`_ and download the Spinnaker
       SDK for your system, and the Spinnaker Python package (``spinnaker_python-{...}``) for your Python version
       and system. FLIR publishes PySpin only for some Python versions: if there is none for yours, create your
       environment with a Python version that FLIR supports.
    2. Run the Spinnaker SDK installer; "Camera Evaluation" mode is sufficient.
    3. Run the newly installed SpinView program and make sure your camera(s) work as expected.
    4. Extract the Spinnaker Python archive.
    5. With your environment activated, go to the extracted archive, where the file ``spinnaker_python-{...}.whl``
       is, and install it::

           pip install spinnaker_python-{...}.whl

You should now be ready to use your FLIR/PointGrey camera. Run the GUI and add the camera with model ``ptgrey`` and
the serial number printed on the camera (and shown in SpinView).

INDI cameras and mounts
^^^^^^^^^^^^^^^^^^^^^^^
Use ``model='indi'`` for devices controlled through an `INDI <https://www.indilib.org>`_ server. Install INDI and the
driver for your device (on Debian and Ubuntu, ``indiserver`` is in the ``indi-bin`` package; drivers such as
``indi_asi_ccd`` for ZWO cameras come in their own packages). Start the server with the device's driver first, e.g.::

    indiserver indi_asi_ccd

The identity is the INDI device name, optionally followed by the server: ``'ZWO CCD ASI662MC'`` or
``'ZWO CCD ASI662MC@localhost:7624'`` (the default server is ``localhost:7624``). No extra Python packages are
needed.

Cameras work with INDI CCD drivers (ZWO, QHY, …). Mounts need a driver whose ``TELESCOPE_TRACK_RATE`` sets signed
axis rates; INDI's standard mount drivers can't do the continuous rate control that tracking needs. See the *INDI*
section of ``ARCHITECTURE.md`` for details and for how to test with INDI's simulators.

``examples/indi_GUI.py`` starts the GUI with INDI devices given by their names, e.g.::

    python examples/indi_GUI.py --coarse "ZWO CCD ASI120MM Mini" --mount "Mount name" --location 37.98 23.73 100

Its ``--help`` describes the options and how to try it with INDI's CCD simulator and the SatTrack Mount Simulator.

Trying INDI without hardware
^^^^^^^^^^^^^^^^^^^^^^^^^^^^
INDI's CCD simulator and the SatTrack Mount Simulator (an INDI driver of an alt-az mount with signed axis rates,
kept in the private repository `qrbit-labs/indi-sattrack-simulator
<https://github.com/qrbit-labs/indi-sattrack-simulator>`_) stand in for a camera and a mount. On Ubuntu, starting
in the folder that contains ``openpogs`` (``cd ..`` from inside it):

1. Install INDI 2 with its simulators and development files. OpenPOGS is tested with INDI 2.2.5 from the INDI
   project's PPA; the older INDI in Ubuntu's own archive hasn't been tried::

       sudo add-apt-repository ppa:mutlaqja/ppa
       sudo apt install indi-bin libindi-dev libnova-dev cmake

2. Get and build the SatTrack Mount Simulator, next to the ``openpogs`` folder. The repository is private, so clone
   it with the GitHub CLI (or with ``git clone git@github.com:qrbit-labs/indi-sattrack-simulator.git`` over SSH)::

       gh repo clone qrbit-labs/indi-sattrack-simulator
       cd indi-sattrack-simulator
       cmake -B build && cmake --build build
       cd ..

3. Start an INDI server with both simulators::

       indiserver indi_simulator_ccd ./indi-sattrack-simulator/build/indi_sattrack_simulator

   If it stops with ``bind: Address already in use``, another INDI server (e.g. from KStars) is running: stop it,
   or give this one its own port and socket, e.g. ``indiserver -p 7625 -u /tmp/openpogs-indi.sock ...``, and add
   ``--server localhost:7625`` below.

4. In another terminal, start the GUI with the simulated camera and mount::

       cd openpogs
       python examples/indi_GUI.py --coarse "CCD Simulator" --mount "SatTrack Mount Simulator" --location 37.98 23.73 100

   The Mount and Coarse Cam buttons say *Ready*, the Status panel shows the mount's position, and selecting
   *Coarse (CCL)* under the live view shows the CCD simulator's images: sky background and noise, because INDI's CCD
   simulator only draws stars for a telescope it is set to follow, and never draws a satellite.

   To track a satellite through the INDI mount, use OpenPOGS' simulated cameras instead, which draw the satellite
   and the stars where the mount points. Close the GUI and run::

       python examples/sim_pass.py --indi-mount "SatTrack Mount Simulator"

   (with ``--server localhost:7625`` if you used ``-p 7625``), then click *Start Tracking* within a minute:
   OpenPOGS slews the mount to the start of a simulated pass and tracks it through INDI, from open loop to the
   coarse and fine cameras.

5. To run OpenPOGS' tests against the simulators (they start their own INDI servers on free ports, so the one from
   step 3 can keep running)::

       export INDI_SATTRACK_SIM=$PWD/../indi-sattrack-simulator/build/indi_sattrack_simulator
       python -m unittest tests.test_indi
       python tests/regression/closed_loop_sim.py --mount indi-server

   The first runs the INDI tests, including those against INDI's own simulators and the SatTrack Mount Simulator;
   the second tracks a simulated satellite pass through indiserver and the SatTrack Mount Simulator (about a
   minute). The *INDI* section of ``ARCHITECTURE.md`` describes the simulators and the results.

6. Optionally, watch the mount in KStars while OpenPOGS moves it. KStars connects to the same INDI server as a
   second client and shows the telescope on its sky map (tested with KStars 3.8.5 from the INDI PPA:
   ``sudo apt install kstars-bleeding``):

   - First set KStars' location (*Settings → Geographic...*) to the one given to ``indi_GUI.py``. When KStars
     connects, it sends its location and time to the devices, so otherwise the mount computes its RA/Dec for the
     wrong place. OpenPOGS' tracking isn't affected: it reads the mount's axis angles and uses its own location.
   - Connect: *Tools → Devices → Device Manager...* (KStars warns that it is for advanced users and can't be used
     with Ekos), then in the client tab *Add Host* with ``localhost`` and the server's port (7624, or 7625 if you
     used ``-p 7625``), select it and *Connect*. The telescope marker, labelled with the mount's name, appears on
     the sky map and follows the mount (with ``sim_pass.py --indi-mount``, along the satellite's path); the *INDI
     Control Panel* shows the devices' properties.
   - Use KStars to watch and OpenPOGS to drive: don't start captures, GoTos or parking from KStars on these devices
     while OpenPOGS uses them, or the two will fight over the camera settings and the mount's motion.
   - To see the satellite itself in KStars, track a real one at the real time (``sim_pass.py --tle``, see
     `Tracking a real satellite`_) and give KStars the same TLE. KStars draws a satellite a few seconds behind where
     it is, so the telescope marker runs slightly ahead of it.

Simulated mount and cameras
^^^^^^^^^^^^^^^^^^^^^^^^^^^
Use ``model='sim'`` to try OpenPOGS without hardware: a simulated mount (any identity) and cameras (identity
``'coarse'``, ``'fine'`` or ``'star'``) that draw the target satellite and the stars where the mount points. No extra
packages are needed. The cameras are connected to the System's mount, location and target with
``pypogs.hardware.simulated.attach(system)``, and a pass is flown at any time with the simulation clock, so this is
done from a script. ``examples/sim_pass.py`` sets up a simulated pass and starts the GUI; click *Start Tracking* to
track it::

    python examples/sim_pass.py

See also ``tests/regression/closed_loop_sim.py`` and the *Simulator* section of ``ARCHITECTURE.md``.

Tracking a real satellite
^^^^^^^^^^^^^^^^^^^^^^^^^
``sim_pass.py --tle`` tracks the next real pass of a satellite over Athens instead of the made-up one, at the real
time, still with simulated cameras (and with ``--indi-mount``, through an INDI mount). Get the satellite's current
TLE, e.g. the space stations from CelesTrak::

    curl -o stations.tle "https://celestrak.org/NORAD/elements/gp.php?GROUP=stations&FORMAT=tle"
    python examples/sim_pass.py --tle stations.tle --satellite "ISS (ZARYA)"

The script prints the next pass higher than 30 degrees (``--min-alt``) in the next 24 hours, e.g.
``Next pass of ISS (ZARYA): 02:55:53 to 02:57:53 UTC, highest 35 degrees at azimuth 327``. Click *Start Tracking*
any time before it: tracking waits for the pass. A TLE file has each satellite's name on the line before its two
TLE lines; without ``--satellite`` the first one is used. Low satellites have frequent passes: pick the next one
from a group with many satellites, such as Starlink.

To show the satellite in KStars, it must be in KStars' satellite list. On the *Satellites* page of KStars' settings,
*Show satellites* must be on and the satellite selected (*Show only visible satellites* off, to also see it in
daylight or in the Earth's shadow); *Update TLEs* downloads the current TLEs of KStars' groups from CelesTrak. For a
satellite in none of them, or to use your own TLE file, add a group to ``~/.local/share/kstars/satellites.dat``, a
line with the group's name and the file's name, then put the file in the same folder::

    My satellites;my-satellites.tle;

(after the second ``;`` would be the URL to update the file from; leave it empty to keep your own file). After
restarting KStars, select the satellite on the *Satellites* page.

Receiver: National Instruments DAQ
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
Use ``model='ni_daq'``. You will need both the NI-DAQmx drivers from National Instruments and the ``nidaqmx`` Python
package (``pip install nidaqmx``). The identity is ``'device/input'``, e.g. ``'Dev1/ai1'`` for analog input 1 of
device Dev1; only differential input is supported.

If problems arise
-----------------
Please get in touch by `filing an issue <https://github.com/qrbit-labs/openpogs/issues>`_.
