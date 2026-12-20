"""Measure frame rate and latency of a camera over INDI (the KAN-15 check), with pypogs' IndiCamera.

For each readout size and exposure, takes frames for a few seconds and reports frames per second, the time from the
end of each exposure (DATE-OBS + EXPTIME) to the image arriving in pypogs, and the image size.

Usage (start the INDI server with the camera driver first, e.g. `indiserver indi_asi_ccd`):

    python tests/regression/indi_camera_rates.py "ZWO CCD ASI662MC" [--server localhost:7624] [--seconds 5]
        [--exposures 1,10,50] [--sizes full,1024x768,640x480,320x240] [--frame-rate 0] [--bayer-bin]

Latency compares the camera computer's clock (DATE-OBS) with this computer's: run both on the same computer, or keep
the clocks in sync (NTP).
"""

import argparse
import logging
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
import openpogs


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('device', help='INDI device name, e.g. "ZWO CCD ASI662MC"')
    parser.add_argument('--server', default='localhost:7624', help='INDI server host:port (default localhost:7624)')
    parser.add_argument('--seconds', type=float, default=5, help='seconds per setting (default 5)')
    parser.add_argument('--exposures', default='1,10,50', help='exposure times in ms (default 1,10,50)')
    parser.add_argument('--sizes', default='full,1024x768,640x480,320x240',
                        help='readout sizes, "full" or WIDTHxHEIGHT (default full,1024x768,640x480,320x240)')
    parser.add_argument('--frame-rate', type=float, default=0, help='frame rate cap, 0 = as fast as possible')
    parser.add_argument('--bayer-bin', action='store_true', help='bin raw Bayer images 2x2')
    args = parser.parse_args()
    logging.disable(logging.INFO)

    camera = openpogs.Camera(model='indi', identity='{}@{}'.format(args.device, args.server))
    try:
        camera.frame_rate = args.frame_rate
        camera.bayer_bin = args.bayer_bin
        print('Camera {}: full size {}, gain {}, fast exposure: {}'.format(
            args.device, camera.size_max, camera.gain, camera.indi_client.get(camera._device, 'CCD_FAST_TOGGLE')
            is not None))
        print('{:>11} {:>8} {:>8} {:>13} {:>13} {:>12}'.format('size', 'exp ms', 'fps', 'latency med', 'latency max',
                                                               'image'))
        for size in args.sizes.split(','):
            camera.size_readout = camera.size_max if size == 'full' else tuple(int(x) for x in size.split('x'))
            for exposure in (float(x) for x in args.exposures.split(',')):
                try:
                    camera.exposure_time = exposure
                except AssertionError as err:
                    print('{:>11} {:>8g}   not possible: {}'.format(size, exposure, err))
                    continue
                frames = []
                record = lambda image, timestamp: frames.append((time.time(), image.shape, image.dtype,
                                                                 camera.last_frame_info.get('latency')))
                camera.add_event_callback(record)
                camera.start()
                time.sleep(args.seconds)
                camera.stop()
                camera.remove_event_callback(record)
                if len(frames) < 2:
                    print('{:>11} {:>8g}   fewer than 2 frames'.format(size, exposure))
                    continue
                fps = (len(frames) - 1) / (frames[-1][0] - frames[0][0])
                latency = np.array([f[3] for f in frames if f[3] is not None]) * 1000
                print('{:>11} {:>8g} {:>8.1f} {:>10.1f} ms {:>10.1f} ms {:>12}'.format(
                    size, exposure, fps, np.median(latency), latency.max(),
                    '{}x{} {}'.format(frames[-1][1][1], frames[-1][1][0], frames[-1][2])))
    finally:
        camera.deinitialize()


if __name__ == '__main__':
    main()
