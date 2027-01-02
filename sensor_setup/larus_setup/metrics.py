"""Attitude statistics of one analyzer run: the observations the mounting angles are derived from.

- roll before takeoff: median roll 0.5 .. 3 s before the ground roll starts (wings held level) -> roll zero
- circling: median pitch and bank in left and right circles (20 .. 50 deg bank, IAS > 18 m/s, AHRS circling state)
    pitch zero: (pitch_left + pitch_right) / 2 is set to the target circling pitch (default -1.5 deg)
    yaw:        a yaw error dpsi of the mounting tilts the computed pitch by +-dpsi * sin(bank) in right / left
                circles: dpsi = (pitch_left - pitch_right) / (2 sin(bank))
- straight flight at steady speed: pitch per IAS bin (check: at best-glide speed about the glide angle)
- earth field error (compass calibration quality), heading - GNSS track in straight flight (information)
"""
import numpy as np

HZ = 100
AIRBORNE_IAS = 15.0         # m/s
CIRCLING_BANK = (20.0, 50.0)  # deg
CIRCLING_IAS = 18.0         # m/s
MIN_CIRCLING_S = 60         # per direction
STEADY_PIECE_S = 10         # straight flight pieces with steady speed
STEADY_IAS_SD = 1.0         # m/s


def _stats_field(B, E, idx):
    if len(idx) < 30 * HZ:
        return None
    e = B[idx] - E[idx]
    return {'rms_err_uT': round(float(np.sqrt(np.mean(np.sum(e ** 2, axis=1)))), 2),
            'abs_B_uT': round(float(np.linalg.norm(B[idx], axis=1).mean()), 2)}


def flight_metrics(d):
    """d: dict of parquet columns (analyzer.COLUMNS). Returns a dict (degrees, s, m/s)."""
    res = {}
    ias = d['ias']
    air = np.nonzero(ias > AIRBORNE_IAS)[0]
    res['airborne_min'] = round(len(air) / HZ / 60, 1)
    if len(air) < 5 * 60 * HZ:
        res['error'] = 'less than 5 min airborne'
        return res
    res['started_in_air'] = bool(air[0] < 10 * HZ)
    roll, pitch = np.degrees(d['roll_angle']), np.degrees(d['pitch_angle'])

    # ground roll start: end of the last standstill (ground speed < 0.5 m/s for >= 2 s) before the airborne part
    still = np.convolve(d['speed_ground'][:air[0]] < 0.5, np.ones(2 * HZ), 'valid') >= 2 * HZ
    if still.any():
        i_move = int(np.nonzero(still)[0][-1]) + 2 * HZ
        res['ground_roll_to_airborne_s'] = round((air[0] - i_move) / HZ, 1)
        w = slice(max(0, i_move - 3 * HZ), max(0, i_move - HZ // 2))
        if w.stop - w.start > HZ:
            res['roll_before_takeoff'] = round(float(np.median(roll[w])), 2)
            res['roll_before_takeoff_sd'] = round(float(np.std(roll[w])), 2)
        rest = np.nonzero((ias[:i_move] < 3) & (d['speed_ground'][:i_move] < 0.3))[0][-30 * HZ:]
        if len(rest) > 3 * HZ:
            res['rest_pitch'] = round(float(np.median(pitch[rest])), 2)
            res['rest_roll'] = round(float(np.median(roll[rest])), 2)

    # circling
    circ = air[(d['circle_mode'][air] == 2) & (np.abs(roll[air]) > CIRCLING_BANK[0]) &
               (np.abs(roll[air]) < CIRCLING_BANK[1]) & (ias[air] > CIRCLING_IAS)]
    cl = {}
    for name, m in (('left', circ[roll[circ] < 0]), ('right', circ[roll[circ] > 0])):
        if len(m) > 20 * HZ:
            cl[name] = {'s': int(len(m) / HZ), 'pitch': round(float(np.median(pitch[m])), 2),
                        'bank': round(float(np.median(np.abs(roll[m]))), 1),
                        'ias': round(float(np.median(ias[m])), 1)}
    res['circling'] = cl
    if len(cl) == 2:
        sb = np.sin(np.radians((cl['left']['bank'] + cl['right']['bank']) / 2))
        res['circling_pitch'] = round((cl['left']['pitch'] + cl['right']['pitch']) / 2, 2)
        res['yaw_error'] = round((cl['left']['pitch'] - cl['right']['pitch']) / (2 * sb), 2)

    # roll in straight flight from the lateral specific force (ball centred): information / fallback
    st = air[(d['circle_mode'][air] == 0) & (np.abs(roll[air]) < 5) & (ias[air] > CIRCLING_IAS)]
    if len(st) > 30 * HZ:
        res['roll_straight_flight'] = round(float(np.degrees(np.arctan(
            np.median(d['dev_acc_right'][st] / -d['dev_acc_down'][st])))), 2)
        herr = (np.degrees(d['yaw_angle'][st] - d['track_ground'][st]) + 180) % 360 - 180
        res['heading_minus_track_straight'] = round(float(np.median(herr)), 1)

    # straight flight at steady speed: pitch per 2 m/s IAS bin (check of the pitch zero against the glide angle)
    ok = (ias > CIRCLING_IAS) & (d['circle_mode'] == 0) & (np.abs(roll) < 5) & \
         (np.abs(np.degrees(d['turn_rate'])) < 3)
    edges = np.diff(np.r_[0, ok.astype(int), 0])
    pieces = []
    for a, b in zip(np.nonzero(edges == 1)[0], np.nonzero(edges == -1)[0]):
        for c in range(a, b - STEADY_PIECE_S * HZ + 1, STEADY_PIECE_S * HZ):
            sl = slice(c, c + STEADY_PIECE_S * HZ)
            if np.std(ias[sl]) < STEADY_IAS_SD:
                pieces.append((np.median(ias[sl]), np.median(pitch[sl])))
    if pieces:
        p = np.array(pieces)
        table = []
        for lo in range(18, 50, 2):
            sel = (p[:, 0] >= lo) & (p[:, 0] < lo + 2)
            if sel.sum() >= 3:
                table.append({'ias': [lo, lo + 2], 'pieces': int(sel.sum()), 'pitch': round(float(np.median(p[sel, 1])), 2)})
        res['straight_pitch_by_ias'] = table

    # earth field error: compass calibration quality (after the first 5 airborne minutes)
    B = np.c_[d['magnetic_north'], d['magnetic_east'], d['magnetic_down']]
    E = np.c_[d['dev_nav_ind_expected_north'], d['dev_nav_ind_expected_east'], d['dev_nav_ind_expected_down']]
    res['field_after_5min'] = _stats_field(B, E, air[air >= air[0] + 5 * 60 * HZ])
    res['model_field'] = [round(float(v), 2) for v in np.median(E[air], axis=0)]
    res['circling_min'] = round(float(np.sum(d['circle_mode'][air] > 0)) / HZ / 60, 1)
    return res


def corrections(m, circling_pitch_target):
    """attitude errors (computed - true) in degrees: roll from the roll before takeoff (wings held level),
    pitch from the circling pitch, yaw from the left / right circling pitch difference. None if not observable."""
    d_pitch = None if m.get('circling_pitch') is None else m['circling_pitch'] - circling_pitch_target
    return m.get('roll_before_takeoff'), d_pitch, m.get('yaw_error')
