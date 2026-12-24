#!/usr/bin/env -S python3 -I
"""INSLIB full INS vs Larus ins_vel AHRS: per-flight difference statistics.

usage: compare_ins.py <flight.parquet> <out.json> [<trace.npz>]

Samples used ("cmp"): both filters initialized, airborne (circle_mode != ON_GROUND),
at least SETTLE_S after both became valid, GNSS fix, no GNSS-outage fallback.
Angles in degrees, velocities in m/s, gyro bias in deg/h, acc bias in m/s^2.
"""
import sys, json
import numpy as np
import pyarrow.parquet as pq

SETTLE_S = 300.0
FS = 100.0
ON_GROUND = 3

COLS = ['inslib_state', 'inslib_roll', 'inslib_pitch', 'inslib_yaw',
        'inslib_roll_sd', 'inslib_pitch_sd', 'inslib_yaw_sd',
        'inslib_vel_n', 'inslib_vel_e', 'inslib_vel_d', 'inslib_lat', 'inslib_lon', 'inslib_alt_msl',
        'inslib_acc_bias_x', 'inslib_acc_bias_y', 'inslib_acc_bias_z',
        'inslib_gyr_bias_x', 'inslib_gyr_bias_y', 'inslib_gyr_bias_z',
        'inslib_gnss_used', 'inslib_reinit', 'inslib_gnss_vel_residual',
        'insvel_valid', 'insvel_roll', 'insvel_pitch', 'insvel_yaw',
        'insvel_vel_n', 'insvel_vel_e', 'insvel_vel_d',
        'insvel_acc_bias_x', 'insvel_acc_bias_y', 'insvel_acc_bias_z',
        'insvel_gyr_bias_x', 'insvel_gyr_bias_y', 'insvel_gyr_bias_z',
        'gnss_fallback', 'circle_mode', 'acceleration_z', 'tas',
        'dev_roll_mag', 'dev_pitch_mag', 'dev_yaw_mag',
        'velocity_north', 'velocity_east', 'velocity_down', 'nanoseconds', 'sat_fix_type',
        'latitude', 'longitude', 'position_up', 'rel_heading', 'inslib_auto_zupt_active', 'speed_ground']


def wrap(x):
    return (x + np.pi) % (2 * np.pi) - np.pi


def stats(x):
    x = np.asarray(x, dtype=np.float64)
    x = x[np.isfinite(x)]
    if len(x) == 0:
        return None
    a = np.abs(x)
    return dict(n=int(len(x)), mean=float(x.mean()), std=float(x.std()), rms=float(np.sqrt((x * x).mean())),
                p50=float(np.percentile(a, 50)), p95=float(np.percentile(a, 95)),
                p99=float(np.percentile(a, 99)), max=float(a.max()))


def main():
    path, out_json = sys.argv[1], sys.argv[2]
    out_npz = sys.argv[3] if len(sys.argv) > 3 else None
    names = set(pq.read_schema(path).names)
    t = pq.read_table(path, columns=[c for c in COLS if c in names]).to_pandas()
    n = len(t)
    g = lambda c: t[c].to_numpy()

    lib_ok = g('inslib_state') > 0
    vel_ok = g('insvel_valid') > 0
    both = lib_ok & vel_ok
    air = g('circle_mode') != ON_GROUND
    fix = (g('sat_fix_type').astype(int) & 1) > 0
    fallback = g('gnss_fallback') > 0
    # settle: SETTLE_S after both became valid (and again after an INSLIB re-init)
    reinit = g('inslib_reinit')
    idx_both = np.flatnonzero(both)
    res = dict(file=path, rows=n, minutes=n / FS / 60.0)
    if len(idx_both) == 0:
        res['error'] = 'filters never both valid'
        json.dump(res, open(out_json, 'w'), indent=1)
        return
    # sample index since the last (re)start of either filter
    k = np.arange(n)
    restart = np.r_[True, (both[1:] & ~both[:-1]) | (np.diff(reinit) != 0)]
    last_restart = np.maximum.accumulate(np.where(restart, k, 0))
    settled = both & ((k - last_restart) >= SETTLE_S * FS)
    cmp_ = settled & air & fix & ~fallback

    first_fix = int(np.argmax(fix)) if fix.any() else -1
    res.update(first_fix_s=first_fix / FS, inslib_init_s=int(np.argmax(lib_ok)) / FS if lib_ok.any() else None,
               insvel_init_s=int(np.argmax(vel_ok)) / FS if vel_ok.any() else None,
               inslib_reinits=int(reinit.max()), inslib_gnss_used=int(g('inslib_gnss_used').max()),
               airborne_min=float(air.sum() / FS / 60), cmp_min=float(cmp_.sum() / FS / 60),
               fallback_min=float((fallback & air).sum() / FS / 60),
               d_gnss=bool(((g('sat_fix_type').astype(int) & 3) == 3).mean() > 0.5))
    if cmp_.sum() < 60 * FS:
        res['error'] = 'less than 1 min comparable'
        json.dump(res, open(out_json, 'w'), indent=1)
        return

    deg = np.degrees
    d_att = {a: deg(wrap(g('inslib_' + a) - g('insvel_' + a))) for a in ('roll', 'pitch', 'yaw')}
    d_type = {a: deg(wrap(g('dev_%s_mag' % a) - g('insvel_' + a))) for a in ('roll', 'pitch', 'yaw')}
    d_vel = {c: g('inslib_vel_' + c) - g('insvel_vel_' + c) for c in 'ned'}

    load = -g('acceleration_z') / 9.81
    roll_abs = np.abs(deg(g('insvel_roll')))
    dynamic = (load < 0.3) | (load > 2.5) | (roll_abs > 75)
    mode = g('circle_mode')
    segs = {'all': cmp_, 'straight': cmp_ & (mode == 0) & ~dynamic, 'transition': cmp_ & (mode == 1) & ~dynamic,
            'circling': cmp_ & (mode == 2) & ~dynamic, 'dynamic': cmp_ & dynamic}
    res['segments_min'] = {s: float(m.sum() / FS / 60) for s, m in segs.items()}

    res['att_inslib_minus_insvel'] = {s: {a: stats(d_att[a][m]) for a in d_att} for s, m in segs.items() if m.sum() > 100}
    res['att_ahrs_type_minus_insvel'] = {s: {a: stats(d_type[a][m]) for a in d_type} for s, m in segs.items() if m.sum() > 100}
    res['vel_inslib_minus_insvel'] = {s: {c: stats(d_vel[c][m]) for c in d_vel} for s, m in segs.items() if m.sum() > 100}

    # velocity vs GNSS at the GNSS epochs; the GNSS velocity is ~70..80 ms old:
    # compare with the filter velocity that many samples earlier
    delay = 8 if res['d_gnss'] else 7
    new = np.r_[False, np.diff(g('nanoseconds')) != 0] & cmp_
    e = np.flatnonzero(new)
    e = e[e >= delay]
    gv = {c: g(col)[e] for c, col in zip('ned', ('velocity_north', 'velocity_east', 'velocity_down'))}
    res['vel_minus_gnss'] = {
        f: {c: stats(g('%s_vel_%s' % (f, c))[e - delay] - gv[c]) for c in 'ned'} for f in ('inslib', 'insvel')}

    # yaw vs the raw D-GNSS heading (both fuse it, residual only), where available
    if res['d_gnss']:
        h = (g('sat_fix_type').astype(int)[e] & 3) == 3
        eh = e[h]
        res['yaw_minus_dgnss_heading'] = {
            f: stats(deg(wrap(g(f + '_yaw')[eh - delay] - g('rel_heading')[eh]))) for f in ('inslib', 'insvel')}

    # INSLIB position vs GNSS (sanity), horizontal m and vertical m
    lat0 = np.radians(np.nanmedian(g('latitude')[e]))
    dn = np.radians(g('inslib_lat')[e - delay] - g('latitude')[e]) * 6371e3
    de = np.radians(g('inslib_lon')[e - delay] - g('longitude')[e]) * 6371e3 * np.cos(lat0)
    res['inslib_pos_minus_gnss'] = dict(horizontal=stats(np.hypot(dn, de)),
                                        vertical=stats(g('inslib_alt_msl')[e - delay] - g('position_up')[e]))

    # biases over the comparable samples
    m = cmp_
    res['gyr_bias_deg_h'] = {f: {ax: stats(deg(g('%s_gyr_bias_%s' % (f, ax))[m]) * 3600) for ax in 'xyz'}
                             for f in ('inslib', 'insvel')}
    res['gyr_bias_diff_deg_h'] = {ax: stats(deg(g('inslib_gyr_bias_' + ax)[m] - g('insvel_gyr_bias_' + ax)[m]) * 3600)
                                  for ax in 'xyz'}
    res['acc_bias'] = {f: {ax: stats(g('%s_acc_bias_%s' % (f, ax))[m]) for ax in 'xyz'} for f in ('inslib', 'insvel')}
    res['inslib_sd_deg'] = {a: stats(deg(g('inslib_%s_sd' % a)[m])) for a in ('roll', 'pitch', 'yaw')}

    # convergence: differences in the first SETTLE_S after both valid
    i0 = idx_both[0]
    early = np.zeros(n, bool)
    early[i0:i0 + int(SETTLE_S * FS)] = True
    early &= both
    res['early_att_inslib_minus_insvel'] = {a: stats(d_att[a][early]) for a in d_att}

    # INSLIB's automatic ZUPT/ZARU while airborne and moving (columns of newer analyzer builds)
    if 'inslib_auto_zupt_active' in t:
        az = g('inslib_auto_zupt_active') > 0
        res['inslib_auto_zupt_airborne_moving'] = int((az & air & (g('speed_ground') > 5.0)).sum())

    json.dump(res, open(out_json, 'w'), indent=1)

    if out_npz:
        s = slice(0, n, int(FS))  # 1 Hz trace
        np.savez_compressed(out_npz, t=np.arange(n)[s] / FS, cmp=cmp_[s], both=both[s], air=air[s], mode=mode[s],
                            dynamic=dynamic[s], fallback=fallback[s],
                            **{'d_' + a: d_att[a][s] for a in d_att}, **{'t_' + a: d_type[a][s] for a in d_type},
                            **{'dv_' + c: d_vel[c][s] for c in d_vel},
                            **{'sd_' + a: deg(g('inslib_%s_sd' % a))[s] for a in ('roll', 'pitch', 'yaw')},
                            roll=deg(g('insvel_roll'))[s])


if __name__ == '__main__':
    main()
