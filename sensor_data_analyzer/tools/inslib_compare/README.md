# INSLIB full INS vs ins_vel

Scripts for comparing the INSLIB full INS, run in parallel inside the analyzer (`INSLIB_INS_COMPARISON`,
`src/inslib_ins_runner.h`), with the Larus ins_vel AHRS on recorded flights.
Findings: `INSLIB_feedback_2026-12-24.md`.

Python 3 with numpy, pandas and pyarrow.

## Environment variables

| Variable | Meaning |
|---|---|
| `INSLIB_COMPARE_WORK` | Work directory: `results/`, `runs/`, optionally its own `flights.tsv`. Default: current directory. |
| `FLIGHT_LOGS` | Root of the flight log tree. The paths in `flights.tsv` are relative to it. |
| `FLIGHT_DB` | Flight database for `select_flights.py`. |
| `INSLIB_OPTIONS` | Read by the analyzer: INSLIB option variants, see `inslib_ins_runner.h`. |

## Steps

1. `select_flights.py`: stratified flight set into `flights.tsv` (the set used for the findings is included).
2. `INSLIB_OPTIONS=... run_batch.py <variant> <analyzer> [jobs]`:
   - runs the analyzer per flight in `runs/<variant>/`, on a symlink to the log
   - `compare_ins.py` then writes `results/<variant>/<flight>.json` (statistics) and `.npz` (1 Hz difference trace)
   - the parquet is deleted afterwards
   - resumable: flights already done are skipped
   - `ONLY=<substring,...>` restricts the set
3. `aggregate.py <variant> ...`: pooled and per-flight tables into `results/<variant>.md`.
   Flights where both filters disagree with the GNSS velocity are reported as data problems and kept out of the
   pooled tables.
4. `compare_variants.py <variant> ...`: one table across variants into `results/variants.md`.

Compared samples: airborne, both filters valid for at least 300 s, GNSS fix, no GNSS-outage fallback.
