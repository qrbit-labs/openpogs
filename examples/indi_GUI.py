"""
Run the GUI with INDI devices
=============================

Start an INDI server with your devices' drivers first, then give this script the INDI device names (as shown by
your INDI client, e.g. KStars, or by ``indi_getprop``)::

    indiserver indi_asi_ccd
    python indi_GUI.py --coarse "ZWO CCD ASI120MM Mini" --fine "ZWO CCD ASI662MC" --location 37.98 23.73 100

Each device is optional; add the others in the GUI's hardware windows (model ``indi``, identity the device name or
``'Device name@host:port'``). Set the cameras' plate scale and other settings there too.

The mount needs an INDI driver whose TELESCOPE_TRACK_RATE sets signed axis rates; INDI's standard mount drivers
can't do the continuous rate control that tracking needs (see the INDI section of ARCHITECTURE.md).

To try it without hardware, use INDI's CCD simulator and the SatTrack Mount Simulator (built separately from
qrbit-labs/indi-sattrack-simulator; see "Trying INDI without hardware" in docs/installation.rst)::

    indiserver indi_simulator_ccd /path/to/indi_sattrack_simulator
    python indi_GUI.py --coarse "CCD Simulator" --mount "SatTrack Mount Simulator" --location 37.98 23.73 100

If indiserver stops with "bind: Address already in use", another INDI server is running: start this one with its
own port and socket (indiserver -p 7625 -u /tmp/openpogs-indi.sock ...) and add --server localhost:7625.
"""
import argparse
import sys
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parent.parent))

import pypogs

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('--server', default='localhost:7624', help='INDI server host:port (default localhost:7624)')
parser.add_argument('--mount', help='INDI device name of the mount')
parser.add_argument('--coarse', help='INDI device name of the coarse camera (also used as the star camera)')
parser.add_argument('--fine', help='INDI device name of the fine camera')
parser.add_argument('--location', nargs=3, type=float, metavar=('LAT', 'LON', 'HEIGHT'),
                    help='latitude and longitude (degrees) and height (m) of the telescope')
args = parser.parse_args()

system = pypogs.System()
try:
    if args.location:
        system.alignment.set_location_lat_lon(*args.location)
    if args.mount:
        system.add_mount(model='indi', identity='{}@{}'.format(args.mount, args.server))
    if args.coarse:
        system.add_coarse_camera(model='indi', identity='{}@{}'.format(args.coarse, args.server))
        system.add_star_camera_from_coarse()
    if args.fine:
        system.add_fine_camera(model='indi', identity='{}@{}'.format(args.fine, args.server))

    pypogs.GUI(system, 500)
finally:
    system.deinitialize()
