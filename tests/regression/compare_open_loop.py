"""Compare open-loop tracking between the original pypogs code and the current code.

Runs the full System (target, alignment, control loop, mount driver) tracking simulated satellite passes with the
simulated Celestron mount, once with pypogs as of REFERENCE_COMMIT and once with the working tree, and compares the
control loop logs.

The control loop runs on the computer's clock, so two runs never match exactly, not even two runs of the same code.
The reference code is therefore run twice: the difference between those two runs is the normal run-to-run variation,
and the current code must stay within it (plus a small margin).

Usage (takes about 2 minutes; the runs of each pass happen in parallel):

    python tests/regression/compare_open_loop.py [--duration SECONDS] [--keep FOLDER]

Exit status 0 if the current code behaves like the reference, 1 if not.
"""

import argparse
import csv
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import numpy as np

REFERENCE_COMMIT = '11dc4da'
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
RUNNER = Path(__file__).resolve().parent / 'open_loop_run.py'

# Simulated passes over Athens (see open_loop_run.py): start time (UTC) at the given seconds before culmination
PASSES = {
    'moderate (58 deg, az 1.6 deg/s)': ('2026-10-17T07:35:30', 30),
    'near zenith (76 deg, az 4.1 deg/s, rate limited)': ('2026-10-18T06:47:07', 20),
}

# Allowed margin on top of the reference run-to-run variation
RATE_MARGIN = 0.005  # deg/s
ERROR_MARGIN = 2.0  # arcsec


def extract_reference(folder):
    """Extract pypogs and tetra3 at REFERENCE_COMMIT into folder."""
    archive = subprocess.run(['git', '-C', str(REPO_ROOT), 'archive', REFERENCE_COMMIT, 'pypogs', 'tetra3'],
                             capture_output=True, check=True).stdout
    subprocess.run(['tar', '-x', '-C', str(folder)], input=archive, check=True)


def load_log(csv_file):
    """Read the control loop log. Returns dict of numpy arrays: t (s since start), commanded and target rates,
    pointing error (arcsec, azimuth scaled by cos(alt))."""
    with open(csv_file) as f:
        rows = list(csv.DictReader(f))
    t_utc = [datetime.fromisoformat(r['T_UTC_ISO']) for r in rows]
    col = lambda name: np.array([float(r[name]) for r in rows])
    targ_alt, targ_az = col('TARG_MNT_ALT'), col('TARG_MNT_AZ')
    err_alt = (targ_alt - col('MOUNT_MNT_ALT')) * 3600
    err_az = ((targ_az - col('MOUNT_MNT_AZ') + 180) % 360 - 180) * 3600 * np.cos(np.deg2rad(targ_alt))
    return {'t_utc': t_utc,
            'modes': {r['MODE'] for r in rows},
            'cmd_alt': col('FB_COMMAND_ALT'), 'cmd_az': col('FB_COMMAND_AZ'),
            'targ_rate_az': col('TARG_MNT_RATE_AZ'),
            'saturated': np.array([r['FB_SATURATED'] == 'True' for r in rows]),
            'err': np.hypot(err_alt, err_az)}


def seconds(log, start):
    return np.array([(t - start).total_seconds() for t in log['t_utc']])


def compare(logs, start):
    """logs: {'reference': , 'reference again': , 'current': }. Prints a table, returns True if current is OK."""
    t0 = datetime.fromisoformat(start)
    ref = logs['reference']
    t_ref = seconds(ref, t0)
    settle = t_ref > 2  # Ignore the first 2 s while the controller settles

    def rate_difference(other):
        """Largest difference of commanded rates from the reference run, interpolated to the reference times."""
        t = seconds(other, t0)
        inside = settle & (t_ref >= t[0]) & (t_ref <= t[-1])
        diffs = [np.abs(np.interp(t_ref[inside], t, other[key]) - ref[key][inside]).max()
                 for key in ('cmd_alt', 'cmd_az')]
        return max(diffs)

    rows = []
    for name, log in logs.items():
        t = seconds(log, t0)
        err = log['err'][t > 2]
        rows.append((name, len(t), np.diff(t).mean(), np.sqrt(np.mean(err ** 2)), err.max(),
                     np.abs(log['cmd_az']).max(), log['saturated'].sum(), ','.join(sorted(log['modes'])),
                     rate_difference(log) if log is not ref else 0.0))
    print('  {:<16}{:>6}{:>9}{:>11}{:>11}{:>12}{:>10}{:>6}{:>14}'.format(
        'run', 'loops', 'period', 'RMS error', 'max error', 'max az cmd', 'saturated', 'mode', 'rate vs ref'))
    for r in rows:
        print('  {:<16}{:>6}{:>8.3f}s{:>10.1f}"{:>10.1f}"{:>8.3f}°/s{:>10}{:>6}{:>10.4f}°/s'.format(*r))

    (_, _, _, rms_ref, max_ref, *_), (_, _, _, rms_ref2, max_ref2, *_, diff_ref2), \
        (_, _, _, rms_cur, max_cur, *_, diff_cur) = rows
    checks = [
        ('commanded rates match the reference', diff_cur <= 2 * diff_ref2 + RATE_MARGIN,
         '{:.4f} <= {:.4f}°/s'.format(diff_cur, 2 * diff_ref2 + RATE_MARGIN)),
        ('RMS pointing error', rms_cur <= max(rms_ref, rms_ref2) * 1.5 + ERROR_MARGIN,
         '{:.1f}" <= {:.1f}"'.format(rms_cur, max(rms_ref, rms_ref2) * 1.5 + ERROR_MARGIN)),
        ('max pointing error', max_cur <= max(max_ref, max_ref2) * 1.5 + ERROR_MARGIN,
         '{:.1f}" <= {:.1f}"'.format(max_cur, max(max_ref, max_ref2) * 1.5 + ERROR_MARGIN)),
        ('same control modes', logs['current']['modes'] == ref['modes'], str(sorted(ref['modes']))),
    ]
    ok = True
    for label, passed, detail in checks:
        print('  {} {}: {}'.format('PASS' if passed else 'FAIL', label, detail))
        ok &= bool(passed)
    return ok


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--duration', type=float, default=40, help='seconds to track each pass (default 40)')
    parser.add_argument('--keep', type=Path, help='folder to keep the logs in (default: temporary)')
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        work = args.keep or tmp
        reference_root = tmp / 'reference'
        reference_root.mkdir()
        extract_reference(reference_root)
        roots = {'reference': reference_root, 'reference again': reference_root, 'current': REPO_ROOT}
        all_ok = True
        for pass_name, (culmination, before) in PASSES.items():
            start = (datetime.fromisoformat(culmination) - np.timedelta64(before, 's').astype(object)).isoformat()
            print('\nPass: {}, tracking {} s from {} UTC'.format(pass_name, args.duration, start))
            procs = {}
            for run_name, root in roots.items():
                out = work / pass_name.split()[0] / run_name.replace(' ', '_')
                out.mkdir(parents=True, exist_ok=True)
                for old in out.glob('*.csv'):
                    old.unlink()
                procs[run_name] = subprocess.Popen(
                    [sys.executable, str(RUNNER), str(root), str(out), start, str(args.duration)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            logs = {}
            for run_name, proc in procs.items():
                stdout, stderr = proc.communicate(timeout=args.duration + 120)
                if proc.returncode != 0:
                    print(stderr)
                    raise RuntimeError(run_name + ' run failed')
                logs[run_name] = load_log(stdout.strip().splitlines()[-1])
            all_ok &= compare(logs, start)
        if args.keep:
            print('\nLogs kept in', args.keep)
    print('\nRESULT:', 'current code tracks like the reference' if all_ok else 'DIFFERENCES FOUND')
    return 0 if all_ok else 1


if __name__ == '__main__':
    sys.exit(main())
