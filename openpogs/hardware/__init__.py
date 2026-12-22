"""Hardware interfaces
======================

Devices are created from the common classes with a *model* name, which selects the driver:

    - :class:`openpogs.Mount`: see :mod:`openpogs.hardware.base` for the interface.

      - 'celestron' (:class:`~openpogs.hardware.celestron.CelestronMount`): Celestron, Orion and SkyWatcher mounts
        using the NexStar serial protocol. No additional packages required. Tested with Celestron model CPC800.
      - 'sim' (:class:`~openpogs.hardware.simulated.SimMount`): simulated mount, for testing without hardware.
      - 'indi' (:class:`~openpogs.hardware.indi.IndiMount`): INDI mount drivers with signed axis rates (e.g. the
        modified Celestron driver).
      - 'alpaca' (:class:`~openpogs.hardware.alpaca.AlpacaMount`): ASCOM Alpaca mounts in alt-az mode with MoveAxis.

    - :class:`openpogs.Camera`: see :mod:`openpogs.hardware.base` for the interface.

      - 'ptgrey' (:class:`~openpogs.hardware.ptgrey.PtGreyCamera`): FLIR (formerly Point Grey) machine vision cameras.
        Requires Spinnaker API and PySpin, see the installation instructions. Tested with Blackfly S USB3 model
        BFS-U3-31S4M.
      - 'sim' (:class:`~openpogs.hardware.simulated.SimCamera`): simulated camera drawing the satellite and stars.
      - 'indi' (:class:`~openpogs.hardware.indi.IndiCamera`): any INDI camera driver (e.g. ZWO, QHY).
      - 'alpaca' (:class:`~openpogs.hardware.alpaca.AlpacaCamera`): any ASCOM Alpaca camera.

    - :class:`openpogs.Receiver`: 'ni_daq' for National Instruments DAQ data acquisition cards. Requires NI-DAQmx API
      and nidaqmx, see the installation instructions. Tested with NI DAQ model USB-6211.

To add a driver, subclass Mount or Camera with ``model='name'`` in the class statement, implement the abstract
methods, and import the module here.

This is Free and Open-Source Software originally written by Gustav Pettersson at ESA.

License:
    Copyright 2019 the European Space Agency

    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at

        https://www.apache.org/licenses/LICENSE-2.0

    Unless required by applicable law or agreed to in writing, software
    distributed under the License is distributed on an "AS IS" BASIS,
    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
    See the License for the specific language governing permissions and
    limitations under the License.
"""

from .base import Mount, Camera
from .receiver import Receiver
# Drivers register themselves with Mount and Camera when imported
from . import celestron, ptgrey, simulated, indi, alpaca  # noqa: F401

__all__ = ['Mount', 'Camera', 'Receiver']
