"""Offline validation of the periodic error correction on field logs: fit on one pass, predict another.

For each ControlLoopThread CSV given (with fine closed loop, and its FineTracker CSV next to it), fits the worm-period
model (openpogs.pec, period 2 degrees, harmonics 1 and 2) and prints:

1. Per pass: amplitude and phase of each harmonic per axis, and the encoder-to-sky gap RMS (after removing the slow
   terms) without and with the pass's own fit.
2. Every model on every other pass: the gap RMS without and with the model's prediction. This is what the
   feedforward would have removed on a pass it had not seen. Passes of one power session share the hand
   controller's axis counts; passes of different sessions may not.
3. Within each pass: fit on one half, predict the other half.
4. The fundamental's phase of each pass relative to the first one.

The gap is in arcseconds of axis angle (azimuth on the sky is that times cos(altitude)).

Usage:

    python tests/regression/pec_validation.py RUN_ControlLoopThread.csv [...] [--exclude START/END ...]

--exclude drops UTC windows (ISO times, e.g. 2026-12-08T17:38:12/2026-12-08T17:38:20) from whichever pass they fall
in. Prints the tables; no exit status checks.
"""

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from openpogs import pec  # noqa: E402


def iso(posix):
    return datetime.fromtimestamp(posix, timezone.utc).isoformat()


def wrap(deg):
    return (deg + 180) % 360 - 180


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('runs', nargs='+', type=Path, help='ControlLoopThread CSVs')
    ap.add_argument('--exclude', nargs='*', default=[], metavar='START/END', help='UTC windows to drop')
    ap.add_argument('--pullin', type=float, default=5.0, help='seconds of FCL to drop at the start (default 5)')
    args = ap.parse_args()
    exclude = [tuple(w.split('/')) for w in args.exclude]
    names = [p.name.split('_')[0] for p in args.runs]

    print('1. Fit per pass (period 2 deg; amplitude in arcsec of axis angle, phase in deg)\n')
    models = []
    for name, path in zip(names, args.runs):
        model, stats = pec.fit_from_csv(path, pullin=args.pullin, exclude=exclude)
        models.append(model)
        print('{}: {}, median latency {:.2f} s'.format(name, stats['timing'], stats['median_latency_s']))
        for axis in pec.AXES:
            ax, st = getattr(model, axis), stats[axis]
            terms = '  '.join('k={}: {:5.1f}" {:+5.0f}'.format(k, a, p)
                              for k, a, p in zip(ax.harmonics, ax.amplitudes, ax.phases))
            print('  {:3s} {} | gap {:5.1f}" -> {:5.1f}" | {:4d} points, {:3.0f} cycles'.format(
                axis, terms, st['rms_gap'], st['rms_residual'], st['n'], st['cycles']))

    print('\n2. Model of one pass on another: gap RMS without -> with the prediction (arcsec of axis angle)\n')
    for i, model in enumerate(models):
        for j, path in enumerate(args.runs):
            if i == j:
                continue
            res = pec.evaluate_on_csv(model, path, pullin=args.pullin, exclude=exclude)
            print('  model {} on {}: '.format(names[i], names[j]) + ' | '.join(
                '{} {:5.1f}" -> {:5.1f}" ({:+4.0f}%)'.format(axis, r['rms_without'], r['rms_with'],
                                                             100 * (r['rms_with'] / r['rms_without'] - 1))
                for axis, r in res.items()))

    print('\n3. Within a pass: fit on one half, predict the other\n')
    for name, path in zip(names, args.runs):
        data = pec.read_control_loop_csv(path, pullin=args.pullin, exclude=exclude)
        t_step = data['t'] + data['latency']
        mid = np.median(t_step)
        halves = {'first': (iso(t_step.min() - 10), iso(mid)), 'second': (iso(mid), iso(t_step.max() + 10))}
        for fit_half, test_half in (('first', 'second'), ('second', 'first')):
            model, _ = pec.fit_from_csv(path, pullin=args.pullin, exclude=exclude + [halves[test_half]])
            res = pec.evaluate_on_csv(model, path, pullin=args.pullin, exclude=exclude + [halves[fit_half]])
            print('  {} fit {:6s} half, predict {:6s}: '.format(name, fit_half, test_half) + ' | '.join(
                '{} {:5.1f}" -> {:5.1f}" ({:+4.0f}%), phase {:+4.0f}'.format(
                    axis, r['rms_without'], r['rms_with'], 100 * (r['rms_with'] / r['rms_without'] - 1),
                    getattr(model, axis).phases[0]) for axis, r in res.items()))

    print('\n4. Fundamental phase relative to {} (deg)\n'.format(names[0]))
    for name, model in zip(names, models):
        print('  {}: '.format(name) + ' | '.join(
            '{} {:+4.0f} ({:4.1f}")'.format(axis, wrap(getattr(model, axis).phases[0]
                                                         - getattr(models[0], axis).phases[0]),
                                            getattr(model, axis).amplitudes[0]) for axis in pec.AXES))


if __name__ == '__main__':
    main()
