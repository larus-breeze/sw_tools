#!/usr/bin/env -S python3 -I
"""Stratified flight set for the INSLIB INS vs ins_vel comparison -> flights.tsv"""
import sqlite3, random

import os
DB = os.environ.get('FLIGHT_DB', 'flights.sqlite')  # flight database (table flights)
DROPPED = ('260509_085446', '260517_084510', '260522_084110', '260608_105608', '260613_110734',
           '260517_092609', '260530_092130', '260807_060230', '260808_063040', '260808_110200',
           '260808_135336', '260809_133700', '260810_160708', '260812_035319', '260812_090738')

c = sqlite3.connect(DB)
base = ("select file, year, d_gnss, airborne_min, categories, aerobatics, aircraft, hardware_id from flights "
        "where (quality_flags is null or quality_flags='') and (analysis_error is null or analysis_error='') ")
rows = [r for r in c.execute(base) if not any(d in r[0] for d in DROPPED)]
rnd = random.Random(20261224)
pick = {}


def take(cands, k, why):
    cands = [r for r in cands if r[0] not in pick]
    # at most one flight per sensor and stratum
    rnd.shuffle(cands)
    seen = set()
    for r in cands:
        if len([1 for v in pick.values() if v[1] == why]) >= k:
            break
        if r[7] in seen:
            continue
        seen.add(r[7])
        pick[r[0]] = (r, why)


for year in range(2022, 2027):
    for dg in (0, 1):
        take([r for r in rows if r[1] == year and r[2] == dg and 40 < r[3] < 300], 3, 'y%d_%s' % (year, 'dgnss' if dg else 'single'))
take([r for r in rows if r[5] and r[3] > 15], 4, 'aerobatics')
take([r for r in rows if 'wave' in (r[4] or '') and r[3] > 60], 3, 'wave')
take([r for r in rows if 'cross-country' in (r[4] or '') and r[3] >= 300], 3, 'long_xc')

with open('flights.tsv', 'w') as f:
    f.write('file\tstratum\tyear\td_gnss\tairborne_min\tcategories\taerobatics\taircraft\n')
    for file, (r, why) in sorted(pick.items(), key=lambda x: x[1][1]):
        f.write('\t'.join(map(str, (file, why, r[1], r[2], r[3], r[4], r[5], r[6]))) + '\n')
print(len(pick), 'flights,', round(sum(v[0][3] for v in pick.values()) / 60, 1), 'h airborne')
