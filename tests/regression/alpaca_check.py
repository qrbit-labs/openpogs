"""Check an Alpaca mount or camera for OpenPOGS, with its Alpaca drivers.

Mount: what the mount reports (alignment mode, CanMoveAxis and AxisRates for both axes, the rate limit OpenPOGS takes
from them) and how long commands take: MoveAxis on both axes (one set_rate_alt_az) and reading the position. With
--move RATE, it also moves each axis at +RATE and -RATE degrees per second for --seconds each and reports the rate
measured from the mount's position and the direction (whether rate_signs needs changing). Only use --move with the
mount free to move a few degrees each way.

Camera: frame rate and latency for each exposure and readout size, like indi_camera_rates.py: frames per second, the
time from the end of each exposure to the image arriving in OpenPOGS, the download time and the image size.

Usage:

    python tests/regression/alpaca_check.py mount 0@192.168.1.20:11111 [--move 1.0] [--seconds 3]
    python tests/regression/alpaca_check.py camera 0@192.168.1.30:11111 [--seconds 5] [--exposures 1,10,50]
        [--sizes full,1024x768,640x480,320x240]

The identity is '[device@]host[:port]' (device number or name; default device 0, port 11111). Latency compares the
camera's clock (LastExposureStartTime) with this computer's when the camera's has fractions of a second; keep the
clocks in sync (NTP).
"""

import argparse
import logging
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
import openpogs


def timed(function, n=20):
    """Median and maximum milliseconds of n calls."""
    times = []
    for _ in range(n):
        t0 = time.perf_counter()
        function()
        times.append((time.perf_counter() - t0) * 1000)
    return np.median(times), max(times)


def check_mount(args):
    mount = openpogs.Mount(model='alpaca', identity=args.identity)
    try:
        client = mount.alpaca_client
        print('Mount {!r} ({}), interface version {}, alignment mode {}'.format(
            mount.device_name, mount.identity, mount.interface_version, mount.alignment_mode))
        for axis, label, ranges in ((1, 'altitude (axis 1)', mount.axis_rates[0]),
                                    (0, 'azimuth (axis 0)', mount.axis_rates[1])):
            print('  {:<18} AxisRates {}'.format(label, ', '.join('{:g}-{:g}'.format(*r) for r in ranges)))
        print('  rate limit (alt, az): {} deg/s; max_rate {}'.format(mount.rate_limit, mount.max_rate))
        print('  can slew alt/az (own goto): {}'.format(mount._optional('CanSlewAltAzAsync', False)))
        print('Round trips (median / max of 20):')
        print('  one request (Altitude):          {:6.1f} / {:6.1f} ms'.format(*timed(lambda: client.get('Altitude'))))
        print('  get_alt_az (2 requests):         {:6.1f} / {:6.1f} ms'.format(*timed(mount.get_alt_az)))
        print('  set_rate_alt_az(0, 0) (2 requests): {:6.1f} / {:6.1f} ms'.format(
            *timed(lambda: mount.set_rate_alt_az(0, 0))))
        if args.move:
            print('Moving at +/-{} deg/s, {} s each:'.format(args.move, args.seconds))
            for label, index in (('altitude', 0), ('azimuth', 1)):
                for sign in (1, -1):
                    rates = [0.0, 0.0]
                    rates[index] = sign * args.move
                    mount.set_rate_alt_az(*rates)
                    time.sleep(1.0)  # Speed up
                    p0, t0 = mount.get_alt_az(), time.time()
                    time.sleep(args.seconds)
                    p1, t1 = mount.get_alt_az(), time.time()
                    mount.stop()
                    measured = ((p1[index] - p0[index] + 180) % 360 - 180) / (t1 - t0)
                    direction = 'OK' if np.sign(measured) == sign else 'REVERSED: set rate_signs'
                    print('  {:<8} commanded {:+.3f}  measured {:+.3f} deg/s  ({:+.1f} %)  {}'.format(
                        label, sign * args.move, measured, 100 * (measured / (sign * args.move) - 1), direction))
                    time.sleep(0.5)
    finally:
        mount.deinitialize()


def check_camera(args):
    camera = openpogs.Camera(model='alpaca', identity=args.identity)
    try:
        print('Camera {!r} ({}): full size {}, gain {}, exposure limits {} ms, interface version {}'.format(
            camera.device_name, camera.identity, camera.size_max, camera.gain, camera.exposure_time_limit,
            camera.interface_version))
        print('{:>11} {:>8} {:>8} {:>13} {:>13} {:>11} {:>12} {}'.format(
            'size', 'exp ms', 'fps', 'latency med', 'latency max', 'download', 'image', 'timestamps'))
        for size in args.sizes.split(','):
            try:
                camera.size_readout = camera.size_max if size == 'full' else tuple(int(x) for x in size.split('x'))
            except ValueError as err:
                print('{:>11}   not possible: {}'.format(size, err))
                continue
            for exposure in (float(x) for x in args.exposures.split(',')):
                try:
                    camera.exposure_time = exposure
                except AssertionError as err:
                    print('{:>11} {:>8g}   not possible: {}'.format(size, exposure, err))
                    continue
                frames = []
                record = lambda image, timestamp: frames.append((time.time(), image.shape, image.dtype,
                                                                 dict(camera.last_frame_info)))
                camera.add_event_callback(record)
                camera.start()
                time.sleep(args.seconds)
                camera.stop()
                camera.remove_event_callback(record)
                if len(frames) < 2:
                    print('{:>11} {:>8g}   fewer than 2 frames'.format(size, exposure))
                    continue
                fps = (len(frames) - 1) / (frames[-1][0] - frames[0][0])
                latency = np.array([f[3]['latency'] for f in frames]) * 1000
                download = np.array([f[3]['download'] for f in frames]) * 1000
                print('{:>11} {:>8g} {:>8.1f} {:>10.1f} ms {:>10.1f} ms {:>8.1f} ms {:>12} {}'.format(
                    size, exposure, fps, np.median(latency), latency.max(), np.median(download),
                    '{}x{} {}'.format(frames[-1][1][1], frames[-1][1][0], frames[-1][2]),
                    frames[-1][3]['timestamp_source']))
    finally:
        camera.deinitialize()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('device', choices=('mount', 'camera'))
    parser.add_argument('identity', help="'[device@]host[:port]', e.g. 0@192.168.1.20:11111")
    parser.add_argument('--move', type=float, help='mount: move each axis at +/- this rate (deg/s) and measure it')
    parser.add_argument('--seconds', type=float, default=None, help='seconds per measurement (mount 3, camera 5)')
    parser.add_argument('--exposures', default='1,10,50', help='camera: exposure times in ms (default 1,10,50)')
    parser.add_argument('--sizes', default='full,1024x768,640x480,320x240',
                        help='camera: readout sizes, "full" or WIDTHxHEIGHT (default full,1024x768,640x480,320x240)')
    args = parser.parse_args()
    logging.disable(logging.INFO)
    if args.device == 'mount':
        args.seconds = args.seconds or 3
        check_mount(args)
    else:
        args.seconds = args.seconds or 5
        check_camera(args)


if __name__ == '__main__':
    main()
