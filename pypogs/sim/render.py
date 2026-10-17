"""Exposure renderer
===================

Draws a camera exposure of point sources (stars, satellites) on a sensor, including motion blur: each source is drawn
along the path it follows across the sensor *during* the exposure, so sources that move relative to the camera
become streaks. Then adds sky background, photon (shot) noise and read noise, and converts to ADU.

This module only needs numpy and scipy, and knows nothing about pypogs, so it can be reused on its own.

Geometry:
    Directions are given as (lat, lon) angles in degrees on any sphere; for a camera on an alt-az mount these are
    (altitude, azimuth). The camera points along the boresight direction. Image x (column) increases with lon, image
    y increases *up* the image (decreasing row) with lat, rotated by Sensor.rotation. Coordinates start at the top-left
    corner of the image, so the image centre is at (width/2, height/2) and pixel (row i, column j) covers
    [i, i+1) x [j, j+1). This matches pypogs and tetra3.

Motion:
    pointing(t) and sources(t) are functions of time t (seconds since the start of the exposure, numpy array of
    shape (N,)). The renderer evaluates them at enough instants that no source moves more than max_step_px pixels
    between two of them.
"""

from dataclasses import dataclass

import numpy as np
from scipy.special import erf


@dataclass
class Sensor:
    """Camera sensor and readout.

    Attributes:
        width, height (int): Image size in pixels.
        pixel_scale (float): Arcseconds per pixel.
        rotation (float): Rotation of the image axes from the (lon, lat) directions, degrees counter-clockwise.
        psf_fwhm (float): Full width at half maximum of the (Gaussian) point spread function, pixels.
        read_noise (float): Read noise, electrons RMS.
        gain (float): Electrons per ADU.
        bias (float): Offset added to the image, ADU.
        max_adu (int): Largest pixel value (saturation), ADU.
        dark_current (float): Electrons per pixel per second.
    """
    width: int = 1280
    height: int = 960
    pixel_scale: float = 40.6
    rotation: float = 0.0
    psf_fwhm: float = 2.0
    read_noise: float = 3.0
    gain: float = 1.0
    bias: float = 100.0
    max_adu: int = 65535
    dark_current: float = 0.0


def unit_vectors(lat_lon):
    """Unit vectors (..., 3) for (..., 2) arrays of (lat, lon) in degrees."""
    lat, lon = np.deg2rad(lat_lon[..., 0]), np.deg2rad(lat_lon[..., 1])
    return np.stack((np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)), axis=-1)


def project(sensor, boresight, lat_lon):
    """Pixel coordinates of directions as seen by a camera pointing at boresight.

    Args:
        sensor (Sensor): The sensor geometry.
        boresight (numpy.ndarray): (N, 2) camera pointing (lat, lon) in degrees at N instants.
        lat_lon (numpy.ndarray): (M, N, 2) direction (lat, lon) in degrees of M sources at the same N instants.

    Returns:
        tuple of numpy.ndarray: (x, y) pixel coordinates (column, row), each (M, N). Sources behind the camera get NaN.
    """
    b = unit_vectors(boresight)  # (N, 3)
    lat, lon = np.deg2rad(boresight[:, 0]), np.deg2rad(boresight[:, 1])
    e_lon = np.stack((-np.sin(lon), np.cos(lon), np.zeros_like(lon)), axis=-1)
    e_lat = np.stack((-np.sin(lat) * np.cos(lon), -np.sin(lat) * np.sin(lon), np.cos(lat)), axis=-1)
    v = unit_vectors(lat_lon)  # (M, N, 3)
    depth = np.einsum('mnk,nk->mn', v, b)
    with np.errstate(divide='ignore', invalid='ignore'):
        xi = np.where(depth > 0, np.einsum('mnk,nk->mn', v, e_lon) / depth, np.nan)
        eta = np.where(depth > 0, np.einsum('mnk,nk->mn', v, e_lat) / depth, np.nan)
    to_px = np.rad2deg(1) * 3600 / sensor.pixel_scale
    c, s = np.cos(np.deg2rad(sensor.rotation)), np.sin(np.deg2rad(sensor.rotation))
    x_img = (c * xi - s * eta) * to_px
    y_img = (s * xi + c * eta) * to_px
    return sensor.width / 2 + x_img, sensor.height / 2 - y_img


def _splat(shape, x, y, weight, sigma):
    """Sum Gaussian spots of total `weight` centred at (x, y) (arrays of the same length) into an image."""
    height, width = shape
    radius = int(np.ceil(4 * sigma)) + 1
    offsets = np.arange(-radius, radius + 1)
    keep = ((x > -radius) & (x < width + radius) & (y > -radius) & (y < height + radius) & (weight > 0)
            & np.isfinite(x) & np.isfinite(y))
    x, y, weight = x[keep], y[keep], weight[keep]
    image = np.zeros(height * width)
    if x.size == 0:
        return image.reshape(shape)
    cols = np.floor(x).astype(int)[:, None] + offsets  # (K, S)
    rows = np.floor(y).astype(int)[:, None] + offsets
    scale = 1 / (sigma * np.sqrt(2))
    # Fraction of a Gaussian falling in each pixel, per axis
    wx = 0.5 * (erf((cols + 1 - x[:, None]) * scale) - erf((cols - x[:, None]) * scale))
    wy = 0.5 * (erf((rows + 1 - y[:, None]) * scale) - erf((rows - y[:, None]) * scale))
    weights = weight[:, None, None] * wy[:, :, None] * wx[:, None, :]  # (K, S, S)
    rr = np.broadcast_to(rows[:, :, None], weights.shape)
    cc = np.broadcast_to(cols[:, None, :], weights.shape)
    inside = (rr >= 0) & (rr < height) & (cc >= 0) & (cc < width)
    image += np.bincount((rr * width + cc)[inside], weights=weights[inside], minlength=height * width)
    return image.reshape(shape)


def render_signal(sensor, exposure, pointing, sources, flux, max_step_px=0.25, max_steps=2000):
    """Draw the noiseless signal of moving point sources during an exposure.

    Args:
        sensor (Sensor): The sensor.
        exposure (float): Exposure time in seconds.
        pointing (callable): pointing(t) -> (N, 2) boresight (lat, lon) in degrees at times t (seconds from start).
        sources (callable): sources(t) -> (M, N, 2) source (lat, lon) in degrees at times t.
        flux (numpy.ndarray): (M,) electrons per second collected from each source.
        max_step_px (float): Largest movement of any source between two drawing instants, pixels.
        max_steps (int): Largest number of drawing instants.

    Returns:
        tuple: (signal, steps): (height, width) float array of electrons, and the number of instants used.
    """
    flux = np.asarray(flux, dtype=float)
    shape = (sensor.height, sensor.width)
    if flux.size == 0 or exposure <= 0:
        return np.zeros(shape), 0
    # Find how far the sources move, to choose the number of instants
    t3 = np.array([0, exposure / 2, exposure])
    x3, y3 = project(sensor, pointing(t3), sources(t3))
    path = np.nansum(np.hypot(np.diff(x3, axis=1), np.diff(y3, axis=1)), axis=1)
    margin = 4 * sensor.psf_fwhm + 2
    near = ((np.nanmax(x3, axis=1) > -margin - path) & (np.nanmin(x3, axis=1) < sensor.width + margin + path)
            & (np.nanmax(y3, axis=1) > -margin - path) & (np.nanmin(y3, axis=1) < sensor.height + margin + path))
    if not near.any():
        return np.zeros(shape), 0
    steps = int(np.clip(np.ceil(path[near].max() / max_step_px), 1, max_steps))
    # Midpoints of `steps` equal intervals: each instant stands for exposure/steps seconds
    t = (np.arange(steps) + 0.5) * exposure / steps
    lat_lon = sources(t)[near]
    x, y = project(sensor, pointing(t), lat_lon)
    weight = np.broadcast_to((flux[near] * exposure / steps)[:, None], x.shape)
    sigma = sensor.psf_fwhm / (2 * np.sqrt(2 * np.log(2)))
    return _splat(shape, x.ravel(), y.ravel(), weight.ravel(), sigma), steps


def add_noise(sensor, signal, exposure, background, rng=None, exact=False):
    """Add sky background, dark current, shot noise and read noise to a signal, and digitise.

    Shot noise of the sources is exact (Poisson). For the background, exact Poisson noise over a whole image is slow,
    so when the background is at least 3 electrons per pixel it is approximated by a Gaussian with the same mean and
    variance (combined with the read noise), unless exact=True.

    Args:
        sensor (Sensor): The sensor.
        signal (numpy.ndarray): Signal in electrons (from render_signal).
        exposure (float): Exposure time in seconds.
        background (float): Sky background in electrons per pixel per second.
        rng (numpy.random.Generator, optional): Random generator (for repeatable images).
        exact (bool): Use exact Poisson noise for the background too (slower).

    Returns:
        numpy.ndarray: uint16 image in ADU.
    """
    rng = np.random.default_rng() if rng is None else rng
    shape = signal.shape
    level = (background + sensor.dark_current) * exposure  # electrons per pixel
    if exact or level < 3:
        electrons = rng.poisson(level, shape).astype(np.float32)
        if sensor.read_noise > 0:
            electrons += sensor.read_noise * rng.standard_normal(shape, dtype=np.float32)
    else:
        electrons = level + np.sqrt(level + sensor.read_noise ** 2) * rng.standard_normal(shape, dtype=np.float32)
    lit = signal > 1e-3
    electrons[lit] += rng.poisson(signal[lit])
    adu = electrons / sensor.gain + sensor.bias
    return np.clip(np.round(adu), 0, min(sensor.max_adu, 65535)).astype(np.uint16)


def render(sensor, exposure, pointing, sources, flux, background=0.0, rng=None, **kwargs):
    """Draw a complete exposure: render_signal() then add_noise(). Returns a uint16 image."""
    signal, _ = render_signal(sensor, exposure, pointing, sources, flux, **kwargs)
    return add_noise(sensor, signal, exposure, background, rng)
