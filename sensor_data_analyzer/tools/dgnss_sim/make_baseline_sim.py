#!/usr/bin/env -S python3 -I
"""Synthetic D-GNSS baselines for an arbitrary antenna geometry (analyzer LARUS_DGNSS_SIM).

The attitude of a reference run (q0..q3 of its parquet, the main AHRS) is taken as truth.
For every D-GNSS epoch: relPosNED = R(truth at the epoch time - delay) * b * L + noise,
relPosHeading = azimuth of relPosNED (0 .. 2 pi, as the receiver reports it).

usage: make_baseline_sim.py reference.parquet out.bin L down right [sigma_h_m sigma_v_m]
  L < 0: secondary antenna behind the primary (same convention as ANT_BASELENGTH)
"""
import sys
import numpy as np
import pyarrow.parquet as pq

ref, out = sys.argv[1], sys.argv[2]
L, down, right = map(float, sys.argv[3:6])
sh = float(sys.argv[6]) if len(sys.argv) > 6 else 0.005
sv = float(sys.argv[7]) if len(sys.argv) > 7 else 0.010
DELAY_ROWS = 8   # D_GNSS_HEADING_DELAY: the heading arrives 80 ms after its time of validity

cols = ['q0', 'q1', 'q2', 'q3', 'day', 'hour', 'minute', 'second', 'nanoseconds', 'sat_fix_type']
t = pq.read_table(ref, columns=cols)
d = {c: t.column(c).to_numpy() for c in cols}
key = (d['day'].astype(np.int64) * 86400000 + d['hour'].astype(np.int64) * 3600000
       + d['minute'].astype(np.int64) * 60000 + d['second'].astype(np.int64) * 1000
       + np.trunc(d['nanoseconds'].astype(np.int64) / 1e6).astype(np.int64))
first = np.r_[True, key[1:] != key[:-1]]
idx = np.where(first & (d['sat_fix_type'].astype(int) & 1 != 0))[0]
idx = idx[idx >= DELAY_ROWS]
i = idx - DELAY_ROWS
w, x, y, z = (d[c][i].astype(np.float64) for c in ['q0', 'q1', 'q2', 'q3'])
R = np.empty((len(i), 3, 3))
R[:, 0, 0] = 1 - 2 * (y * y + z * z); R[:, 0, 1] = 2 * (x * y - w * z); R[:, 0, 2] = 2 * (x * z + w * y)
R[:, 1, 0] = 2 * (x * y + w * z); R[:, 1, 1] = 1 - 2 * (x * x + z * z); R[:, 1, 2] = 2 * (y * z - w * x)
R[:, 2, 0] = 2 * (x * z - w * y); R[:, 2, 1] = 2 * (y * z + w * x); R[:, 2, 2] = 1 - 2 * (x * x + y * y)

length = abs(L)
front = np.sqrt(max(length ** 2 - down ** 2 - right ** 2, 0.0)) * (-1 if L < 0 else 1)
b = np.array([front, right, down])
rng = np.random.default_rng(1)
rel = np.einsum('nij,j->ni', R, b)
rel += rng.normal(0, 1, rel.shape) * np.array([sh, sh, sv])
heading = np.mod(np.arctan2(rel[:, 1], rel[:, 0]), 2 * np.pi)

rec = np.zeros(len(i), dtype=[('key', '<i4'), ('n', '<f4'), ('e', '<f4'), ('d', '<f4'), ('h', '<f4')])
rec['key'] = key[idx]; rec['n'] = rel[:, 0]; rec['e'] = rel[:, 1]; rec['d'] = rel[:, 2]; rec['h'] = heading
order = np.argsort(rec['key'], kind='stable')
rec = rec[order]
_, uniq = np.unique(rec['key'], return_index=True)
rec[uniq].tofile(out)
el = np.degrees(np.arcsin(b[2] / length))
print(f"{out}: {len(uniq)} epochs, body baseline front/right/down {front:+.3f}/{right:+.3f}/{down:+.3f} m"
      f" (elevation {-el:+.1f} deg up), noise {sh * 1000:.0f}/{sv * 1000:.0f} mm")
