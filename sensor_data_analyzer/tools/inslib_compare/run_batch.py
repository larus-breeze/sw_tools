#!/usr/bin/env -S python3 -I
"""run the analyzer (with the parallel INSLIB INS) on flights.tsv, keep stats + 1 Hz trace, drop the parquet

usage: run_batch.py <variant> [<analyzer>] [jobs]
results in results/<variant>/<flight>.{json,npz,txt}
"""
import os, sys, subprocess, csv, shutil
from concurrent.futures import ThreadPoolExecutor

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
WORK = os.environ.get('INSLIB_COMPARE_WORK', os.getcwd())  # results/, runs/ and (optionally) flights.tsv
FLIGHTS = os.path.join(WORK, 'flights.tsv') if os.path.exists(os.path.join(WORK, 'flights.tsv')) else os.path.join(SCRIPTS, 'flights.tsv')
LOGS = os.environ.get('FLIGHT_LOGS', '.')  # root of the flight log tree, file paths in flights.tsv are relative to it
PY = sys.executable
variant = sys.argv[1]
analyzer = os.path.abspath(sys.argv[2]) if len(sys.argv) > 2 else shutil.which('larus_emulator')
jobs = int(sys.argv[3]) if len(sys.argv) > 3 else 6
out = os.path.join(WORK, 'results', variant)
os.makedirs(out, exist_ok=True)
flights = [r['file'] for r in csv.DictReader(open(FLIGHTS), delimiter='\t')]
if os.environ.get('ONLY'):  # comma separated substrings of the flight paths
    flights = [f for f in flights if any(o in f for o in os.environ['ONLY'].split(','))]


def one(rel):
    name = os.path.basename(rel)[:-5]
    tag = rel.split('/')[0][:8] + '_' + name
    if os.path.exists(os.path.join(out, tag + '.json')):
        return tag, 'done before'
    work = os.path.join(WORK, 'runs', variant, tag)
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    os.symlink(os.path.join(LOGS, rel), os.path.join(work, name + '.lrsx'))
    try:
        p = subprocess.run([analyzer, name + '.lrsx'], cwd=work, capture_output=True, text=True,
                           errors='replace', timeout=2400)
        rc = p.returncode
        log = p.stdout + p.stderr
    except subprocess.TimeoutExpired:
        rc, log = 'timeout', ''
    open(os.path.join(out, tag + '.txt'), 'w').write('rc=%s\n' % rc + log[-20000:])
    pqf = os.path.join(work, name + '.lrsx.parquet')
    if not os.path.exists(pqf):
        return tag, 'no parquet rc=%s' % rc
    q = subprocess.run([PY, '-I', os.path.join(SCRIPTS, 'compare_ins.py'), pqf,
                        os.path.join(out, tag + '.json'), os.path.join(out, tag + '.npz')],
                       capture_output=True, text=True)
    shutil.rmtree(work, ignore_errors=True)
    return tag, 'rc=%s compare=%d %s' % (rc, q.returncode, q.stderr[-300:])


with ThreadPoolExecutor(jobs) as ex:
    for tag, msg in ex.map(one, flights):
        print(tag, msg, flush=True)
