"""Helpers for ASCOM's Alpaca simulators ("OmniSim", https://github.com/ASCOMInitiative/ASCOM.Alpaca.Simulators),
a cross-platform program serving simulated Alpaca devices (telescope, camera, ...).

Download the release for your system (e.g. ascom.alpaca.simulators.linux-x64.tar.xz, tested with v0.5.0), unpack it,
and set ASCOM_ALPACA_SIMULATORS to the path of the ascom.alpaca.simulators program (or put it on the PATH).

SimulatorsProcess runs it on a free local port with a temporary home folder (it writes its settings and logs there),
with the telescope in alt-az mode (its default is German equatorial).
"""

import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path


def find_simulators():
    """Path of the ascom.alpaca.simulators program, or None."""
    path = os.environ.get('ASCOM_ALPACA_SIMULATORS')
    if path:
        return path if os.access(path, os.X_OK) else None
    return shutil.which('ascom.alpaca.simulators')


def _free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class SimulatorsProcess:
    """ASCOM's Alpaca simulators on a free local port. Settings (in instance-0.xml of each device) can be changed
    with settings={'telescope': {'AlignMode': 0}}; the program runs once to write its default settings first."""

    def __init__(self, settings=None, timeout=60):
        self.program = find_simulators()
        if self.program is None:
            raise RuntimeError('ASCOM Alpaca simulators not found: set ASCOM_ALPACA_SIMULATORS')
        self._home = tempfile.TemporaryDirectory(prefix='ascom-sim-')
        self.home = Path(self._home.name)
        self.port = _free_port()
        self.timeout = timeout
        self._process = None
        settings = {'telescope': {'AlignMode': 0}} if settings is None else settings
        if settings:
            self._start()
            self._stop()
            for device, values in settings.items():
                self._change_settings(device, values)
        self._start()

    @property
    def address(self):
        return '127.0.0.1:{}'.format(self.port)

    def _start(self):
        env = dict(os.environ, HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / '.config'),
                   XDG_DATA_HOME=str(self.home / '.local' / 'share'))
        self._process = subprocess.Popen([self.program, '--urls=http://127.0.0.1:{}'.format(self.port)], env=env,
                                         cwd=str(self.home), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            if self._process.poll() is not None:
                raise RuntimeError('ASCOM Alpaca simulators exited with code {}'.format(self._process.returncode))
            try:
                urllib.request.urlopen('http://127.0.0.1:{}/management/apiversions'.format(self.port), timeout=1)
                return
            except OSError:
                time.sleep(0.2)
        self._stop()
        raise RuntimeError('ASCOM Alpaca simulators did not start within {} s'.format(self.timeout))

    def _settings_file(self, device):
        files = list(self.home.rglob('ascom-alpaca-simulator/{}/v1/instance-0.xml'.format(device)))
        if not files:
            raise RuntimeError('No settings file for ' + device)
        return files[0]

    def _change_settings(self, device, values):
        path = self._settings_file(device)
        text = path.read_text()
        for key, value in values.items():
            pattern = r'(<Key>{}</Key>\s*<Value>)[^<]*(</Value>)'.format(re.escape(key))
            text, n = re.subn(pattern, r'\g<1>{}\g<2>'.format(value), text)
            if n != 1:
                raise RuntimeError('Setting {} not found in {}'.format(key, path))
        path.write_text(text)

    def _stop(self):
        if self._process is not None and self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(10)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()
        self._process = None

    def close(self):
        self._stop()
        self._home.cleanup()
