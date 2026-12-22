"""Closed-loop tracking of a simulated satellite pass, end to end, with deliberate errors.

pypogs' System tracks a pass with the simulated mount and simulated coarse and fine cameras. The mount is misaligned
and the satellite is ahead of its TLE, so open-loop tracking alone misses by several arcminutes; the coarse camera
loop (CCL) and then the fine camera loop (FCL) have to find and centre the satellite.

Reports when each mode started and the *true* pointing error of the fine camera (which only the simulation knows),
and checks that tracking reached FCL with a small error. Runs in real time.

With pypogs' default controller gains, fine tracking lags the satellite by a few arcseconds near culmination (the
integral term follows the changing rates slowly), so the check allows 10 arcsec.

With --mount indi, pypogs controls the mount through its INDI driver (IndiMount), talking to the fake INDI mount of
tests/fake_indi.py: axis rates in arcsec/s, rate reversals refused while tracking (as INDI's base class does) and
positions reported only every --indi-poll seconds. The simulated cameras draw what that mount really points at.

With --mount indi-server, pypogs controls the SatTrack Mount Simulator (a C++ INDI driver built separately,
see tests/sattrack_sim.py) through a real indiserver: INDI's own telescope base class, positions every second, and
optionally an acceleration limit (--acceleration) and a delay before rate commands take effect (--rate-delay).

With --mount alpaca, pypogs controls the mount through its Alpaca driver (AlpacaMount, MoveAxis over HTTP), talking
to the Alpaca simulator server (tests/alpaca_sim_server.py) serving the simulated mount. With --cameras alpaca, the
coarse and fine cameras are Alpaca cameras too (AlpacaCamera: exposures and ImageBytes over HTTP), served by the same
server and drawn by the simulator.

Usage:

    python tests/regression/closed_loop_sim.py [--duration SECONDS] [--mount sim|indi|indi-server|alpaca]
        [--cameras sim|alpaca] [--keep FOLDER] [--acceleration DEG_PER_S2] [--rate-delay MS]

With --keep, the control loop log and a coarse and a fine image are saved in FOLDER.
Exit status 0 if tracking reached FCL and stayed there, with a median true error under 10 arcsec in the last 5 s.
"""

import argparse
import csv
import logging
import sys
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path
from time import sleep

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
sys.path.insert(1, str(Path(__file__).resolve().parent.parent))  # tests/, for fake_indi
import openpogs
from openpogs.hardware.simulated import attach
from openpogs.sim.clock import clock
from openpogs.sim.sky import Observer, Satellite

TLE = ('1 25544U 98067A   26290.50000000  .00010000  00000+0  18000-3 0  9990',
       '2 25544  51.6400 120.0000 0004000  90.0000 270.0000 15.50000000400000')
LOCATION = (37.98, 23.73, 100)
CULMINATION = datetime(2026, 10, 17, 7, 35, 30, tzinfo=timezone.utc)  # 58 degrees, 1.6 deg/s in azimuth

# Deliberate errors
MOUNT_SKY_OFFSET = (180 / 3600, -360 / 3600)  # degrees: where the mount really points minus its encoders
TLE_TIME_OFFSET = 0.2  # seconds: the satellite is ahead of its TLE
FINE_BORESIGHT_OFFSET = (20, -15)  # arcseconds: fine camera not parallel to the mount axis


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--duration', type=float, default=60, help='seconds to track (default 60)')
    parser.add_argument('--keep', type=Path, help='folder to keep the log and images in')
    parser.add_argument('--mount', choices=('sim', 'indi', 'indi-server', 'alpaca'), default='sim',
                        help='sim: SimMount (default); indi: IndiMount with a fake INDI mount; indi-server: IndiMount '
                             'with the SatTrack Mount Simulator through indiserver; alpaca: AlpacaMount with the '
                             'simulated mount served over Alpaca')
    parser.add_argument('--cameras', choices=('sim', 'alpaca'), default='sim',
                        help='sim: SimCamera (default); alpaca: AlpacaCamera with simulated cameras served over Alpaca')
    parser.add_argument('--indi-poll', type=float, default=0.5, help='fake INDI mount position update period (s)')
    parser.add_argument('--acceleration', type=float, default=0,
                        help='indi-server: mount acceleration limit, deg/s^2 (default 0: none)')
    parser.add_argument('--rate-delay', type=float, default=0,
                        help='indi-server: delay before a rate command takes effect, ms (default 0)')
    args = parser.parse_args()
    logging.disable(logging.INFO)

    with tempfile.TemporaryDirectory() as tmp:
        out = args.keep or Path(tmp)
        out.mkdir(parents=True, exist_ok=True)
        start = CULMINATION - timedelta(seconds=args.duration / 2)
        clock.set_time(start - timedelta(seconds=3))
        with clock.patch_astropy():
            system = openpogs.System()
            system.alignment.set_location_lat_lon(*LOCATION)
            system.alignment.set_alignment_enu()
            system.target.set_target_from_tle(TLE)
            system.target.start_time = start
            system.target.end_time = start + timedelta(seconds=args.duration)
            system.control_loop_thread.data_folder = out

            from astropy.time import Time
            start_alt_az = system.get_alt_az_of_target(Time(start))[0]  # Start there: no slew needed
            alpaca_devices = []  # Served over Alpaca, if any
            if args.mount == 'alpaca':
                from alpaca_sim_server import TelescopeDevice
                truth = openpogs.Mount(model='sim', identity='served mount', auto_init=False)
                truth.command_delay = 0
                truth.sky_offset = MOUNT_SKY_OFFSET
                truth.start_alt_az = start_alt_az
                truth.initialize()
                alpaca_devices.append(TelescopeDevice(truth, location=LOCATION))
            if args.cameras == 'alpaca':
                from alpaca_sim_server import CameraDevice, sim_camera_source
                served = {}
                for preset in ('coarse', 'fine'):
                    camera = openpogs.Camera(model='sim', identity=preset, name='Served' + preset.capitalize())
                    camera.observer = Observer(*LOCATION)
                    camera.satellite = Satellite(TLE)
                    camera.tle_time_offset = TLE_TIME_OFFSET
                    served[preset] = camera
                    alpaca_devices.append(CameraDevice(sim_camera_source(camera), camera.size_max,
                                                       name='Simulated ' + preset,
                                                       max_adu=camera.sensor.max_adu))
                served['fine'].boresight_offset = FINE_BORESIGHT_OFFSET
            if alpaca_devices:
                from alpaca_sim_server import AlpacaServer
                alpaca_server = AlpacaServer(alpaca_devices, port=0)
                alpaca_address = '127.0.0.1:{}'.format(alpaca_server.port)
            if args.mount == 'alpaca':
                mount = system.add_mount(model='alpaca', identity='0@' + alpaca_address)
            elif args.mount == 'sim':
                mount = system.add_mount(model='sim', identity='mount')
                mount.sky_offset = MOUNT_SKY_OFFSET
                mount.set_position(*start_alt_az)
                truth = mount
            elif args.mount == 'indi-server':
                from sattrack_sim import SimulatorServer, Truth, find_simulator
                if not find_simulator():
                    sys.exit('SatTrack Mount Simulator not found: set INDI_SATTRACK_SIM to the built driver')
                server = SimulatorServer(location=LOCATION)
                server.set('SIM_SETTINGS', {'SKY_OFFSET_ALT': MOUNT_SKY_OFFSET[0] * 3600,
                                            'SKY_OFFSET_AZ': MOUNT_SKY_OFFSET[1] * 3600,
                                            'ACCELERATION': args.acceleration, 'RATE_DELAY_MS': args.rate_delay})
                server.set('SIM_POSITION', {'ALT': start_alt_az[0], 'AZ': start_alt_az[1]})
                truth = Truth(server.client, clock_offset=lambda: clock.offset)
                mount = system.add_mount(model='indi', identity=server.identity)
            else:
                from fake_indi import FakeIndiServer, FakeMount
                fake = FakeMount(poll_period=args.indi_poll)
                fake.set_axes(*start_alt_az)
                server = FakeIndiServer(fake)
                mount = system.add_mount(model='indi', identity='Fake Mount@127.0.0.1:{}'.format(server.port))
                truth = FakeTruth(fake, MOUNT_SKY_OFFSET)
            if args.cameras == 'alpaca':
                coarse = system.add_coarse_camera(model='alpaca', identity='0@' + alpaca_address)
                fine = system.add_fine_camera(model='alpaca', identity='1@' + alpaca_address)
                for camera, preset in ((coarse, 'coarse'), (fine, 'fine')):
                    sim = served[preset]
                    sim.mount = truth  # Draw what the mount really points at
                    camera.clock = clock  # The server stamps exposures with the simulation clock
                    camera.plate_scale = sim.true_pixel_scale
                    camera.exposure_time = sim.exposure_time
                    camera.frame_rate = sim.frame_rate
                fine.size_readout = (640, 480)  # 6.4 x 4.8 arcmin region of interest, for speed
            else:
                coarse = system.add_coarse_camera(model='sim', identity='coarse')
                fine = system.add_fine_camera(model='sim', identity='fine')
                fine.size_readout = (640, 480)  # 6.4 x 4.8 arcmin region of interest, for speed
                fine.boresight_offset = FINE_BORESIGHT_OFFSET
                for camera in (coarse, fine):
                    camera.tle_time_offset = TLE_TIME_OFFSET
                attach(system)
                for camera in (coarse, fine):
                    camera.mount = truth  # Draw what the mount really points at
            clock.set_time(start - timedelta(seconds=1))  # Setup (e.g. connecting over INDI) took some time
            system.start_tracking()
            sleep(2)
            saved = set()
            while system.control_loop_thread.is_running:
                mode = system.control_loop_thread.state_cache.get('mode')
                if args.keep and mode in ('CCL', 'FCL') and mode not in saved:
                    sleep(2)
                    save_images(out, mode, coarse, fine)
                    saved.add(mode)
                sleep(0.2)
            reversals = getattr(mount, 'reversals', None)
            alpaca_stats = None
            if alpaca_devices:
                alpaca_stats = (alpaca_server.requests, getattr(coarse, 'last_frame_info', {}),
                                getattr(fine, 'last_frame_info', {}))
            system.deinitialize()
            if args.mount in ('indi', 'indi-server'):
                server.close()
            if alpaca_devices:
                alpaca_server.close()
                if args.mount == 'alpaca':
                    truth.deinitialize()
            # Report after the run, while the clock is still the simulated one
            log = sorted(out.glob('*_ControlLoopThread.csv'))[-1]
            ok = report(log, truth, start)
            if reversals is not None:
                print('Rate reversals through INDI (tracking switched off and on): {}'.format(reversals))
            if alpaca_stats is not None:
                print('Alpaca requests served: {}'.format(alpaca_stats[0]))
                for label, info in (('coarse', alpaca_stats[1]), ('fine', alpaca_stats[2])):
                    if 'latency' in info:
                        print('Alpaca {} camera, last frame: timestamp from {}, image arrived {:.0f} ms after the '
                              'exposure ended (download {:.0f} ms)'.format(label, info['timestamp_source'],
                                                                          info['latency'] * 1000,
                                                                          info['download'] * 1000))
        clock.reset()
        if args.keep:
            print('\nLog and images in', out)
    return 0 if ok else 1


class FakeTruth:
    """Where the fake INDI mount really points, on the simulation clock, for the simulated cameras."""
    is_init = True

    def __init__(self, fake, sky_offset):
        self.fake, self.sky_offset = fake, np.array(sky_offset)

    def sky_alt_az_at(self, posix):
        return self.fake.axes_at(np.asarray(posix) - clock.offset) + self.sky_offset


def save_images(folder, mode, coarse, fine):
    """Save the latest coarse and fine images, stretched to 8 bits, as PNG."""
    from PIL import Image
    for name, camera in (('coarse', coarse), ('fine', fine)):
        image = camera.get_latest_image()
        if image is None:
            continue
        low, high = np.percentile(image, (1, 99.99))
        scaled = np.clip((image.astype(float) - low) / max(high - low, 1) * 255, 0, 255).astype(np.uint8)
        Image.fromarray(scaled).save(folder / 'during_{}_{}.png'.format(mode, name))


def report(log_file, mount, start):
    with open(log_file) as f:
        rows = list(csv.DictReader(f))
    times = np.array([datetime.fromisoformat(r['T_UTC_ISO']).replace(tzinfo=timezone.utc).timestamp()
                      for r in rows])
    modes = [r['MODE'] for r in rows]
    elapsed = times - start.timestamp()
    # True pointing error of the fine camera: real satellite vs where the fine camera really points
    observer, satellite = Observer(*LOCATION), Satellite(TLE, time_offset=TLE_TIME_OFFSET)
    sat = satellite.alt_az(observer, times)
    pointing = mount.sky_alt_az_at(times)
    pointing[:, 0] += FINE_BORESIGHT_OFFSET[0] / 3600
    pointing[:, 1] += FINE_BORESIGHT_OFFSET[1] / 3600 / np.cos(np.deg2rad(pointing[:, 0]))
    d_alt = (sat[:, 0] - pointing[:, 0]) * 3600
    d_az = ((sat[:, 1] - pointing[:, 1] + 180) % 360 - 180) * 3600 * np.cos(np.deg2rad(sat[:, 0]))
    error = np.hypot(d_alt, d_az)

    print('\nMode changes (time from tracking start, true fine-camera pointing error):')
    for i, mode in enumerate(modes):
        if i == 0 or mode != modes[i - 1]:
            print('  {:6.1f} s  {:<4} {:8.1f}"'.format(elapsed[i], mode, error[i]))
    print('\nTrue fine-camera pointing error by mode:')
    for mode in ('OL', 'CCL', 'FCL'):
        sel = np.array(modes) == mode
        if sel.any():
            print('  {:<4} {:5.1f} s   median {:8.1f}"   max {:8.1f}"'.format(
                mode, sel.sum() * np.diff(elapsed).mean(), np.median(error[sel]), error[sel].max()))
    fcl = np.array(modes) == 'FCL'
    last = error[-int(min(len(error), 25)):]  # last 5 s
    print('  final 5 s: median {:.1f}"  max {:.1f}"'.format(np.median(last), last.max()))
    ok = fcl.any() and modes[-1] == 'FCL' and np.median(last) < 10
    print('\nRESULT:', 'reached fine tracking' if ok else 'DID NOT REACH STABLE FINE TRACKING')
    return ok


if __name__ == '__main__':
    sys.exit(main())
