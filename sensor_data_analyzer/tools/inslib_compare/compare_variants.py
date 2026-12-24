#!/usr/bin/env -S python3 -I
"""one table across INSLIB variants -> results/variants.md

usage: compare_variants.py <variant> [<variant> ...]
Same flight exclusions in every variant: not comparable or data problem in the "maginit" run.
"""
import os, sys, json, glob
import numpy as np

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
WORK = os.environ.get('INSLIB_COMPARE_WORK', os.getcwd())  # results/, runs/ and (optionally) flights.tsv
FLIGHTS = os.path.join(WORK, 'flights.tsv') if os.path.exists(os.path.join(WORK, 'flights.tsv')) else os.path.join(SCRIPTS, 'flights.tsv')


def load(v):
    J = {}
    for f in glob.glob(os.path.join(WORK, 'results', v, '*.json')):
        J[os.path.basename(f)[:-5]] = json.load(open(f))
    return J


def data_problem(r):
    vg = r['vel_minus_gnss']
    hor = all(max(vg[f]['n']['p99'], vg[f]['e']['p99']) > 3.0 for f in ('inslib', 'insvel'))
    ver = all(abs(vg[f]['d']['mean']) > 1.0 for f in ('inslib', 'insvel'))
    return hor or ver


ref = load('maginit')
use = sorted(t for t, r in ref.items() if 'error' not in r and not data_problem(r))


def pooled(v, t_sel, key, seg='cmp'):
    xs = []
    for t in t_sel:
        f = os.path.join(WORK, 'results', v, t + '.npz')
        if not os.path.exists(f):
            continue
        z = np.load(f)
        m = z['cmp']
        if seg == 'circling':
            m = m & (z['mode'] == 2) & ~z['dynamic']
        elif seg == 'dynamic':
            m = m & z['dynamic']
        xs.append(z[key][m])
    x = np.concatenate(xs) if xs else np.array([])
    x = x[np.isfinite(x)]
    return (np.sqrt((x * x).mean()), np.percentile(np.abs(x), 95), np.percentile(np.abs(x), 99.9)) if len(x) else (np.nan,) * 3


L = ['# INSLIB variants vs ins_vel', '',
     '%d flights (no data problems), same set in every variant. Attitude: INSLIB - ins_vel, deg, rms / p95 / p99.9 '
     'of the pooled 1 Hz samples. vel-GNSS: horizontal rms m/s at the GNSS epochs (ins_vel in brackets). '
     '"diverged": INSLIB vel-GNSS horizontal rms > 1 m/s. "late init": INSLIB initialized after takeoff.' % len(use), '']
hdr = '| variant | group | flights | roll | pitch | yaw | yaw circling | yaw dynamic | vel-GNSS hor | diverged | late init |'
L += [hdr, '|' + '---|' * (hdr.count('|') - 1)]
for v in sys.argv[1:]:
    J = load(v)
    for g, sel in (('D-GNSS', lambda r: r['d_gnss']), ('single', lambda r: not r['d_gnss'])):
        ts = [t for t in use if t in J and 'error' not in J[t] and sel(J[t])]
        if not ts:
            continue
        cell = lambda k, seg='cmp': '%.2f / %.2f / %.1f' % pooled(v, ts, k, seg)

        def hor(f):
            n = sum(J[t]['vel_minus_gnss'][f]['n']['n'] for t in ts)
            return np.sqrt(sum(J[t]['vel_minus_gnss'][f][c]['n'] * J[t]['vel_minus_gnss'][f][c]['rms'] ** 2
                               for t in ts for c in 'ne') / n)
        div = [t for t in ts if np.hypot(J[t]['vel_minus_gnss']['inslib']['n']['rms'], J[t]['vel_minus_gnss']['inslib']['e']['rms']) > 1.0]
        late = 0
        for t in ts:
            z = np.load(os.path.join(WORK, 'results', v, t + '.npz'))
            if J[t]['inslib_init_s'] is not None and J[t]['inslib_init_s'] > z['t'][np.argmax(z['air'])]:
                late += 1
        L.append('| %s | %s | %d | %s | %s | %s | %s | %s | %.2f (%.2f) | %d %s | %d |' % (
            v, g, len(ts), cell('d_roll'), cell('d_pitch'), cell('d_yaw'), cell('d_yaw', 'circling'), cell('d_yaw', 'dynamic'),
            hor('inslib'), hor('insvel'), len(div), ' '.join(div), late))
open(os.path.join(WORK, 'results', 'variants.md'), 'w').write('\n'.join(L) + '\n')
print('\n'.join(L))
