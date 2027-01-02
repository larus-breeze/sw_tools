"""Pitot span from full circles: GNSS velocity = k * R(delta) * TAS * heading unit vector + wind.

Per full circle (360 deg of heading change in the AHRS circling state) the wind is constant, so the
horizontal GNSS velocity v_g(t) is fitted linearly by
    v_g = a * TAS * u(t) + b * TAS * u_perp(t) + w,      u = (cos psi, sin psi), u_perp = (-sin psi, cos psi)
with the unknowns a, b, w_north, w_east.  k = hypot(a, b) is the TAS scale error (TAS_true = k * TAS),
delta = atan2(b, a) the direction of the air velocity relative to the heading (slip, angle of attack
projected by the bank, heading error, GNSS delay).  TAS is proportional to sqrt(span), so
    span_new = span_used * k^2.
"""
import numpy as np

HZ = 100
DECIMATE = 10                  # fit at 10 Hz
MAX_RESIDUAL = 1.0             # m/s rms
CIRCLE_DURATION = (12.0, 60.0)  # s for 360 deg


def circle_windows(d):
    """index arrays (100 Hz) of full circles within the AHRS circling state"""
    circling = d['circle_mode'] == 2
    yaw = np.unwrap(d['yaw_angle'])
    edges = np.diff(np.r_[0, circling.astype(int), 0])
    starts, stops = np.nonzero(edges == 1)[0], np.nonzero(edges == -1)[0]
    out = []
    for s, e in zip(starts, stops):
        i = s
        while i < e:
            turned = np.abs(yaw[i:e] - yaw[i])
            j = np.nonzero(turned >= 2 * np.pi)[0]
            if len(j) == 0:
                break
            j = i + j[0]
            if CIRCLE_DURATION[0] * HZ <= j - i <= CIRCLE_DURATION[1] * HZ:
                out.append(np.arange(i, j))
            i = j
    return out


def fit_circle(d, idx):
    idx = idx[::DECIMATE]
    tas, psi = d['tas'][idx], d['yaw_angle'][idx]
    vn, ve = d['velocity_north'][idx], d['velocity_east'][idx]
    c, s = np.cos(psi), np.sin(psi)
    n = len(idx)
    A = np.zeros((2 * n, 4))
    A[:n, 0], A[:n, 1], A[:n, 2] = tas * c, -tas * s, 1.0
    A[n:, 0], A[n:, 1], A[n:, 3] = tas * s, tas * c, 1.0
    y = np.r_[vn, ve]
    x, *_ = np.linalg.lstsq(A, y, rcond=None)
    rms = float(np.sqrt(np.mean((A @ x - y) ** 2)))
    return {'k': float(np.hypot(x[0], x[1])), 'delta_deg': float(np.degrees(np.arctan2(x[1], x[0]))),
            'wind': float(np.hypot(x[2], x[3])), 'rms': rms,
            'right': bool(np.median(d['roll_angle'][idx]) > 0), 'tas': float(np.median(tas))}


def span_estimate(d, span_used):
    fits = [fit_circle(d, w) for w in circle_windows(d)]
    good = [f for f in fits if f['rms'] < MAX_RESIDUAL and f['tas'] > 15]
    res = {'circles': len(fits), 'circles_used': len(good)}
    if len(good) < 5:
        res['error'] = 'fewer than 5 usable full circles'
        return res
    k = np.array([f['k'] for f in good])
    res['k_all'] = [round(float(v), 5) for v in k]
    res['k_median'] = round(float(np.median(k)), 4)
    res['k_iqr'] = [round(float(v), 4) for v in np.percentile(k, [25, 75])]
    res['span_used'] = span_used
    res['span_new'] = round(float(span_used * np.median(k) ** 2), 4)
    for side in ('left', 'right'):
        dl = [f['delta_deg'] for f in good if f['right'] == (side == 'right')]
        if dl:
            res['air_track_minus_heading_%s' % side] = round(float(np.median(dl)), 2)
    if 'air_track_minus_heading_left' in res and 'air_track_minus_heading_right' in res:
        # the angle of attack, projected by the bank, changes sign with the circling direction: the mean is the
        # heading error (+ mean slip + GNSS delay effects)
        res['heading_bias'] = round((res['air_track_minus_heading_left'] + res['air_track_minus_heading_right']) / 2, 2)
    res['wind_median'] = round(float(np.median([f['wind'] for f in good])), 1)
    return res
