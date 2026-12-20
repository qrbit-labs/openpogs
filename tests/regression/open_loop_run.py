"""Run open-loop tracking of a simulated satellite pass against the simulated Celestron mount.

Used by compare_open_loop.py, which runs it once per code version in a separate process (so that two versions of the
package can be compared). Not meant to be run on its own, but it can be:

    python tests/regression/open_loop_run.py CODE_ROOT OUT_DIR START_UTC DURATION_S

CODE_ROOT is the folder containing the package to test: openpogs, or pypogs for the reference code. The computer's
clock is shifted so that tracking starts at START_UTC (simulated time), and the control loop's CSV log is written to
OUT_DIR.
"""

import importlib
import logging
import sys
from pathlib import Path
from time import sleep
from unittest import mock

code_root, out_dir, start_utc, duration = sys.argv[1], Path(sys.argv[2]), sys.argv[3], float(sys.argv[4])
sys.path.insert(0, code_root)
sys.path.insert(1, str(Path(__file__).resolve().parent.parent))  # tests/, for fake_nexstar
logging.disable(logging.INFO)

from astropy.time import Time
from astropy import units as u
# The reference code predates the rename from pypogs to openpogs
pogs = importlib.import_module('openpogs' if (Path(code_root) / 'openpogs').is_dir() else 'pypogs')
from fake_nexstar import FakeNexStar, fake_comports

assert Path(pogs.__file__).resolve().is_relative_to(Path(code_root).resolve()), pogs.__file__

# A made-up ISS-like orbit (epoch 2026-10-17 12:00 UTC) and an observer in Athens
TLE = ('1 25544U 98067A   26290.50000000  .00010000  00000+0  18000-3 0  9990',
       '2 25544  51.6400 120.0000 0004000  90.0000 270.0000 15.50000000400000')
LOCATION = (37.98, 23.73, 100)  # lat (deg), lon (deg), height (m)

start = Time(start_utc)
system = pogs.System()
system.alignment.set_location_lat_lon(*LOCATION)
system.alignment.set_alignment_enu()  # Mount level and pointing north at zero azimuth
system.target.set_target_from_tle(TLE)
system.target.end_time = start + duration * u.s
system.control_loop_thread.data_folder = out_dir

# Start with the mount on the target, so the control loop doesn't slew first
alt, azi = system.get_alt_az_of_target(start)[0]
FakeNexStar.reset(alt=alt, azi=azi, real_time=True)

with mock.patch('serial.Serial', FakeNexStar), mock.patch('serial.tools.list_ports.comports', fake_comports):
    system.add_mount(model='celestron', identity=0)
    # Shift the clock pypogs reads (astropy Time.now) so that now is the simulated start time
    real_now = Time.now
    offset = start - real_now()
    with mock.patch.object(Time, 'now', classmethod(lambda cls: real_now() + offset)):
        system.start_tracking()
        sleep(1)
        while system.control_loop_thread.is_running:
            sleep(0.2)
    system.deinitialize()

csv_files = sorted(out_dir.glob('*_ControlLoopThread.csv'))
assert len(csv_files) == 1, csv_files
print(csv_files[0])
