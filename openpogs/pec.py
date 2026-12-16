"""Periodic error correction (PEC)
=================================

A model of a mount's worm-period error, fitted from a tracking run and fed forward by
:class:`openpogs.ControlLoopThread`.

The Celestron CPC reports its axis angles from motor-side encoders, so the reported angles don't see the error of
the worm and wheel: the axis really points a little off from where the encoder says, by an amount that repeats every
worm turn (2 degrees of axis angle for a 180-tooth wheel). Per axis the model is

    E(theta) = sum_k A_k sin(2 pi k theta / P + phi_k)

with theta the axis angle the mount reports (degrees), P the period (degrees of axis angle), and harmonics k (default
1 and 2). E is the **encoder minus the true pointing**: when the encoder reads theta the axis really points at
theta - E(theta).

Units:

- theta and P in degrees of the mount's reported (COM) axis angle; azimuth is wrapped to [0, 360) before evaluating.
- A_k in arcseconds of axis angle. For altitude this is also arcseconds on the sky; for azimuth, the sky error is
  A_k * cos(altitude).
- phi_k in degrees of the k-th harmonic's phase.

Correction: to make the true pointing move at rate v the encoder must move at v / (1 - dE/dtheta), so the control
loop adds the feedforward rate dE/dtheta * theta_dot to its command (PeriodicErrorModel.feedforward_rate()). In
open loop, where the loop compares the target with the encoder, it also compares the target with the corrected
position theta - E(theta).

Fitting (fit_from_csv): in fine closed loop the camera keeps the true pointing on the satellite, so per axis

    gap = (MOUNT - TARG) + FB_ERR      (encoder minus true pointing; FB_ERR = camera error in axis units)

is E plus slowly varying terms (alignment error, a lag times the rate). Those are fitted together with the periodic
terms: a polynomial in time (cubic, or more for long runs), the main pointing-model terms, and the rate. The camera
error of a loop step was measured on an image taken 0.3-1.2 s earlier, while the axes kept moving (up to 1.2 degrees
in azimuth, more than half a worm period), so the gap and the axis angle are taken at the image's time, found in the
fine tracker's log. This follows the analysis of field logs that first found the worm term.

Fit from the command line (writes the model as JSON, and checks it on other runs)::

    python -m openpogs.pec RUN_ControlLoopThread.csv -o pec.json [--check OTHER_ControlLoopThread.csv ...]

The JSON format (PeriodicErrorModel.save/load)::

    {"format": "openpogs-pec", "version": 1, "angle": "COM", "error": "encoder minus true pointing",
     "units": {...},
     "axes": {"alt": {"period_deg": 2.0, "harmonics": [{"k": 1, "amplitude_arcsec": 12.3, "phase_deg": 45.0}, ...]},
              "az": {...}},
     "fit": {...}}   # optional: how it was fitted

An axis left out (or null) has no correction.
"""

# Standard imports:
import csv
import json
from datetime import datetime, timezone
from pathlib import Path

# External imports:
import numpy as np

AXES = ('alt', 'az')
FORMAT = 'openpogs-pec'
VERSION = 1
NOMINAL_PERIOD = 2.0  # degrees of axis angle: one worm turn on a 180-tooth wheel (Celestron CPC)


class AxisPeriodicError:
    """The periodic error of one axis: E(theta) = sum_k A_k sin(2 pi k theta / P + phi_k).

    Args:
        period (float): P, degrees of axis angle.
        amplitudes (sequence of float): A_k, arcseconds of axis angle.
        phases (sequence of float): phi_k, degrees.
        harmonics (sequence of int, optional): k for each amplitude. Default 1, 2, ...
        wrap (bool, optional): Evaluate at theta modulo 360 (use for azimuth). Default False.
    """
    def __init__(self, period, amplitudes, phases, harmonics=None, wrap=False):
        self.period = float(period)
        assert self.period > 0, 'Period must be positive'
        self.amplitudes = np.array(amplitudes, dtype=float).reshape(-1)
        self.phases = np.array(phases, dtype=float).reshape(-1)
        if harmonics is None:
            harmonics = np.arange(1, self.amplitudes.size + 1)
        self.harmonics = np.array(harmonics, dtype=int).reshape(-1)
        assert self.amplitudes.size == self.phases.size == self.harmonics.size, \
            'Need one amplitude and one phase per harmonic'
        self.wrap = bool(wrap)

    def _arg(self, theta):
        theta = np.asarray(theta, dtype=float)
        if self.wrap:
            theta = theta % 360
        return (2 * np.pi * self.harmonics * theta[..., None] / self.period + np.deg2rad(self.phases))

    def error(self, theta):
        """E(theta) in arcseconds of axis angle, for theta in degrees (scalar or array)."""
        return np.sum(self.amplitudes * np.sin(self._arg(theta)), axis=-1)

    def slope(self, theta):
        """dE/dtheta in arcseconds per degree, for theta in degrees (scalar or array)."""
        return np.sum(self.amplitudes * 2 * np.pi * self.harmonics / self.period * np.cos(self._arg(theta)),
                      axis=-1)

    @property
    def rms(self):
        """float: RMS of E over a period, arcseconds."""
        return float(np.sqrt(np.sum(self.amplitudes ** 2) / 2))

    def to_dict(self):
        return {'period_deg': self.period,
                'harmonics': [{'k': int(k), 'amplitude_arcsec': float(a), 'phase_deg': float(p)}
                              for k, a, p in zip(self.harmonics, self.amplitudes, self.phases)]}

    @classmethod
    def from_dict(cls, d, wrap=False):
        h = d.get('harmonics', [])
        return cls(d['period_deg'], [x['amplitude_arcsec'] for x in h], [x['phase_deg'] for x in h],
                   [x['k'] for x in h], wrap=wrap)

    def __repr__(self):
        terms = ', '.join('k={} {:.1f}" {:.0f} deg'.format(k, a, p)
                          for k, a, p in zip(self.harmonics, self.amplitudes, self.phases))
        return 'AxisPeriodicError(period {:.4f} deg: {})'.format(self.period, terms)


class PeriodicErrorModel:
    """Periodic error of both axes of an alt-az mount. See the module documentation for the definition and units.

    Args:
        alt (AxisPeriodicError, optional): Altitude axis, None for no correction.
        az (AxisPeriodicError, optional): Azimuth axis, None for no correction. Evaluated at azimuth modulo 360.
        fit (dict, optional): How the model was fitted (kept in the JSON file).
    """
    def __init__(self, alt=None, az=None, fit=None):
        self.alt = alt
        self.az = az
        if az is not None:
            az.wrap = True
        self.fit = dict(fit) if fit else {}

    def _axes(self):
        return (self.alt, self.az)

    def error(self, alt_az):
        """numpy.ndarray: E (encoder minus true pointing) of (alt, az) in degrees of axis angle, at the reported
        axis angles alt_az (degrees, shape (2,) or (N, 2)). The true pointing is alt_az - error(alt_az)."""
        alt_az = np.asarray(alt_az, dtype=float)
        out = np.zeros_like(alt_az)
        for i, ax in enumerate(self._axes()):
            if ax is not None:
                out[..., i] = ax.error(alt_az[..., i]) / 3600
        return out

    def feedforward_rate(self, alt_az, rate_alt_az, dt=None):
        """The rate to add to the commanded axis rates so that the true pointing moves at rate_alt_az.

        Args:
            alt_az (sequence of float): Reported axis angles (degrees).
            rate_alt_az (sequence of float): Rates the true pointing should move at (degrees/s, axis).
            dt (float, optional): Time (s) the rates will be held. If given, the result is the average over that
                time (the change of E along the path divided by dt), which stays right when the axis moves through
                a good part of a period between commands. If None, the instantaneous rate.

        Returns:
            numpy.ndarray: (alt, az) feedforward in degrees/s of axis angle.
        """
        out = np.zeros(2)
        for i, (ax, th, v) in enumerate(zip(self._axes(), alt_az, rate_alt_az)):
            if ax is None:
                continue
            if dt is None or dt <= 0:
                s = float(ax.slope(th)) / 3600  # dE/dtheta, dimensionless
                out[i] = v * s / (1 - s)
            else:
                # Encoder rate u with u*dt - (E(th + u*dt) - E(th)) = v*dt; E' << 1 so this converges at once
                u = v
                for _ in range(3):
                    u = v + (float(ax.error(th + u * dt)) - float(ax.error(th))) / 3600 / dt
                out[i] = u - v
        return out

    def to_dict(self):
        return {'format': FORMAT, 'version': VERSION, 'angle': 'COM',
                'error': 'encoder minus true pointing',
                'units': {'period_deg': 'degrees of the reported axis angle (azimuth taken modulo 360)',
                          'amplitude_arcsec': 'arcseconds of axis angle (azimuth on the sky: times cos(alt))',
                          'phase_deg': 'degrees, E = sum A sin(2 pi k theta / P + phase)'},
                'axes': {name: (None if ax is None else ax.to_dict()) for name, ax in zip(AXES, self._axes())},
                'fit': self.fit}

    @classmethod
    def from_dict(cls, d):
        assert d.get('format') == FORMAT, 'Not a periodic error model (format {!r})'.format(d.get('format'))
        assert int(d.get('version', 0)) <= VERSION, 'Model version {} is newer than this code'.format(
            d.get('version'))
        axes = d.get('axes', {})
        return cls(alt=AxisPeriodicError.from_dict(axes['alt']) if axes.get('alt') else None,
                   az=AxisPeriodicError.from_dict(axes['az'], wrap=True) if axes.get('az') else None,
                   fit=d.get('fit'))

    def save(self, path):
        """Write the model to a JSON file."""
        Path(path).write_text(json.dumps(self.to_dict(), indent=2) + '\n')

    @classmethod
    def load(cls, path):
        """PeriodicErrorModel: Read a model from a JSON file written by save()."""
        return cls.from_dict(json.loads(Path(path).read_text()))

    def __repr__(self):
        return 'PeriodicErrorModel(alt={!r}, az={!r})'.format(self.alt, self.az)


# ---------------------------------------------------------------------------------------------------------------
# Fitting from a ControlLoopThread log


def find_tracker_csv(path):
    """pathlib.Path or None: The FineTracker_TrackingThread CSV of the same run as the ControlLoopThread CSV `path`:
    same time prefix, else the one in the same folder that started closest to it (within 2 minutes)."""
    path = Path(path)
    prefix = path.name.split('_')[0]
    same = path.with_name(prefix + '_FineTracker_TrackingThread.csv')
    if same.exists():
        return same
    try:
        t0 = _posix(_prefix_iso(prefix))
    except ValueError:
        return None
    best = None
    for f in path.parent.glob('*_FineTracker_TrackingThread.csv'):
        try:
            dt = abs(_posix(_prefix_iso(f.name.split('_')[0])) - t0)
        except ValueError:
            continue
        if dt < 120 and (best is None or dt < best[0]):
            best = (dt, f)
    return None if best is None else best[1]


def _prefix_iso(prefix):
    """PRIVATE: '2026-12-16T163536' -> '2026-12-16T16:35:36'."""
    day, hms = prefix.split('T')
    hms = ''.join(c for c in hms if c.isdigit())[:6]
    if len(hms) != 6:
        raise ValueError(prefix)
    return '{}T{}:{}:{}'.format(day, hms[:2], hms[2:4], hms[4:6])


def _posix(iso):
    d = datetime.fromisoformat(iso)
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.timestamp()


def _num(r, k):
    try:
        return float(r[k])
    except (TypeError, ValueError, KeyError):
        return np.nan


def read_control_loop_csv(path, pullin=5.0, exclude=(), tracker='auto', latency=0.0):
    """Read the fine-closed-loop steps of a ControlLoopThread CSV for fitting.

    Keeps FCL steps after the first `pullin` seconds of each FCL stretch, with a fine-camera measurement, outside
    the `exclude` windows.

    Each step's camera error was measured on an image taken some time before the loop step (0.4 s on 2026-12-16,
    0.9 s on 2026-12-08), while the axis kept moving. So the gap and the axis angle are taken at the image's time:
    from the fine tracker's log when there is one (the frame whose track the step used), else `latency` seconds
    before the step. The encoder and target angles are interpolated between loop steps.

    The axis angles are MOUNT_COM_* (the mount's reported angles) if the log has them, else MOUNT_MNT_* (the same
    when the alignment has no Alt0/Cvd/Cnp terms, as in the field tests).

    Args:
        path (str or pathlib.Path): The ControlLoopThread CSV.
        pullin (float): Seconds to drop at the start of each FCL stretch.
        exclude (sequence of (str, str)): UTC windows to drop, as ISO times ('2026-12-08T17:38:12').
        tracker (str, pathlib.Path or None): The FineTracker_TrackingThread CSV; 'auto' (default) to look for it
            next to `path` (find_tracker_csv()), None to use `latency`.
        latency (float): Seconds between image and loop step when there is no tracker log.

    Returns:
        dict: numpy arrays t (POSIX s of the image), theta_alt, theta_az (reported angles, deg, azimuth unwrapped),
            rate_alt, rate_az (target rates, deg/s), gap_alt, gap_az (encoder minus true pointing, arcsec of axis
            angle), latency (s); and 'timing': a description of where the image times came from.
    """
    path = Path(path)
    with open(path, newline='') as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise ValueError('{}: empty log'.format(path))
    com = 'MOUNT_COM_ALT' in rows[0]
    # Every step (all modes) for interpolating the angles
    t_all = np.array([_posix(r['T_UTC_ISO']) for r in rows])
    series = {}
    for ax in ('ALT', 'AZ'):
        for name, key in (('enc', ('MOUNT_COM_' if com else 'MOUNT_MNT_') + ax), ('mnt', 'MOUNT_MNT_' + ax),
                          ('targ', 'TARG_MNT_' + ax), ('rate', 'TARG_MNT_RATE_' + ax)):
            v = np.array([_num(r, key) for r in rows])
            good = np.isfinite(v)
            if ax == 'AZ' and name != 'rate':
                v[good] = np.rad2deg(np.unwrap(np.deg2rad(v[good])))
            series[name + '_' + ax.lower()] = (t_all[good], v[good])

    # Steps to use
    windows = [tuple(_posix(x) for x in w) for w in exclude]
    keep, fcl_start = [], None
    for t, r in zip(t_all, rows):
        if r['MODE'] != 'FCL':
            fcl_start = None
            continue
        if fcl_start is None:
            fcl_start = t
        if t < fcl_start + pullin or any(a <= t <= b for a, b in windows):
            continue
        if r.get('FINE_ALT_TRACK') in ('', 'None', None):  # No fine measurement: FB_ERR is a placeholder zero
            continue
        keep.append((t, r))
    if not keep:
        raise ValueError('{}: no fine-closed-loop steps after pull-in'.format(path))

    # Image times
    if tracker == 'auto':
        tracker = find_tracker_csv(path)
    t_step = np.array([k[0] for k in keep])
    if tracker is not None:
        with open(tracker, newline='') as f:
            frames = [r for r in csv.DictReader(f) if r.get('X_TRACK') not in ('', 'None', None)]
        ft_t = np.array([_posix(r['T_UTC_ISO']) for r in frames])
        ft_norm = np.array([np.hypot(_num(r, 'X_TRACK'), _num(r, 'Y_TRACK')) for r in frames])
        t_img = np.full(t_step.size, np.nan)
        for i, (t, r) in enumerate(keep):
            # The frame whose (derotated) track this step used: same length, the latest one before the step
            norm = np.hypot(_num(r, 'FINE_ALT_TRACK'), _num(r, 'FINE_AZ_TRACK'))
            j = np.nonzero((ft_t <= t + 0.05) & (ft_t > t - 5) & (np.abs(ft_norm - norm) <= 1e-6 * (1 + norm)))[0]
            if j.size:
                t_img[i] = ft_t[j[-1]]
        timing = 'image times from {} ({} of {} steps matched)'.format(Path(tracker).name,
                                                                        int(np.isfinite(t_img).sum()), t_step.size)
    else:
        t_img = t_step - latency
        timing = 'fixed latency {:.2f} s (no tracker log)'.format(latency)

    out = {'t': t_img, 'latency': t_step - t_img}
    fb = {ax: np.array([_num(r, 'FB_ERR_' + ax.upper()) for _, r in keep]) for ax in AXES}
    for ax in AXES:
        at = lambda name: np.interp(t_img, *series[name + '_' + ax])  # noqa: E731
        out['theta_' + ax] = at('enc')
        out['rate_' + ax] = at('rate')
        out['gap_' + ax] = (at('mnt') - at('targ') + fb[ax]) * 3600
    ok = np.all([np.isfinite(v) for v in out.values()], axis=0)
    out = {k: v[ok] for k, v in out.items()}
    out['timing'] = timing
    return out


def trend_degree(data, axis):
    """int: Degree of the polynomial in time for the slow part of the gap: at least 3 (as pe_analysis.py), more for
    long runs, but each polynomial wiggle (duration / degree) at least 3 worm periods long (at the axis' median
    rate), so that it can't take the worm term's place."""
    duration = float(np.ptp(data['t']))
    rate = max(float(np.median(np.abs(data['rate_' + axis]))), 1e-3)
    return int(np.clip(duration / (3 * NOMINAL_PERIOD / rate), 3, 20))


def _nuisance(data, axis):
    """PRIVATE: Columns for the slowly varying part of the gap: polynomial in time (trend_degree()), pointing-model
    terms, rate."""
    t = data['t'] - data['t'][0]
    x = 2 * t / max(t[-1], 1e-9) - 1
    alt, az = np.deg2rad(data['theta_alt']), np.deg2rad(data['theta_az'])
    if axis == 'az':  # tilt (tan alt sin/cos az), collimation (sec alt), non-perpendicularity (tan alt)
        model = [np.tan(alt) * np.sin(az), np.tan(alt) * np.cos(az), 1 / np.cos(alt), np.tan(alt)]
    else:  # tilt
        model = [np.sin(az), np.cos(az)]
    poly = np.polynomial.legendre.legvander(x, trend_degree(data, axis))
    return np.column_stack([poly] + model + [data['rate_' + axis]])


def _periodic(theta, period, harmonics, wrap):
    th = theta % 360 if wrap else theta
    return np.column_stack([f(2 * np.pi * k * th / period) for k in harmonics for f in (np.sin, np.cos)])


def _residual(A, y):
    coef, *_ = np.linalg.lstsq(A, y, rcond=None)
    return coef, y - A @ coef


def _inliers(y, n_sigma=5.0):
    """PRIVATE: Mask of points within n_sigma robust standard deviations of the median."""
    mad = np.median(np.abs(y - np.median(y))) * 1.4826
    return np.abs(y - np.median(y)) <= n_sigma * max(mad, 1e-9)


def fit_axis(data, axis, period=NOMINAL_PERIOD, period_range=(1.9, 2.1), harmonics=(1, 2)):
    """Fit the periodic error of one axis from read_control_loop_csv() data, together with the slow terms.

    Args:
        data (dict): From read_control_loop_csv().
        axis (str): 'alt' or 'az'.
        period (float or None): Fixed period in degrees (default 2.0); None to fit it within period_range.
        harmonics (sequence of int): Harmonics to fit, default (1, 2).

    Returns:
        tuple: (AxisPeriodicError, dict of fit statistics: rms_gap (arcsec of axis angle, after removing only the
            slow terms), rms_residual (after removing the periodic term too), n (points used), n_dropped
            (outliers), span_deg, cycles, trend_degree).
    """
    wrap = axis == 'az'
    theta, gap = data['theta_' + axis], data['gap_' + axis]
    N = _nuisance(data, axis)
    _, res = _residual(N, gap)
    use = _inliers(res)  # Drop disturbances against the slow terms first

    def best_period(use):
        candidates = [period] if period is not None else np.linspace(*period_range, 81)
        best = None
        for _ in range(1 if period is not None else 2):
            for p in candidates:
                A = np.column_stack([N, _periodic(theta, p, harmonics, wrap)])
                _, r = _residual(A[use], gap[use])
                if best is None or r @ r < best[0]:
                    best = (r @ r, p)
            step = (period_range[1] - period_range[0]) / 80
            candidates = np.linspace(best[1] - step, best[1] + step, 41)  # Refine around the best
        return best[1]

    p = best_period(use)
    A = np.column_stack([N, _periodic(theta, p, harmonics, wrap)])
    coef, _ = _residual(A[use], gap[use])
    use = _inliers(gap - A @ coef)  # Then against the full model
    p = best_period(use)
    A = np.column_stack([N, _periodic(theta, p, harmonics, wrap)])
    coef, res_full = _residual(A[use], gap[use])
    _, res_slow = _residual(N[use], gap[use])
    pc = coef[N.shape[1]:].reshape(-1, 2)  # rows: (sin, cos) coefficients per harmonic
    amps = np.hypot(pc[:, 0], pc[:, 1])
    phases = np.rad2deg(np.arctan2(pc[:, 1], pc[:, 0]))  # a sin x + b cos x = A sin(x + phi)
    span = float(np.ptp(theta[use]))
    stats = {'rms_gap': float(np.std(res_slow)), 'rms_residual': float(np.std(res_full)), 'n': int(use.sum()),
             'n_dropped': int((~use).sum()), 'span_deg': span, 'cycles': float(span / p),
             'trend_degree': trend_degree(data, axis)}
    return AxisPeriodicError(p, amps, phases, harmonics, wrap=wrap), stats


def fit_from_csv(path, period=NOMINAL_PERIOD, harmonics=(1, 2), pullin=5.0, exclude=(), tracker='auto',
                 latency=0.0, axes=AXES):
    """Fit a PeriodicErrorModel from a ControlLoopThread CSV with fine closed loop.

    Args:
        path (str or pathlib.Path): The ControlLoopThread CSV.
        period (float or None): Fixed period (degrees, default 2.0); None to fit it per axis in 1.9-2.1.
        harmonics (sequence of int): Harmonics, default (1, 2).
        pullin, exclude, tracker, latency: See read_control_loop_csv().
        axes (sequence of str): Axes to fit; the others get no correction.

    Returns:
        tuple: (PeriodicErrorModel, dict of per-axis fit statistics (see fit_axis()) plus 'timing').
    """
    data = read_control_loop_csv(path, pullin=pullin, exclude=exclude, tracker=tracker, latency=latency)
    fitted, stats = {}, {}
    for axis in axes:
        fitted[axis], stats[axis] = fit_axis(data, axis, period=period, harmonics=harmonics)
    stats['timing'] = data['timing']
    stats['median_latency_s'] = float(np.median(data['latency']))
    fit = {'source': Path(path).name, 'fitted': datetime.now(timezone.utc).isoformat(timespec='seconds'),
           'pullin_s': pullin, 'exclude': [list(w) for w in exclude], **stats}
    return PeriodicErrorModel(alt=fitted.get('alt'), az=fitted.get('az'), fit=fit), stats


def evaluate_on_csv(model, path, pullin=5.0, exclude=(), tracker='auto', latency=0.0):
    """How much of a run's encoder-to-sky gap the model predicts (use a run it wasn't fitted on).

    Per axis, the slow terms are fitted to the gap with and without the model's prediction subtracted. The RMS of
    the two residuals is about what the loop would have had to correct without and with the feedforward.

    Returns:
        dict: per axis: rms_without, rms_with (arcsec of axis angle), rms_removed (their quadrature difference,
            negative if the model made it worse), n.
    """
    data = read_control_loop_csv(path, pullin=pullin, exclude=exclude, tracker=tracker, latency=latency)
    out = {}
    for axis, ax in zip(AXES, (model.alt, model.az)):
        if ax is None:
            continue
        gap, N = data['gap_' + axis], _nuisance(data, axis)
        _, res = _residual(N, gap)
        use = _inliers(res)
        pred = ax.error(data['theta_' + axis])
        _, without = _residual(N[use], gap[use])
        _, with_ = _residual(N[use], gap[use] - pred[use])
        rw, rm = float(np.std(without)), float(np.std(with_))
        out[axis] = {'rms_without': rw, 'rms_with': rm,
                     'rms_removed': float(np.sign(rw - rm) * np.sqrt(abs(rw ** 2 - rm ** 2))), 'n': int(use.sum())}
    return out


def _describe(model, stats):
    lines = []
    for axis, ax in zip(AXES, (model.alt, model.az)):
        if ax is None:
            continue
        st = stats.get(axis, {})
        terms = ', '.join('k={}: {:.1f}" at {:+.0f} deg'.format(k, a, p)
                          for k, a, p in zip(ax.harmonics, ax.amplitudes, ax.phases))
        lines.append('  {:3s} period {:.4f} deg, {} | gap RMS {:.1f}" -> {:.1f}" without it ({} points, {:.0f} '
                     'cycles)'.format(axis, ax.period, terms, st.get('rms_gap', np.nan),
                                      st.get('rms_residual', np.nan), st.get('n', 0), st.get('cycles', 0)))
    return '\n'.join(lines)


def main(argv=None):
    """Command line: fit a model from a ControlLoopThread CSV, save it, and check it on other runs."""
    import argparse
    ap = argparse.ArgumentParser(prog='python -m openpogs.pec', description=main.__doc__)
    ap.add_argument('csv', help='ControlLoopThread CSV with fine closed loop')
    ap.add_argument('-o', '--output', help='JSON file to write the model to')
    ap.add_argument('--period', type=float, default=NOMINAL_PERIOD,
                    help='worm period in degrees of axis angle (default %(default)s)')
    ap.add_argument('--fit-period', action='store_true', help='fit the period (1.9-2.1 deg) instead')
    ap.add_argument('--harmonics', type=int, nargs='+', default=[1, 2], help='harmonics (default 1 2)')
    ap.add_argument('--pullin', type=float, default=5.0, help='seconds of FCL to drop at the start (default 5)')
    ap.add_argument('--exclude', nargs='*', default=[], metavar='START/END',
                    help='UTC windows to drop, e.g. 2026-12-08T17:38:12/2026-12-08T17:38:20')
    ap.add_argument('--latency', type=float, default=0.0,
                    help='camera latency (s) if the fine tracker log is missing (default 0)')
    ap.add_argument('--check', nargs='*', default=[], help='other runs to check the model on')
    args = ap.parse_args(argv)
    exclude = [tuple(w.split('/')) for w in args.exclude]
    model, stats = fit_from_csv(args.csv, period=None if args.fit_period else args.period,
                                harmonics=args.harmonics, pullin=args.pullin, exclude=exclude,
                                latency=args.latency)
    print('{}: {}'.format(Path(args.csv).name, stats['timing']))
    print(_describe(model, stats))
    if args.output:
        model.save(args.output)
        print('saved', args.output)
    for other in args.check:
        res = evaluate_on_csv(model, other, pullin=args.pullin, latency=args.latency)
        print('{}: '.format(Path(other).name) + '; '.join(
            '{} gap RMS {:.1f}" -> {:.1f}"'.format(axis, r['rms_without'], r['rms_with']) for axis, r in res.items()))


if __name__ == '__main__':
    main()
