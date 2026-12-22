"""
Run the GUI with ASCOM Alpaca devices
=====================================

Give this script the Alpaca server and the device numbers (or names) of your mount and cameras on it, e.g. a
Pegasus Astro NYX mount, or cameras made available on the network by ASCOM Remote::

    python alpaca_GUI.py --server 192.168.1.20:11111 --mount 0 --coarse 0 --fine 1 --location 37.98 23.73 100

Each device is optional; add the others in the GUI's hardware windows (model ``alpaca``, identity
``'device@host:port'``, e.g. ``0@192.168.1.20:11111``). Set the cameras' plate scale and other settings there too.
To find Alpaca servers on the network::

    python -c "from openpogs.hardware.alpaca_client import discover; print(discover())"

The mount must support MoveAxis on both axes (CanMoveAxis) and be in alt-az mode; OpenPOGS reads the allowed rates
from AxisRates. See the Alpaca section of ARCHITECTURE.md.

To try it without hardware, start the Alpaca simulator server (a test tool that serves OpenPOGS' simulated mount and
cameras as Alpaca devices) in another terminal, from the openpogs folder (see "Trying Alpaca without hardware" in
docs/installation.rst)::

    python tests/alpaca_sim_server.py
    python examples/alpaca_GUI.py --mount 0 --coarse 0 --fine 1 --location 37.98 23.73 100 --plate-scales 40.6 0.6
"""
import argparse
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import openpogs

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('--server', default='localhost:11111', help='Alpaca server host:port (default localhost:11111)')
parser.add_argument('--mount', help='device number or name of the mount (an Alpaca telescope)')
parser.add_argument('--coarse', help='device number or name of the coarse camera (also used as the star camera)')
parser.add_argument('--fine', help='device number or name of the fine camera')
parser.add_argument('--location', nargs=3, type=float, metavar=('LAT', 'LON', 'HEIGHT'),
                    help='latitude and longitude (degrees) and height (m) of the telescope')
parser.add_argument('--plate-scales', nargs=2, type=float, metavar=('COARSE', 'FINE'),
                    help='plate scales of the coarse and fine cameras in arcseconds per pixel')
args = parser.parse_args()


def add(add_device, device):
    """Add an Alpaca device; if it can't be reached, say so and leave it for the GUI's hardware window."""
    identity = '{}@{}'.format(device, args.server)
    try:
        return add_device(model='alpaca', identity=identity)
    except Exception as err:
        print('Could not connect to {!r}: {}. Add it in the GUI once the Alpaca server and device are '
              'available.'.format(identity, err))


system = openpogs.System()
try:
    if args.location:
        system.alignment.set_location_lat_lon(*args.location)
    if args.mount is not None:
        add(system.add_mount, args.mount)
    if args.coarse is not None:
        coarse = add(system.add_coarse_camera, args.coarse)
        if coarse is not None:
            if args.plate_scales:
                coarse.plate_scale = args.plate_scales[0]
            system.add_star_camera_from_coarse()
    if args.fine is not None:
        fine = add(system.add_fine_camera, args.fine)
        if fine is not None and args.plate_scales:
            fine.plate_scale = args.plate_scales[1]

    openpogs.GUI(system, 500)
finally:
    system.deinitialize()
