#!/usr/bin/env -S python3 -I
"""aggregate results/<variant>/*.json|npz -> results/<variant>.md

usage: aggregate.py <variant> [<variant> ...]
"""
import os, sys, json, glob, csv
import numpy as np

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
WORK = os.environ.get('INSLIB_COMPARE_WORK', os.getcwd())  # results/, runs/ and (optionally) flights.tsv
FLIGHTS = os.path.join(WORK, 'flights.tsv') if os.path.exists(os.path.join(WORK, 'flights.tsv')) else os.path.join(SCRIPTS, 'flights.tsv')
strata = {}
for r in csv.DictReader(open(FLIGHTS), delimiter='\t'):
    tag = r['file'].split('/')[0][:8] + '_' + os.path.basename(r['file'])[:-5]
    strata[tag] = r['stratum']


def pooled_rms(items):
    items = [s for s in items if s]
    n = sum(s['n'] for s in items)
    return np.sqrt(sum(s['n'] * s['rms'] ** 2 for s in items) / n) if n else np.nan


def pct(x, q):
    x = x[np.isfinite(x)]
    return np.percentile(np.abs(x), q) if len(x) else np.nan


def dist(x):
    x = x[np.isfinite(x)]
    if len(x) == 0:
        return '| - | - | - | - | -'
    return '| %+.2f | %.2f | %.2f | %.2f | %.1f' % (x.mean(), np.sqrt((x * x).mean()), pct(x, 95), pct(x, 99), np.abs(x).max())


def report(variant):
    rd = os.path.join(WORK, 'results', variant)
    J = {}
    for f in sorted(glob.glob(os.path.join(rd, '*.json'))):
        tag = os.path.basename(f)[:-5]
        J[tag] = json.load(open(f))
    L = ['# INSLIB INS vs ins_vel, variant "%s"' % variant, '']
    ok = {t: r for t, r in J.items() if 'error' not in r}
    bad = {t: r for t, r in J.items() if 'error' in r}
    txts = sorted(glob.glob(os.path.join(rd, '*.txt')))
    failed = [os.path.basename(t)[:-4] for t in txts if os.path.basename(t)[:-4] not in J]
    L.append('%d flights evaluated, %.1f h compared (airborne, both filters settled %d s, GNSS fix, no outage fallback)'
             % (len(ok), sum(r['cmp_min'] for r in ok.values()) / 60, 300))
    if bad:
        L.append('not comparable: ' + ', '.join('%s (%s)' % (t, r['error']) for t, r in bad.items()))
    if failed:
        L.append('analyzer failed: ' + ', '.join(failed))
    # data problems: BOTH filters disagree with the GNSS velocity (GNSS / log defects, not filter differences)
    def data_problem(r):
        vg = r['vel_minus_gnss']
        hor = all(max(vg[f]['n']['p99'], vg[f]['e']['p99']) > 3.0 for f in ('inslib', 'insvel'))
        ver = all(abs(vg[f]['d']['mean']) > 1.0 for f in ('inslib', 'insvel'))
        return hor or ver
    dp = sorted(t for t, r in ok.items() if data_problem(r))
    if dp:
        L.append('')
        L.append('excluded from the pooled tables as data problems (both filters disagree with the GNSS velocity, '
                 'p99 > 3 m/s horizontal or |mean| > 1 m/s vertical): ' + ', '.join(dp))
        for t in dp:
            r = ok.pop(t)
            vg = r['vel_minus_gnss']
            L.append('- %s: vel-GNSS p99 N/E/D INSLIB %.1f/%.1f/%.1f, ins_vel %.1f/%.1f/%.1f, mean D INSLIB %+.1f ins_vel %+.1f m/s' % (
                t, *(vg[f][c]['p99'] for f in ('inslib', 'insvel') for c in 'ned'), vg['inslib']['d']['mean'], vg['insvel']['d']['mean']))
        L.append('')
        L.append('%d flights in the pooled tables, %.1f h compared' % (len(ok), sum(r['cmp_min'] for r in ok.values()) / 60))
    L.append('')

    # pooled distributions from the 1 Hz traces
    tr = {}
    for t in ok:
        z = np.load(os.path.join(rd, t + '.npz'))
        tr[t] = {k: z[k] for k in z.files}
    groups = [('all flights', lambda t: True), ('D-GNSS', lambda t: ok[t]['d_gnss']),
              ('single GNSS', lambda t: not ok[t]['d_gnss'])]
    for title, sel in groups:
        ts = [t for t in tr if sel(t)]
        if not ts:
            continue
        L.append('## %s: attitude difference INSLIB - ins_vel, deg (%d flights, pooled 1 Hz samples)' % (title, len(ts)))
        L.append('')
        L.append('| segment | axis | n | mean | rms | p95 | p99 | max | AHRS_type - ins_vel rms | p95 |')
        L.append('|---|---|---|---|---|---|---|---|---|---|')
        for seg, segmask in (('all', lambda z: z['cmp']),
                             ('straight', lambda z: z['cmp'] & (z['mode'] == 0) & ~z['dynamic']),
                             ('transition', lambda z: z['cmp'] & (z['mode'] == 1) & ~z['dynamic']),
                             ('circling', lambda z: z['cmp'] & (z['mode'] == 2) & ~z['dynamic']),
                             ('dynamic (n<0.3, n>2.5 or bank>75)', lambda z: z['cmp'] & z['dynamic'])):
            for a in ('roll', 'pitch', 'yaw'):
                x = np.concatenate([tr[t]['d_' + a][segmask(tr[t])] for t in ts])
                y = np.concatenate([tr[t]['t_' + a][segmask(tr[t])] for t in ts])
                y = y[np.isfinite(y)]
                L.append('| %s | %s | %d %s | %.2f | %.2f |' % (seg, a, len(x), dist(x), np.sqrt((y * y).mean()) if len(y) else np.nan, pct(y, 95)))
        L.append('')
        L.append('velocity difference INSLIB - ins_vel, m/s')
        L.append('')
        L.append('| segment | axis | n | mean | rms | p95 | p99 | max |')
        L.append('|---|---|---|---|---|---|---|---|')
        for seg, segmask in (('all', lambda z: z['cmp']), ('straight', lambda z: z['cmp'] & (z['mode'] == 0)),
                             ('circling', lambda z: z['cmp'] & (z['mode'] == 2))):
            for c in 'ned':
                x = np.concatenate([tr[t]['dv_' + c][segmask(tr[t])] for t in ts])
                L.append('| %s | %s | %d %s |' % (seg, c, len(x), dist(x)))
        L.append('')

    L.append('## velocity vs GNSS (at the GNSS epochs, filter delayed by the GNSS latency), pooled rms m/s')
    L.append('')
    L.append('| group | INSLIB N | E | D | ins_vel N | E | D |')
    L.append('|---|---|---|---|---|---|---|')
    for title, sel in groups:
        ts = [t for t in ok if sel(t)]
        if ts:
            L.append('| %s | ' % title + ' | '.join('%.3f' % pooled_rms([ok[t]['vel_minus_gnss'][f][c] for t in ts])
                                                    for f in ('inslib', 'insvel') for c in 'ned') + ' |')
    ts = [t for t in ok if 'yaw_minus_dgnss_heading' in ok[t]]
    if ts:
        L.append('')
        L.append('yaw - raw D-GNSS heading (antenna correction not applied, both filters fuse it), pooled rms deg: INSLIB %.2f, ins_vel %.2f'
                 % (pooled_rms([ok[t]['yaw_minus_dgnss_heading']['inslib'] for t in ts]),
                    pooled_rms([ok[t]['yaw_minus_dgnss_heading']['insvel'] for t in ts])))
    L.append('')

    L.append('## per flight')
    L.append('')
    L.append('| flight | stratum | D-GNSS | cmp min | roll rms | pitch rms | yaw rms | yaw p99 | AHRS_type yaw rms | vel-GNSS hor rms INSLIB / ins_vel | INSLIB pos hor rms m | gyro bias diff rms x/y/z deg/h | INSLIB reinit | early yaw max |')
    L.append('|---|---|---|---|---|---|---|---|---|---|---|---|---|---|')
    for t, r in sorted(ok.items(), key=lambda x: strata.get(x[0], '')):
        a = r['att_inslib_minus_insvel']['all']
        ty = r['att_ahrs_type_minus_insvel']['all']['yaw']
        vg = r['vel_minus_gnss']
        hor = lambda f: np.hypot(vg[f]['n']['rms'], vg[f]['e']['rms'])
        gb = r['gyr_bias_diff_deg_h']
        L.append('| %s | %s | %s | %.0f | %.2f | %.2f | %.2f | %.1f | %.1f | %.2f / %.2f | %.1f | %.0f/%.0f/%.0f | %d | %.0f |' % (
            t, strata.get(t, ''), 'y' if r['d_gnss'] else 'n', r['cmp_min'], a['roll']['rms'], a['pitch']['rms'],
            a['yaw']['rms'], a['yaw']['p99'], ty['rms'], hor('inslib'), hor('insvel'),
            r['inslib_pos_minus_gnss']['horizontal']['rms'], gb['x']['rms'], gb['y']['rms'], gb['z']['rms'],
            r['inslib_reinits'], r['early_att_inslib_minus_insvel']['yaw']['max'] if r['early_att_inslib_minus_insvel']['yaw'] else np.nan))
    L.append('')
    open(os.path.join(WORK, 'results', variant + '.md'), 'w').write('\n'.join(L) + '\n')
    print('\n'.join(L))


for v in sys.argv[1:]:
    report(v)
