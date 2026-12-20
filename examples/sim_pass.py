"""
Track a simulated satellite pass in the GUI
===========================================

No hardware needed: a simulated mount and coarse and fine cameras (model 'sim') follow a made-up ISS-like pass
over Athens. Run this script, then click Start Tracking in the GUI. Select Coarse (CCL) or Fine (FCL) under the live
view to watch the cameras, and the Status panel to follow the mode: open loop (OL), then coarse camera (CCL), then
fine camera (FCL).

The simulation clock starts WAIT seconds before the pass and runs at real speed, and the mount starts pointing at
the start of the pass. Click Start Tracking within WAIT seconds: tracking then waits for the pass. If you click
during the pass, the mount first slews to the satellite and tracking starts from there, with a larger error at
first; after the end of the pass there is nothing left to track. The pass lasts DURATION seconds around its
culmination (58 degrees). To run it again, restart the script.

So that the cameras have something to correct, the mount is misaligned, the satellite runs ahead of its TLE and
the fine camera is off the mount axis (see ERRORS; set them to zero for a perfect system). See the Simulator section
of ARCHITECTURE.md for what the simulation includes.

With --indi-mount, the mount is an INDI device instead, e.g. the SatTrack Mount Simulator (see "Trying INDI without
hardware" in docs/installation.rst); the cameras stay simulated and draw the satellite and stars where that mount
reports it points, so OpenPOGS tracks the pass through INDI::

    python sim_pass.py --indi-mount "SatTrack Mount Simulator" --server localhost:7625

OpenPOGS then slews the mount to the start of the pass when you click Start Tracking. The mount misalignment error
isn't used, because the cameras follow the mount's reported position; the other two errors are.
"""
import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from astropy.time import Time

import openpogs
from openpogs.hardware.simulated import attach
from openpogs.sim.clock import clock

# A made-up ISS-like orbit and an observer in Athens
TLE = ('1 25544U 98067A   26290.50000000  .00010000  00000+0  18000-3 0  9990',
       '2 25544  51.6400 120.0000 0004000  90.0000 270.0000 15.50000000400000')
LOCATION = (37.98, 23.73, 100)  # Latitude, longitude (degrees) and height (m)
CULMINATION = datetime(2026, 10, 17, 7, 35, 30, tzinfo=timezone.utc)
DURATION = 120  # Seconds of the pass to track, centred on the culmination
WAIT = 60  # Seconds from starting the script to the start of the pass

# Deliberate errors
ERRORS = {
    'mount_sky_offset': (180 / 3600, -360 / 3600),  # Degrees (alt, az): where the mount points minus its encoders
    'tle_time_offset': 0.2,  # Seconds: the satellite is ahead of its TLE
    'fine_boresight_offset': (20, -15),  # Arcseconds (alt, az): fine camera not parallel to the mount axis
}

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('--indi-mount', metavar='NAME', help='INDI device name of a mount to use instead of the '
                    'simulated one')
parser.add_argument('--server', help='INDI server host:port for --indi-mount (default localhost:7624)')
args = parser.parse_args()

start = CULMINATION - timedelta(seconds=DURATION / 2)
clock.set_time(start - timedelta(seconds=WAIT))
with clock.patch_astropy():  # pypogs uses the simulation clock too
    system = openpogs.System()
    try:
        system.alignment.set_location_lat_lon(*LOCATION)
        system.alignment.set_alignment_enu()
        system.target.set_target_from_tle(TLE)
        system.target.start_time = start
        system.target.end_time = start + timedelta(seconds=DURATION)

        if args.indi_mount:
            name = args.indi_mount if args.server is None else '{}@{}'.format(args.indi_mount, args.server)
            system.add_mount(model='indi', identity=name)  # Slewed to the start of the pass by Start Tracking
        else:
            mount = system.add_mount(model='sim', identity='mount')
            mount.sky_offset = ERRORS['mount_sky_offset']
            mount.set_position(*system.get_alt_az_of_target(Time(start))[0])  # Pointing at the start of the pass
        coarse = system.add_coarse_camera(model='sim', identity='coarse')
        fine = system.add_fine_camera(model='sim', identity='fine')
        fine.size_readout = (640, 480)  # 6.4 x 4.8 arcminutes in the middle, for speed
        fine.boresight_offset = ERRORS['fine_boresight_offset']
        for camera in (coarse, fine):
            camera.tle_time_offset = ERRORS['tle_time_offset']
        attach(system)  # The cameras draw what the System's mount points at: its target and the stars

        openpogs.GUI(system, 500)
    finally:
        system.deinitialize()
        clock.reset()
