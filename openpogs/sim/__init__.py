"""Simulation of the sky and of camera exposures, for testing without hardware.

- :mod:`openpogs.sim.render`: draws camera exposures with motion blur and noise (numpy/scipy only).
- :mod:`openpogs.sim.sky`: satellite and star positions (Skyfield).
- :mod:`openpogs.sim.clock`: the simulation clock.

These modules don't use the rest of pypogs, so they can become a separate package. The pypogs drivers using
them are in :mod:`openpogs.hardware.simulated`.
"""
