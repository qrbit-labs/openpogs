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

With --tle, the satellite is a real one instead: the script finds its next pass over LOCATION higher than --min-alt
(default 30 degrees) in the next 24 hours, prints it, and runs at the real time. Click Start Tracking any time
before the pass; tracking waits for it. A TLE file has the satellite's name on the line before its two TLE lines,
as CelesTrak gives them, e.g. https://celestrak.org/NORAD/elements/gp.php?GROUP=stations&FORMAT=tle::

    python sim_pass.py --tle stations.tle --satellite "ISS (ZARYA)"

A planetarium such as KStars, given the same TLE, then shows the satellite where OpenPOGS tracks it (see "Trying
INDI without hardware" in docs/installation.rst).
"""
import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from astropy.time import Time

import pypogs
from pypogs.hardware.simulated import attach
from pypogs.sim.clock import clock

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


def read_tle(path, name=None):
    """(line 1, line 2) of the satellite called name in a TLE file, or of the first one if name is None."""
    lines = [line.rstrip() for line in Path(path).read_text().splitlines() if line.strip()]
    for i in range(len(lines) - 1):
        if lines[i].startswith('1 ') and lines[i + 1].startswith('2 '):
            found = lines[i - 1].strip() if i > 0 and not lines[i - 1].startswith(('1 ', '2 ')) else ''
            if name is None or found.lower() == name.lower():
                return found, (lines[i], lines[i + 1])
    sys.exit('No satellite {!r} in {}'.format(name, path) if name else 'No TLE in {}'.format(path))


def next_culmination(tle, min_alt):
    """Time (datetime, UTC) and altitude of the next culmination over LOCATION higher than min_alt, within a day."""
    from skyfield.api import load, wgs84, EarthSatellite
    ts = load.timescale()
    satellite, site = EarthSatellite(*tle, ts=ts), wgs84.latlon(*LOCATION)
    now = ts.now()
    times, events = satellite.find_events(site, now, ts.tt_jd(now.tt + 1), altitude_degrees=min_alt)
    for t, event in zip(times, events):
        if event == 1:  # Culmination
            alt, az, _ = (satellite - site).at(t).altaz()
            return t.utc_datetime(), alt.degrees, az.degrees
    sys.exit('No pass higher than {} degrees in the next 24 hours'.format(min_alt))


parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('--indi-mount', metavar='NAME', help='INDI device name of a mount to use instead of the '
                    'simulated one')
parser.add_argument('--server', help='INDI server host:port for --indi-mount (default localhost:7624)')
parser.add_argument('--tle', metavar='FILE', help="TLE file of a real satellite: track its next pass, at the real "
                    "time, instead of the made-up one")
parser.add_argument('--satellite', metavar='NAME', help='satellite in the --tle file (default: the first)')
parser.add_argument('--min-alt', type=float, default=30, help='lowest culmination for --tle, degrees (default 30)')
args = parser.parse_args()

if args.tle:
    name, TLE = read_tle(args.tle, args.satellite)
    culmination, peak_alt, peak_az = next_culmination(TLE, args.min_alt)
    start = culmination - timedelta(seconds=DURATION / 2)
    print('Next pass of {}: {:%H:%M:%S} to {:%H:%M:%S} UTC, highest {:.0f} degrees at azimuth {:.0f}'.format(
        name or 'the satellite', start, start + timedelta(seconds=DURATION), peak_alt, peak_az))
else:
    start = CULMINATION - timedelta(seconds=DURATION / 2)
    clock.set_time(start - timedelta(seconds=WAIT))
with clock.patch_astropy():  # pypogs uses the simulation clock too
    system = pypogs.System()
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
            # Pointing at the start of the pass (with --tle, the satellite may still be below the horizon now)
            mount.set_position(*system.get_alt_az_of_target(Time(start))[0])
        coarse = system.add_coarse_camera(model='sim', identity='coarse')
        fine = system.add_fine_camera(model='sim', identity='fine')
        fine.size_readout = (640, 480)  # 6.4 x 4.8 arcminutes in the middle, for speed
        fine.boresight_offset = ERRORS['fine_boresight_offset']
        for camera in (coarse, fine):
            camera.tle_time_offset = ERRORS['tle_time_offset']
        attach(system)  # The cameras draw what the System's mount points at: its target and the stars

        pypogs.GUI(system, 500)
    finally:
        system.deinitialize()
        clock.reset()
