API reference
=============

This reference is auto-generated from the source code in the
`pypogs GitHub repository <https://github.com/esa/pypogs>`_. General instructions are avilable at
the `pypogs ReadTheDocs website <https://pypogs.readthedocs.io/en/latest/>`_.

.. automodule:: pypogs.system
.. autoclass:: pypogs.System
   :members:
.. autoclass:: pypogs.Alignment
   :members:
.. autoclass:: pypogs.Target
   :members:

.. automodule:: pypogs.tracking
.. autoclass:: pypogs.ControlLoopThread
   :members:
.. autoclass:: pypogs.TrackingThread
   :members:
.. autoclass:: pypogs.SpotTracker
   :members:

.. automodule:: pypogs.hardware
.. automodule:: pypogs.hardware.base
.. autoclass:: pypogs.Camera
   :members:
.. autoclass:: pypogs.Mount
   :members:
.. autoclass:: pypogs.Receiver
   :members:

Drivers
-------

.. autoclass:: pypogs.hardware.celestron.CelestronMount
   :members: zero_altitude, list_available_ports
.. autoclass:: pypogs.hardware.ptgrey.PtGreyCamera
   :members: frame_rate_auto, frame_rate_limit, gain_auto, gain_limit, gain, exposure_time_auto,
             exposure_time_limit
.. autoclass:: pypogs.hardware.simulated.SimMount
   :members: start_alt_az, sky_offset, set_position, encoder_alt_az_at, sky_alt_az_at
.. autoclass:: pypogs.hardware.simulated.SimCamera
   :members: true_pixel_scale, true_rotation, render_frame
.. autofunction:: pypogs.hardware.simulated.attach
.. automodule:: pypogs.hardware.indi
.. autoclass:: pypogs.hardware.indi.IndiCamera
   :members: exposure_time_limit, gain, bayer_bin, decode, indi_client
.. autoclass:: pypogs.hardware.indi.IndiMount
   :members: position_source, reversals, indi_client
.. automodule:: pypogs.hardware.indi_client
   :members: IndiClient, Vector, IndiError

Simulation
----------

.. automodule:: pypogs.sim
.. automodule:: pypogs.sim.render
   :members:
.. automodule:: pypogs.sim.sky
   :members:
.. automodule:: pypogs.sim.clock
   :members:
