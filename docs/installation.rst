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

The default branch is ``main``. tetra3, the plate solver used for star alignment, is included in the repository
(``tetra3/``), so no submodules or separate downloads are needed. To update later, type::

    git pull

Changes to tetra3 are made in this repository: the copy here is a pinned version patched for current numpy and
scipy.

The Python package is called ``openpogs``: scripts use ``import openpogs``. Scripts written for pypogs work after
changing ``pypogs`` to ``openpogs`` in their imports.

Installing OpenPOGS
-------------------
In the ``openpogs`` directory, with your environment activated, install the requirements::

    pip install -r requirements.txt

Test that everything works by running the unit tests (about a minute and a half, no hardware needed)::

    python -m unittest discover -s tests -t .

and start the Graphical User Interface with::

    cd examples
    python run_openpogsGUI.py

pypogs' `GUI guide <https://openpogs.readthedocs.io/en/latest/gui_instructions.html>`_ explains how to use it.
In OpenPOGS, the line at the top of the window says what to do next. The tracking modes and controller properties from
that guide are under *Advanced settings*, and most of its status values under *Details*.

*Setup and profiles* has the location, the alignment, and the devices with their settings. To connect a device, choose
its type, then choose it in *Which one*, which lists what was found, and click *Connect*. For INDI, start the INDI server
first; if it runs on another computer, type ``@`` and its address (e.g. ``@192.168.1.20``) and open the list.

For the location, type it and click *Use this location*, or click *Get from KStars* if KStars is open. On Windows and macOS, KStars also
has to be connected to OpenPOGS (see below).

With a mount and a location, OpenPOGS takes the angles that the mount reports as they are. They can be degrees off, also after
aligning with a hand controller. *Check alignment* shows how much: point the telescope at a bright star or planet, centre
it in the camera, choose it in the list and click *Check*. If it is too far off, check a second one in another part of
the sky and click *Correct*. *Start again* undoes a correction. Then check one more:
the alignment turns green if that one is close too. Do this again after restarting OpenPOGS or moving the mount.

To keep the setup, type a name in *Profile* and click *Save*. Next time, choose the name and click *Load*: this
connects all devices and sets everything again, without moving the telescope. An alignment on the stars or a correction is not saved, so do
that again after loading. Profiles are
files in the folder ``.openpogs/profiles`` in your home folder.

Adding hardware support
-----------------------
To connect hardware devices you need to install the drivers and Python packages for each device. The models are
listed by ``openpogs.Mount.supported_models()`` and ``openpogs.Camera.supported_models()``.

`Supported hardware <https://github.com/qrbit-labs/openpogs/blob/main/docs/hardware.rst>`_ lists the devices that
have been tested and what a mount driver needs. Missing support for your hardware? `File an issue
<https://github.com/qrbit-labs/openpogs/issues>`_.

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

Cameras work with INDI CCD drivers (ZWO, QHY, …). Mounts need a driver that takes continuous, signed rates on each
axis: `Supported hardware <https://github.com/qrbit-labs/openpogs/blob/main/docs/hardware.rst>`_ lists which ones
do. The *INDI* section of ``ARCHITECTURE.md`` has the details.

**Celestron mounts.** The custom tracking mode OpenPOGS needs is in a modified ``indi_celestron_gps``, proposed to
INDI in `indilib/indi#2591 <https://github.com/indilib/indi/pull/2591>`_. Until it is part of an INDI release,
build the driver alone against the installed INDI (the ``libindi-dev`` and ``libnova-dev`` packages, see *Trying
INDI without hardware* below)::

    git clone --depth 1 -b celestron-custom-track-rate https://github.com/karampitsos/indi.git indi-celestron
    cd indi-celestron/drivers/telescope
    g++ -std=c++17 -O2 -I/usr/include/libindi celestrondriver.cpp celestrongps.cpp -lindidriver -lnova \
        -o indi_celestron_gps

Connect the hand controller (firmware 2.3 or later) by USB and start the server with this driver and your cameras'
driver::

    indiserver ./indi_celestron_gps indi_asi_ccd

Then, in another terminal, set the hand controller's serial port (OpenPOGS connects the device itself)::

    indi_setprop "Celestron GPS.DEVICE_PORT.PORT=/dev/ttyUSB0"

The mount's identity in OpenPOGS is ``'Celestron GPS'``.

``examples/indi_GUI.py`` starts the GUI with INDI devices given by their names, e.g.::

    python examples/indi_GUI.py --coarse "ZWO CCD ASI120MM Mini" --mount "Mount name" --location 37.98 23.73 100

Its ``--help`` describes the options and how to try it with INDI's CCD simulator and the SatTrack Mount Simulator.

Trying INDI without hardware
^^^^^^^^^^^^^^^^^^^^^^^^^^^^
INDI's CCD simulator and the SatTrack Mount Simulator (an INDI driver of an alt-az mount with signed axis rates,
from `qrbit-labs/indi-sattrack-simulator <https://github.com/qrbit-labs/indi-sattrack-simulator>`_) stand in for a
camera and a mount. On Ubuntu, starting in the folder that contains ``openpogs`` (``cd ..`` from inside it):

1. Install INDI 2 with its simulators and development files. OpenPOGS is tested with INDI 2.2.6 from the INDI
   project's PPA; the older INDI in Ubuntu's own archive hasn't been tried::

       sudo add-apt-repository ppa:mutlaqja/ppa
       sudo apt install indi-bin libindi-dev libnova-dev cmake

2. Get and build the SatTrack Mount Simulator, next to the ``openpogs`` folder::

       git clone https://github.com/qrbit-labs/indi-sattrack-simulator.git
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

   The Mount and Coarse Cam buttons say *Connected*, the Status panel shows the mount's position, and selecting
   *Coarse* under the live view shows the CCD simulator's images: sky background and noise, because INDI's CCD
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
   minute). The *INDI* section of ``ARCHITECTURE.md`` describes the simulators.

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
   - To see the satellite itself in KStars, track a real one (``satellite_pass.py``, see
     `Tracking a real satellite`_) and give KStars the same TLE and the same time.

ASCOM Alpaca cameras and mounts
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
Use ``model='alpaca'`` for devices controlled over `ASCOM Alpaca <https://ascom-standards.org>`_, ASCOM's network
protocol: devices with Alpaca built in (e.g. the Pegasus Astro NYX mounts), and Windows ASCOM drivers made available
on the network by ASCOM Remote. No extra Python packages are needed.

The identity is the device number (or name) on the Alpaca server, then the server: ``'0@192.168.1.20:11111'``.
Without ``device@``, device 0 is used; without ``:port``, port 11111. To find Alpaca servers on your network::

    python -c "from openpogs.hardware.alpaca_client import discover; print(discover())"

Mounts must support ``MoveAxis`` on both axes and be in alt-az mode; OpenPOGS reads the allowed rates from
``AxisRates``. Cameras are any Alpaca camera; images are transferred with the binary ImageBytes format. See the
*Alpaca* section of ``ARCHITECTURE.md`` for details.

``examples/alpaca_GUI.py`` starts the GUI with Alpaca devices given by their numbers or names, e.g.::

    python examples/alpaca_GUI.py --server 192.168.1.20:11111 --mount 0 --coarse 0 --fine 1 --location 37.98 23.73 100

Before relying on a mount or camera, check what it reports and how fast it answers with
``tests/regression/alpaca_check.py`` (``--help`` for the options); ``--move`` also checks that the mount moves
at the commanded rates and in the right direction.

Trying Alpaca without hardware
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
In real use, the Alpaca server belongs to the hardware (a mount with Alpaca built in, or ASCOM Remote on Windows)
and OpenPOGS is its client. To try OpenPOGS without hardware, its tests include an Alpaca simulator server that
stands in for the hardware: it serves OpenPOGS' simulated mount and satellite cameras as Alpaca devices, so nothing
needs installing, and no Windows. From the ``openpogs`` folder:

1. Start the simulator server. It serves a simulated mount (telescope 0) and simulated coarse and fine cameras
   (camera 0 and 1), which draw the stars (and, with ``--tle``, a satellite) where the mount points, as seen from
   Athens (``--location`` to change)::

       python tests/alpaca_sim_server.py

2. In another terminal, start the GUI with them::

       python examples/alpaca_GUI.py --mount 0 --coarse 0 --fine 1 --location 37.98 23.73 100 --plate-scales 40.6 0.6

   The hardware buttons say *Connected*, the Status panel shows the mount's position, and selecting *Coarse* under
   the live view shows the stars. Move the mount with *Manual control*, and the stars move with it. The server
   draws a satellite at its real position, so to track one this way it has to be passing over your location.

3. To track a simulated satellite pass over Alpaca from open loop to fine tracking, and run the Alpaca tests::

       python tests/regression/closed_loop_sim.py --mount alpaca --cameras alpaca
       python -m unittest tests.test_alpaca

4. Optionally, test against ASCOM's own Alpaca simulators: download ``ascom.alpaca.simulators.linux-x64.tar.xz``
   from `ASCOM.Alpaca.Simulators <https://github.com/ASCOMInitiative/ASCOM.Alpaca.Simulators/releases>`_ (tested
   with v0.5.0; there are Windows and macOS builds too), unpack it and run the tests with it::

       export ASCOM_ALPACA_SIMULATORS=$PWD/../ascom.alpaca.simulators.linux-x64/ascom.alpaca.simulators
       python -m unittest tests.test_alpaca.TestAscomSimulators

   The tests start it on a free port with its telescope in alt-az mode, in a temporary folder.

Simulated mount and cameras
^^^^^^^^^^^^^^^^^^^^^^^^^^^
Use ``model='sim'`` to try OpenPOGS without hardware: a simulated mount (any identity) and cameras (identity
``'coarse'``, ``'fine'`` or ``'star'``) that draw the target satellite and the stars where the mount points. No extra
packages are needed. The cameras are connected to the System's mount, location and target with
``openpogs.hardware.simulated.attach(system)``, and a pass is flown at any time with the simulation clock, so this is
done from a script. ``examples/sim_pass.py`` sets up a simulated pass and starts the GUI; click *Start Tracking* to
track it::

    python examples/sim_pass.py

See also ``tests/regression/closed_loop_sim.py`` and the *Simulator* section of ``ARCHITECTURE.md``.

Tracking a real satellite
^^^^^^^^^^^^^^^^^^^^^^^^^
``examples/satellite_pass.py`` is ``sim_pass.py`` with a real satellite: it reads the satellite's TLE from a file,
finds its next pass over Athens higher than 30 degrees in the next 24 hours, and sets the simulation clock to a
minute before it, so you don't wait for the pass. The cameras are simulated; the mount too, or with
``--indi-mount``, an INDI mount. Get the TLE file from CelesTrak, e.g. the space stations::

    curl -o stations.tle "https://celestrak.org/NORAD/elements/gp.php?GROUP=stations&FORMAT=tle"
    python examples/satellite_pass.py --tle stations.tle --satellite "ISS (ZARYA)"

The script prints the pass and the simulated time it starts at, e.g.::

    Next pass of ISS (ZARYA): 2026-10-19 02:55:53 to 02:57:53 UTC, highest 35 degrees at azimuth 327.
    The simulation clock starts at 2026-10-19 02:54:53 UTC.

Click *Start Tracking* within a minute, as with ``sim_pass.py``. A TLE file has each satellite's name on the line
before its two TLE lines; without ``--satellite`` the first one is used.

To show the satellite in KStars as well (with the SatTrack Mount Simulator, see step 6 of
`Trying INDI without hardware`_):

- The satellite must be in KStars' satellite list. On the *Satellites* page of KStars' settings, turn *Show
  satellites* on, turn *Show only visible satellites* off (to see it in daylight and in the Earth's shadow too), and
  select the satellite; *Update TLEs* downloads the current TLEs of KStars' groups from CelesTrak. To use your own
  TLE file, add a group to ``~/.local/share/kstars/satellites.dat`` with the group's name and the file's name (with
  nothing after the second ``;``, KStars keeps your file instead of downloading it), put the file in the same
  folder, restart KStars and select the satellite::

      My satellites;my-satellites.tle;

- KStars must show the simulated time: set its clock (*Time → Set Time...*) to the time the script prints.
- So that KStars draws the telescope there too, the SatTrack Mount Simulator must use KStars' time for its RA/Dec:
  in KStars' *INDI Control Panel*, on the mount's *Simulation* tab, turn on *Use clients' TIME_UTC for RA/Dec*
  (``SIM_OPTIONS.USE_CLIENT_TIME``). KStars sends its time to the mount whenever its clock is set.

The satellite and the telescope marker then move together across KStars' sky map. They don't sit exactly on top
of each other: KStars' clock is set by hand to the second, and KStars draws a satellite a few seconds behind where
it is, while a low satellite crosses about a degree of sky per second.

Choosing the satellite in KStars
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
OpenPOGS can take its target from KStars: right-click a satellite on the sky map and pick *Track satellite*. For
this, OpenPOGS shows itself to KStars as an INDI mount called *OpenPOGS*, so it works with every mount OpenPOGS can
drive, INDI or not. Tested with KStars 3.8.6 and simulated mounts; not yet with a telescope.

1. Start OpenPOGS and click *Open KStars*. On Linux this opens KStars and connects it. On other systems, open KStars
   yourself, and in its *Device Manager*, *Add Host* with ``localhost`` and port 7630, and *Connect*.
2. Check the location. If OpenPOGS has none, it takes the one of KStars and asks if it is right. If they differ, it asks
   which one to use. Then align the telescope in OpenPOGS as usual.
3. In KStars, show the satellites and update their TLEs (see `Tracking a real satellite`_). If KStars' clock is wrong,
   OpenPOGS says so, and *Correct KStars' clock* sets it. Tracking always uses the clock of the computer, not KStars'.
4. Zoom in on the satellite, right-click it, and pick *OpenPOGS → Track satellite*. If the menu is of a star or galaxy
   next to it, zoom in further or pause KStars' clock while you click.

To try it without a telescope, run a simulated pass over Athens, click *Open KStars*, and then *Correct KStars'
clock*, which sets it to the simulation's::

    python examples/satellite_pass.py --tle stations.tle --wait 120 --kstars --kstars-auto-start

In your own script, start ``openpogs.kstars.KStarsServer(system)`` and pass it to the GUI as ``kstars``. With
``--kstars`` the examples do this at once, without waiting for a click on *Open KStars*.

OpenPOGS finds the current or next pass above 10 degrees and sets it as the target; click *Start Tracking* in
OpenPOGS to track it. With ``--kstars-auto-start``, *Track satellite* also starts tracking, **which moves the mount
at once**, unless the pass starts more than 30 minutes from now. *Abort* in the same menu stops OpenPOGS.

- KStars has no TLE for satellites with catalogue numbers that don't fit in one, so OpenPOGS refuses those.
- Don't send GoTos to the mount from KStars while OpenPOGS tracks. It is simplest to connect KStars only to OpenPOGS,
  not to the mount's own INDI server.
- INDI has no passwords, so OpenPOGS only accepts connections from the same computer. ``KStarsServer(host=...)``
  changes that; whoever can reach the port can then move the telescope.

Receiver: National Instruments DAQ
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
Use ``model='ni_daq'``. You will need both the NI-DAQmx drivers from National Instruments and the ``nidaqmx`` Python
package (``pip install nidaqmx``). The identity is ``'device/input'``, e.g. ``'Dev1/ai1'`` for analog input 1 of
device Dev1; only differential input is supported.

If problems arise
-----------------
Please get in touch by `filing an issue <https://github.com/qrbit-labs/openpogs/issues>`_.
