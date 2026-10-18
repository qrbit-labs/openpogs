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

KStars can watch the mount at the same time, as a second client of the same INDI server; see step 6 of "Trying INDI
without hardware" in docs/installation.rst.
"""
import argparse
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pypogs

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('--server', help='INDI server host:port (default localhost:7624)')
parser.add_argument('--mount', help='INDI device name of the mount')
parser.add_argument('--coarse', help='INDI device name of the coarse camera (also used as the star camera)')
parser.add_argument('--fine', help='INDI device name of the fine camera')
parser.add_argument('--location', nargs=3, type=float, metavar=('LAT', 'LON', 'HEIGHT'),
                    help='latitude and longitude (degrees) and height (m) of the telescope')
args = parser.parse_args()


def add(add_device, name):
    """Add an INDI device; if it can't be reached, say so and leave it for the GUI's hardware window."""
    identity = name if args.server is None else '{}@{}'.format(name, args.server)
    try:
        return add_device(model='indi', identity=identity)
    except Exception as err:
        print('Could not connect to {!r}: {}. Add it in the GUI once the INDI server and device are '
              'available.'.format(identity, err))


system = pypogs.System()
try:
    if args.location:
        system.alignment.set_location_lat_lon(*args.location)
    if args.mount:
        add(system.add_mount, args.mount)
    if args.coarse and add(system.add_coarse_camera, args.coarse):
        system.add_star_camera_from_coarse()
    if args.fine:
        add(system.add_fine_camera, args.fine)

    pypogs.GUI(system, 500)
finally:
    system.deinitialize()
