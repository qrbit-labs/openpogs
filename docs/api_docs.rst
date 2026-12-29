API reference
=============

This reference is auto-generated from the source code in the
`OpenPOGS GitHub repository <https://github.com/qrbit-labs/openpogs>`_. The Python package is called ``openpogs``.
Installation and use of the GUI are described in the other pages of this documentation.

.. automodule:: openpogs.system
.. autoclass:: openpogs.System
   :members:
.. autoclass:: openpogs.Alignment
   :members:
.. autoclass:: openpogs.Target
   :members:

.. automodule:: openpogs.tracking
.. autoclass:: openpogs.ControlLoopThread
   :members:
.. autoclass:: openpogs.TrackingThread
   :members:
.. autoclass:: openpogs.SpotTracker
   :members:

.. automodule:: openpogs.calibration
   :members: Calibration, CameraCalibration

.. automodule:: openpogs.profiles
   :members:

.. automodule:: openpogs.pointing
   :members: observe, get_error, get_visible_objects, get_enu_altaz, Observation, Error

.. automodule:: openpogs.kstars
.. autoclass:: openpogs.kstars.KStarsServer
   :members:

.. automodule:: openpogs.hardware
.. automodule:: openpogs.hardware.base
.. autoclass:: openpogs.Camera
   :members:
.. autoclass:: openpogs.Mount
   :members:
.. autoclass:: openpogs.Receiver
   :members:

Drivers
-------

.. autoclass:: openpogs.hardware.celestron.CelestronMount
   :members: zero_altitude, list_available_ports
.. autoclass:: openpogs.hardware.ptgrey.PtGreyCamera
   :members: frame_rate_auto, frame_rate_limit, gain_auto, gain_limit, gain, exposure_time_auto,
             exposure_time_limit
.. autoclass:: openpogs.hardware.simulated.SimMount
   :members: start_alt_az, sky_offset, set_position, encoder_alt_az_at, sky_alt_az_at
.. autoclass:: openpogs.hardware.simulated.SimCamera
   :members: true_pixel_scale, true_rotation, render_frame
.. autofunction:: openpogs.hardware.simulated.attach
.. automodule:: openpogs.hardware.indi
.. autoclass:: openpogs.hardware.indi.IndiCamera
   :members: exposure_time_limit, gain, decode, indi_client
.. autoclass:: openpogs.hardware.indi.IndiMount
   :members: position_source, indi_client
.. automodule:: openpogs.hardware.indi_client
   :members: IndiClient, Vector, IndiError
.. automodule:: openpogs.hardware.alpaca
.. autoclass:: openpogs.hardware.alpaca.AlpacaCamera
   :members: exposure_time_limit, gain, expose, alpaca_client
.. autoclass:: openpogs.hardware.alpaca.AlpacaMount
   :members: rate_signs, axis_rates, allowed_rate, alpaca_client
.. automodule:: openpogs.hardware.alpaca_client
   :members: AlpacaClient, AlpacaError, parse_identity, management, find_device, discover, decode_imagebytes

Simulation
----------

.. automodule:: openpogs.sim
.. automodule:: openpogs.sim.render
   :members:
.. automodule:: openpogs.sim.sky
   :members:
.. automodule:: openpogs.sim.clock
   :members:
