"""
Track the next pass of a real satellite in the GUI
==================================================

Like sim_pass.py, but with a real satellite: the script reads its TLE from a file, finds its next pass over Athens
(higher than MIN_ALT, in the next 24 hours) and sets the simulation clock to WAIT seconds before it, so you don't
wait for the pass. The mount and cameras are simulated as in sim_pass.py; with --indi-mount, the mount is an INDI
device, e.g. the SatTrack Mount Simulator. Run this script, then click Start Tracking in the GUI.

Get the TLE file from CelesTrak, for example the space stations::

    curl -o stations.tle "https://celestrak.org/NORAD/elements/gp.php?GROUP=stations&FORMAT=tle"
    python satellite_pass.py --tle stations.tle --satellite "ISS (ZARYA)"

Each satellite's name is on the line before its two TLE lines; without --satellite the first one is used. To show
the satellite in KStars as well, see "Tracking a real satellite" in docs/installation.rst.

With --kstars, no target is set: choose the satellite in KStars, see "Choosing the satellite in KStars" there. Open
KStars first, with Athens as its location: this script then sets KStars' clock to the simulation clock (on Linux).
"""
import argparse
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from astropy.time import Time

import openpogs
from openpogs.kstars import KStarsServer
from openpogs.hardware.simulated import attach
from openpogs.sim.clock import clock

LOCATION = (37.98, 23.73, 100)  # Latitude, longitude (degrees) and height (m): Athens
TIME_ZONE = 'Europe/Athens'  # Of LOCATION, for KStars' clock
MIN_ALT = 30  # Degrees: the lowest culmination of a pass to track
DURATION = 120  # Seconds of the pass to track, centred on the culmination
WAIT = 60  # Seconds from starting the script to the start of the pass (--wait)

# Deliberate errors, as in sim_pass.py
ERRORS = {
    'mount_sky_offset': (180 / 3600, -360 / 3600),  # Degrees (alt, az): where the mount points minus its encoders
    'tle_time_offset': 0.2,  # Seconds: the satellite is ahead of its TLE
    'fine_boresight_offset': (20, -15),  # Arcseconds (alt, az): fine camera not parallel to the mount axis
}


def read_tle(path, name=None):
    """Name and (line 1, line 2) of the satellite called name in a TLE file, or of the first one if name is None."""
    lines = [line.rstrip() for line in Path(path).read_text().splitlines() if line.strip()]
    for i in range(len(lines) - 1):
        if lines[i].startswith('1 ') and lines[i + 1].startswith('2 '):
            found = lines[i - 1].strip() if i > 0 and not lines[i - 1].startswith(('1 ', '2 ')) else ''
            if name is None or found.lower() == name.lower():
                return found, (lines[i], lines[i + 1])
    sys.exit('No satellite {!r} in {}'.format(name, path) if name else 'No TLE in {}'.format(path))


def next_culmination(tle):
    """Time (UTC datetime), altitude and azimuth of the next culmination over LOCATION higher than MIN_ALT."""
    from skyfield.api import load, wgs84, EarthSatellite
    ts = load.timescale()
    satellite, site = EarthSatellite(*tle, ts=ts), wgs84.latlon(*LOCATION)
    now = ts.now()
    times, events = satellite.find_events(site, now, ts.tt_jd(now.tt + 1), altitude_degrees=MIN_ALT)
    for t, event in zip(times, events):
        if event == 1:  # Culmination
            alt, az, _ = (satellite - site).at(t).altaz()
            return t.utc_datetime(), alt.degrees, az.degrees
    sys.exit('No pass higher than {} degrees in the next 24 hours'.format(MIN_ALT))


def set_kstars_clock(time):
    """Set the clock of a running KStars, over D-Bus, so that it shows the satellite where the simulation has it."""
    local = time.astimezone(ZoneInfo(TIME_ZONE))
    command = ['gdbus', 'call', '--session', '--dest', 'org.kde.kstars', '--object-path', '/KStars', '--method',
               'org.kde.kstars.setLocalTime', *(str(value) for value in local.timetuple()[:6])]
    try:
        subprocess.run(command, check=True, capture_output=True, timeout=5)
        print("KStars' clock is set to the simulation clock.")
    except (OSError, subprocess.SubprocessError):
        print("Could not set KStars' clock: is KStars open? Without it, KStars shows the satellite in another place.")


parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('--tle', metavar='FILE', required=True, help='TLE file of the satellite')
parser.add_argument('--satellite', metavar='NAME', help='satellite in the TLE file (default: the first)')
parser.add_argument('--indi-mount', metavar='NAME', help='INDI device name of a mount to use instead of the '
                    'simulated one')
parser.add_argument('--server', help='INDI server host:port for --indi-mount (default localhost:7624)')
parser.add_argument('--wait', type=float, default=WAIT, metavar='SECONDS',
                    help='time from starting the script to the start of the pass (default %(default)s)')
parser.add_argument('--kstars', nargs='?', type=int, const=7630, metavar='PORT',
                    help="take satellites from KStars: its Track satellite sets the target (port default 7630)")
parser.add_argument('--kstars-auto-start', action='store_true',
                    help='with --kstars, Track satellite in KStars also starts tracking, which moves the mount')
args = parser.parse_args()

name, tle = read_tle(args.tle, args.satellite)
culmination, peak_alt, peak_az = next_culmination(tle)
start = culmination - timedelta(seconds=DURATION / 2)
clock_start = start - timedelta(seconds=args.wait)
print('Next pass of {}: {:%Y-%m-%d %H:%M:%S} to {:%H:%M:%S} UTC, highest {:.0f} degrees at azimuth {:.0f}.\n'
      'The simulation clock starts at {:%Y-%m-%d %H:%M:%S} UTC.'.format(
          name or 'the satellite', start, start + timedelta(seconds=DURATION), peak_alt, peak_az,
          clock_start))
clock.set_time(clock_start)
if args.kstars is not None:
    set_kstars_clock(clock_start)
with clock.patch_astropy():  # pypogs uses the simulation clock too
    system = openpogs.System()
    kstars = None
    try:
        system.alignment.set_location_lat_lon(*LOCATION)
        system.alignment.set_alignment_enu()
        system.target.set_target_from_tle(tle)
        system.target.name = name
        system.target.start_time = start
        system.target.end_time = start + timedelta(seconds=DURATION)

        if args.indi_mount:
            identity = args.indi_mount if args.server is None else '{}@{}'.format(args.indi_mount, args.server)
            system.add_mount(model='indi', identity=identity)  # Slewed to the start of the pass by Start Tracking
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

        if args.kstars is not None:
            system.target.target_object = None  # KStars gives the target
            system.target.clear_start_end_time()
            kstars = KStarsServer(system, port=args.kstars, auto_start=args.kstars_auto_start)
            kstars.start()

        openpogs.GUI(system, 500, kstars=kstars)
    finally:
        if kstars is not None:
            kstars.stop()
        system.deinitialize()
        clock.reset()
