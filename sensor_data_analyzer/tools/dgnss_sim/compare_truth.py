#!/usr/bin/env -S python3 -I
"""Attitude / wind of a simulation run vs the reference ("truth") run of the same log.
usage: compare_truth.py reference.parquet run.parquet label"""
import sys
import numpy as np
import pyarrow.parquet as pq

cols = ['roll_angle', 'pitch_angle', 'yaw_angle', 'wind_north', 'wind_east', 'ias', 'circle_mode']
a = pq.read_table(sys.argv[1], columns=cols)
b = pq.read_table(sys.argv[2], columns=cols)
A = {c: a.column(c).to_numpy().astype(float) for c in cols}
B = {c: b.column(c).to_numpy().astype(float) for c in cols}
n = min(len(A['ias']), len(B['ias']))
air = (A['ias'][:n] > 15)
circ = air & (A['circle_mode'][:n] >= 2)
bank = np.degrees(np.abs(A['roll_angle'][:n]))
out = [f"{sys.argv[3]:28s}"]
for c in ['roll_angle', 'pitch_angle', 'yaw_angle']:
    e = np.degrees(np.angle(np.exp(1j * (B[c][:n] - A[c][:n]))))
    out.append(f"{c.split('_')[0]} rms {np.sqrt(np.mean(e[air]**2)):6.3f} p99 {np.percentile(np.abs(e[air]), 99):6.2f}")
    if c == 'yaw_angle':
        s = air & (bank > 30)
        out.append(f"yaw@bank>30 mean {np.mean(e[s]):+6.3f} rms {np.sqrt(np.mean(e[s]**2)):6.3f}")
w = np.hypot(B['wind_north'][:n] - A['wind_north'][:n], B['wind_east'][:n] - A['wind_east'][:n])
out.append(f"wind rms {np.sqrt(np.mean(w[air]**2)):5.2f} circling {np.sqrt(np.mean(w[circ]**2)):5.2f} m/s")
print(" | ".join(out) + f"   (rows {len(A['ias'])}/{len(B['ias'])})")
