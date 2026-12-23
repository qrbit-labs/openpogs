"""
Run the GUI with INDI devices
=============================

Start an INDI server with your devices' drivers first, then give this script the INDI device names (as shown by
your INDI client, e.g. KStars, or by ``indi_getprop``)::

    indiserver indi_asi_ccd
    python indi_GUI.py --coarse "ZWO CCD ASI120MM Mini" --fine "ZWO CCD ASI662MC" --location 37.98 23.73 100

Each device is optional; add the others in the GUI's hardware windows (model ``indi``, identity the device name or
``'Device name@host:port'``). Set the cameras' plate scale and other settings there too.

The mount needs an INDI driver whose TELESCOPE_TRACK_RATE sets continuous, signed axis rates; docs/hardware.rst
lists which drivers do, and the INDI section of ARCHITECTURE.md explains why.

To try it without hardware, use INDI's CCD simulator and the SatTrack Mount Simulator (built separately from
qrbit-labs/indi-sattrack-simulator; see "Trying INDI without hardware" in docs/installation.rst)::

    indiserver indi_simulator_ccd /path/to/indi_sattrack_simulator
    python indi_GUI.py --coarse "CCD Simulator" --mount "SatTrack Mount Simulator" --location 37.98 23.73 100

If indiserver stops with "bind: Address already in use", another INDI server is running: start this one with its
own port and socket (indiserver -p 7625 -u /tmp/openpogs-indi.sock ...) and add --server localhost:7625.

With --kstars, satellites can be chosen in KStars: connect it to localhost port 7630, right-click a satellite and pick
OpenPOGS > Track satellite. See "Choosing the satellite in KStars" in docs/installation.rst.

KStars can watch the mount at the same time, as a second client of the same INDI server; see step 6 of "Trying INDI
without hardware" in docs/installation.rst.
"""
import argparse
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import openpogs
from openpogs.kstars import KStarsServer

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('--server', help='INDI server host:port (default localhost:7624)')
parser.add_argument('--mount', help='INDI device name of the mount')
parser.add_argument('--coarse', help='INDI device name of the coarse camera (also used as the star camera)')
parser.add_argument('--fine', help='INDI device name of the fine camera')
parser.add_argument('--location', nargs=3, type=float, metavar=('LAT', 'LON', 'HEIGHT'),
                    help='latitude and longitude (degrees) and height (m) of the telescope')
parser.add_argument('--kstars', nargs='?', type=int, const=7630, metavar='PORT',
                    help="take satellites from KStars: its Track satellite sets the target (port default 7630)")
parser.add_argument('--kstars-auto-start', action='store_true',
                    help='with --kstars, Track satellite in KStars also starts tracking, which moves the mount')
args = parser.parse_args()


def add(add_device, name):
    """Add an INDI device; if it can't be reached, say so and leave it for the GUI's hardware window."""
    identity = name if args.server is None else '{}@{}'.format(name, args.server)
    try:
        return add_device(model='indi', identity=identity)
    except Exception as err:
        print('Could not connect to {!r}: {}. Add it in the GUI once the INDI server and device are '
              'available.'.format(identity, err))


system = openpogs.System()
kstars = None
try:
    if args.location:
        system.alignment.set_location_lat_lon(*args.location)
    if args.mount:
        add(system.add_mount, args.mount)
    if args.coarse and add(system.add_coarse_camera, args.coarse):
        system.add_star_camera_from_coarse()
    if args.fine:
        add(system.add_fine_camera, args.fine)

    if args.kstars is not None:
        kstars = KStarsServer(system, port=args.kstars, auto_start=args.kstars_auto_start)
        kstars.start()

    openpogs.GUI(system, 500, kstars=kstars)
finally:
    if kstars is not None:
        kstars.stop()
    system.deinitialize()
