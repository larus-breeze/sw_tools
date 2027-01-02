"""D-GNSS antenna geometry (ANT_BASELEN, ANT_SLAVE_DOWN, ANT_SLAVE_RIGHT, m) from the measured baseline.

The logged relPosNED vector (primary -> secondary antenna) is rotated into the body frame with the AHRS attitude
in straight flight. The length and the down component follow from roll and pitch and are well determined.
The lateral component is NOT observable this way: the AHRS yaw is derived from the D-GNSS heading with the
configured geometry, so the body-frame lateral component reproduces the configured ANT_SLAVE_RIGHT.
A wrong ANT_SLAVE_RIGHT shows up as a heading bias (see airspeed.span_estimate 'heading_bias');
it is reported, not applied.
Sign convention (lib D_GNSS_baseline.h): ANT_BASELEN < 0 = secondary antenna behind the primary one.
"""
import numpy as np
from .orientation import body_from_ned

HZ = 100


def antenna_geometry(d, configured):
    """d: parquet columns, configured: dict with ANT_BASELEN, ANT_SLAVE_DOWN, ANT_SLAVE_RIGHT"""
    rel = np.c_[d['relpos_north'], d['relpos_east'], d['relpos_down']]
    length = np.linalg.norm(rel, axis=1)
    roll = np.degrees(d['roll_angle'])
    straight = (d['ias'] > 18) & (d['circle_mode'] == 0) & (np.abs(roll) < 5) & (length > 0.1)
    idx = np.nonzero(straight)[0][::10]
    if len(idx) < 60 * HZ // 10:
        return {'error': 'no D-GNSS baseline in straight flight'}
    b = body_from_ned(rel[idx], roll[idx], np.degrees(d['pitch_angle'][idx]), np.degrees(d['yaw_angle'][idx]))
    L = float(np.median(length[idx]))
    front, right, down = (float(np.median(b[:, i])) for i in range(3))
    res = {'samples_10Hz': int(len(idx)), 'length': round(L, 3), 'length_sd': round(float(np.std(length[idx])), 3),
           'body_front': round(front, 3), 'body_right': round(right, 3), 'body_down': round(down, 3),
           'ANT_BASELEN': round(-L if front < 0 else L, 3),
           'ANT_SLAVE_DOWN': round(down, 3),
           'ANT_SLAVE_RIGHT': configured.get('ANT_SLAVE_RIGHT', 0.0)}
    return res
