"""Simulation of the sky and of camera exposures, for testing without hardware.

- :mod:`pypogs.sim.render`: draws camera exposures with motion blur and noise (numpy/scipy only).
- :mod:`pypogs.sim.sky`: satellite and star positions (Skyfield).
- :mod:`pypogs.sim.clock`: the simulation clock.

These modules don't use the rest of pypogs, so they can become a separate package (KAN-23). The pypogs drivers using
them are in :mod:`pypogs.hardware.simulated`.
"""
