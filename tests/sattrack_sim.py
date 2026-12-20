"""Helpers for the SatTrack Mount Simulator, a C++ INDI driver that simulates an alt-az mount with signed axis rates
(KAN-24, built separately from openpogs).

The simulator is found as $INDI_SATTRACK_SIM (the path of the built driver) or as indi_sattrack_simulator on the PATH.
SimulatorServer runs it under indiserver on a free port. Truth follows its SIM_TRUTH property, which describes the
mount's exact motion, so tests can compare what pypogs thinks with where the mount really is.
"""

import os
import shutil
import socket
import subprocess
import tempfile
import time
from bisect import bisect_right
from threading import Lock

import numpy as np

from openpogs.hardware.indi_client import IndiClient, IndiError

DEVICE = 'SatTrack Mount Simulator'


def find_simulator():
    """Path of the simulator driver, or None."""
    path = os.environ.get('INDI_SATTRACK_SIM')
    if path:
        return path if os.access(path, os.X_OK) else None
    return shutil.which('indi_sattrack_simulator')


def _free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class SimulatorServer:
    """indiserver with the simulator (and any other drivers) on a free local port. Connects the mount and sets its
    location. Call close() when done."""

    def __init__(self, *other_drivers, location=(37.98, 23.73, 100)):
        self.port = _free_port()
        self.identity = '{}@127.0.0.1:{}'.format(DEVICE, self.port)
        self._tmp = tempfile.TemporaryDirectory()
        # Drivers keep their configuration and park position in $HOME/.indi: use a temporary one
        env = dict(os.environ, HOME=self._tmp.name)
        self._process = subprocess.Popen(
            ['indiserver', '-p', str(self.port), '-u', self._tmp.name + '/indi.sock', find_simulator(),
             *other_drivers], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
        self.client = IndiClient('127.0.0.1', self.port, timeout=10)
        for _ in range(100):
            try:
                self.client.connect()
                break
            except IndiError:
                time.sleep(0.05)
        try:
            self.client.wait_for_property(DEVICE, 'CONNECTION')
            self.client.set_and_wait(DEVICE, 'CONNECTION', {'CONNECT': 'On'}, timeout=10)
            self.client.wait_for_property(DEVICE, 'SIM_TRUTH')
            lat, lon, elev = location
            self.client.set_and_wait(DEVICE, 'GEOGRAPHIC_COORD', {'LAT': lat, 'LONG': lon % 360, 'ELEV': elev})
        except BaseException:
            self.close()
            raise

    def set(self, name, values, **kwargs):
        """Set a property of the simulator and wait for its answer."""
        return self.client.set_and_wait(DEVICE, name, values, **kwargs)

    def close(self):
        self.client.close()
        self._process.terminate()
        self._process.wait(10)
        self._tmp.cleanup()


class Truth:
    """Where the simulated mount really is, from its SIM_TRUTH segments. Each segment gives the axes' position and
    rate at its start, their commanded rates and the acceleration; positions in between follow exactly."""
    is_init = True

    def __init__(self, client, clock_offset=lambda: 0.0):
        """client: an IndiClient connected to the simulator's server. clock_offset: function giving seconds to
        subtract from the times asked for, e.g. the simulation clock's offset from the computer's clock."""
        self._segments = []  # (time, alt, az, alt rate, az rate, alt target, az target, acceleration, offsets)
        self._times = []
        self._lock = Lock()
        self.clock_offset = clock_offset
        client.add_callback(DEVICE, 'SIM_TRUTH', self._on_truth)
        vector = client.get(DEVICE, 'SIM_TRUTH')
        if vector is not None:
            self._on_truth(vector)

    def _on_truth(self, vector):
        v = vector.values
        segment = (v['TIME'], v['ALT'], v['AZ'], v['ALT_RATE'], v['AZ_RATE'], v['ALT_TARGET_RATE'],
                   v['AZ_TARGET_RATE'], v['ACCELERATION'], (v['OFFSET_ALT'], v['OFFSET_AZ']))
        with self._lock:
            if self._times and segment[0] < self._times[-1]:
                return
            if self._times and segment[0] == self._times[-1]:
                self._segments[-1] = segment
            else:
                self._segments.append(segment)
                self._times.append(segment[0])

    def wait_for(self, condition, timeout=5.0):
        """Wait until condition(latest segment) is true. Returns the segment or None."""
        t0 = time.time()
        while time.time() - t0 < timeout:
            with self._lock:
                latest = self._segments[-1] if self._segments else None
            if latest is not None and condition(latest):
                return latest
            time.sleep(0.01)
        return None

    @staticmethod
    def _axis(t, p0, v0, target, acceleration):
        """Position at t (seconds after the segment start) of an axis ramping from v0 to target."""
        if acceleration <= 0 or v0 == target:
            return p0 + target * t
        duration = abs(target - v0) / acceleration
        sign = 1 if target > v0 else -1
        if t <= duration:
            return p0 + v0 * t + 0.5 * sign * acceleration * t * t
        return p0 + v0 * duration + 0.5 * sign * acceleration * duration ** 2 + target * (t - duration)

    def axes_at(self, posix):
        """Exact encoder (alt, az) in degrees, shape (N, 2), at POSIX times (on the computer's clock)."""
        times = np.atleast_1d(np.asarray(posix, dtype=float))
        out = np.empty((len(times), 2))
        with self._lock:
            segments, starts = list(self._segments), list(self._times)
        for i, t in enumerate(times):
            seg = segments[max(bisect_right(starts, t) - 1, 0)]
            dt = t - seg[0]
            if dt < 0:  # Before the first segment we know of: assume it was moving at its start rate
                out[i] = seg[1] + seg[3] * dt, seg[2] + seg[4] * dt
            else:
                out[i] = (self._axis(dt, seg[1], seg[3], seg[5], seg[7]),
                          self._axis(dt, seg[2], seg[4], seg[6], seg[7]))
        return out

    def sky_alt_az_at(self, posix):
        """Where the mount really points (encoders plus the simulated misalignment), at times on the clock given by
        clock_offset."""
        times = np.atleast_1d(np.asarray(posix, dtype=float)) - self.clock_offset()
        with self._lock:
            offsets = self._segments[-1][8]  # The misalignment is set before tracking and doesn't change
        return self.axes_at(times) + np.array(offsets)
