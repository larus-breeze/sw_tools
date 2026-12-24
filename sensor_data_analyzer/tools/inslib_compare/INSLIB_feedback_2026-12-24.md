# INSLIB full INS (ins.c) on recorded glider flights: comparison with the Larus ins_vel AHRS

Statement for the INSLIB developer, 2026-12-24.
INSLIB as in sw_sensor_algorithms commit cc84a7b ("INSLIB update.", 2026-11-15), `INSLIB/ins.c` 6720 lines.

## Summary

We ran INSLIB's full INS (`ins_init` / `ins_update`) in the Larus sensor data analyzer in parallel to our
ins_vel-based AHRS (INSLIB `ins_vel`), on 42 recorded glider flights (37 usable, 107 h compared).
Both filters got identical, identically prepared measurements; nothing flows back from the INS into the navigator.

- **Numerically INSLIB is solid.** Across 5 option variants × 42 flights (about 650 filter hours) there was not a single
  fuse failure, invalid input, health reset or forced re-acquisition. No NaN, no crash.
- **With a dual-antenna D-GNSS heading INSLIB agrees with ins_vel very closely**: roll 0.2–0.3°, pitch 0.3–0.5°,
  yaw 0.4° rms. The velocity agrees with GNSS as well as ins_vel does (0.35 vs 0.34 m/s rms) once the
  acceleration-dependent GNSS velocity noise is switched off (finding 3).
- **With a single GNSS receiver (u-blox M9N, no heading) INSLIB is not robust enough for us**: depending on the options,
  2–6 of 21 flights diverge (velocity errors up to 840 m/s, position errors of km to tens of km, yaw errors up to 180°),
  while ins_vel stays at 0.26 m/s rms against GNSS on the same data. The INS never notices: no re-acquisition,
  no health reset, and the reported attitude sigmas stay below 1.5°.

The single-GNSS failures have four separate causes, each reproducible. In order of importance:

| # | Finding | Effect on our flights |
|---|---|---|
| 1 | Auto-ZUPT velocity gate opens when the GNSS velocity sigma exceeds 0.5 m/s, even if that velocity says 30–50 m/s | False zero-velocity updates in straight gliding flight. One fusion: pitch +27°, velocity ×0.27, then no recovery. 4 of 5 divergences in the "tuned" variant. |
| 2 | Auto-init heading bootstrap reads only `init.magnetic_n`, not the vector set by `ins_set_world_model()` | "Initial heading unknown" start. In single GNSS the yaw was not recovered for hours, while reporting sigma < 1°. |
| 3 | GNSS velocity noise grows with acceleration (0.2 / 0.3 m/s per m/s², 5 s envelope) | Velocity and attitude follow the GNSS less tightly in turns; at 5 g aerobatics +10 m/s sigma. |
| 4 | 3D entry gate (velocity sigma 0.25 m/s horizontal / 0.30 m/s vertical) too tight for a single M9N on the ground | 13 of 21 single-GNSS flights initialize only in flight (3 s … 48 min after takeoff). In-flight bootstraps in aerobatics lose the heading for good (finding 5). |

## Setup

- Sensor: Larus glider sensor, consumer MEMS IMU at 100 Hz, magnetometer (calibrated in flight), GNSS 10 Hz
  (older 2022 logs 5 Hz). D-GNSS: two u-blox F9 receivers (moving base), heading at 10 Hz. Single GNSS: u-blox M9N.
- Wrapper: `sw_tools`, branch `inslib_ins_compare`, `sensor_data_analyzer/src/inslib_ins_runner.h`.
  Library side, branch `inslib_ins_compare` of sw_sensor_algorithms (one const getter only).
- Measurements, exactly as fed to ins_vel (see `NAV_Algorithms/AHRS_ins_vel.cpp`):
  - `acc`, `gyr`: calibrated body-frame IMU, `Qll_diag` = 0 (INSLIB defaults), `strapdown_dt_sec` = 0.01, timestamp += 10 ms.
  - `mag`: calibrated, slope-limited body induction divided by the expected field strength, `Qll_diag` = 0.05² per axis.
    World model `magnetic_n` = expected NED induction (IGRF/WMM), normalized, via `ins_set_world_model()` every sample
    and (after finding 2) also in `init.magnetic_n`. `mag_field_check_disable = true` (field normalized).
  - `gnss_vel`: NED, `Qll` = diag(s², s², (r·s)²), s = max(sAcc, 0.1 m/s), r = vAcc/hAcc clamped to 1…4 (2 if not reported).
    `gnss_delay_ms` = 80 (D-GNSS) / 70 (M9N).
  - `gnss_pos`: lat/lon, ellipsoid height = MSL + geoid separation. `Qll` = diag(hAcc², hAcc², vAcc²),
    floors 0.5 / 0.75 m (1.5 / 2.5 m if not reported). This is the only input ins_vel does not get.
  - `yaw` (D-GNSS only): relPosHeading with antenna-alignment correction, sigma = max(heading accuracy, 0.16°),
    `yaw_delay_ms` = 80, once per GNSS epoch.
  - `zero_velocity_update`: on ground and (no fix or ground speed < 0.3 m/s), as for ins_vel.
  - Options: `auto_init = true`, everything else 0 (defaults) unless stated.
  - FP environment: `feholdexcept()`, then `feclearexcept(FE_UNDERFLOW | FE_INEXACT)` around `ins_update()`
    (the analyzer traps FP exceptions). No other exception was ever raised.
- Flights: 42, stratified over 2022–2026, D-GNSS / single GNSS, long cross-country (5–8 h), wave, aerobatics
  (including 4 aerobatic programmes with −2.8 … +5.3 g), winch, aerotow and self-launch.
  5 flights with defective GNSS data (both filters disagree with the GNSS velocity) are excluded from the statistics.
- Compared samples: airborne, both filters initialized for ≥ 300 s, GNSS fix, no GNSS outage.
- Variants (environment variable `INSLIB_OPTIONS` of the wrapper):
  - `default`: as above, but `init.magnetic_n` = 0
  - `maginit`: `init.magnetic_n` set
  - `noaccscale`: + `gnss_vel_noise_acc_scale_hor/ver = -1`, `gnss_acc_envelope_tau_sec = -1`
  - `loosegates`: maginit + start gates 0.5 / 1.0 m/s, stop gates 1.0 / 2.0 m/s
  - `tuned`: noaccscale + loose gates

## Results

INSLIB − ins_vel, pooled 1 Hz samples. Attitude in degrees as rms / p95 / p99.9. Velocity vs GNSS is the horizontal rms
at the GNSS epochs, with the filter output taken one GNSS latency earlier (ins_vel in brackets).

| Variant | Group | Roll | Pitch | Yaw | Vel − GNSS, m/s | Diverged flights | Initialized after takeoff |
|---|---|---|---|---|---|---|---|
| default | D-GNSS (16) | 0.29 / 0.61 / 2.0 | 0.54 / 1.21 / 3.1 | 0.40 / 0.08 / 1.4 | 0.49 (0.34) | 0 | 0 |
| default | single (21) | 2.87 / 7.47 / 19.8 | 1.55 / 3.10 / 16.7 | 31.4 / 81.2 / 178 | 15.0 (0.26) | 5 | 13 |
| maginit | D-GNSS | 0.29 / 0.61 / 2.0 | 0.54 / 1.21 / 3.1 | 0.40 / 0.08 / 1.4 | 0.49 (0.34) | 0 | 0 |
| maginit | single | 0.71 / 0.32 / 6.7 | 0.40 / 0.50 / 5.2 | 6.69 / 1.37 / 122 | 3.92 (0.26) | 3 | 13 |
| noaccscale | D-GNSS | 0.21 / 0.38 / 1.5 | 0.43 / 0.84 / 2.8 | 0.40 / 0.05 / 1.2 | 0.35 (0.34) | 0 | 0 |
| noaccscale | single | 0.67 / 0.24 / 6.6 | 0.39 / 0.41 / 5.6 | 7.67 / 1.05 / 134 | 4.64 (0.26) | 2 | 13 |
| loosegates | D-GNSS | 0.29 / 0.60 / 1.9 | 0.46 / 1.00 / 2.5 | 0.40 / 0.08 / 1.4 | 0.50 (0.34) | 0 | 0 |
| loosegates | single | 1.22 / 0.40 / 21.6 | 2.22 / 0.52 / 41.2 | 2.80 / 1.33 / 57.4 | 20.8 (0.24) | 6 | 0 |
| tuned | D-GNSS | 0.20 / 0.38 / 1.3 | 0.30 / 0.69 / 1.4 | 0.40 / 0.05 / 1.2 | 0.35 (0.34) | 0 | 0 |
| tuned | single | 1.09 / 0.32 / 20.2 | 2.21 / 0.43 / 41.3 | 1.79 / 1.04 / 22.9 | 21.0 (0.24) | 5 | 0 |

"Diverged" means INSLIB velocity − GNSS horizontal rms > 1 m/s over the flight. ins_vel never exceeded that on these flights.

Outside the diverged flights the two filters are close in every flight phase. Example, maginit D-GNSS: straight flight
roll 0.12°, pitch 0.50°, yaw 0.01° rms; circling roll 0.41°, pitch 0.75°, yaw 0.14°; aerobatic / high-g samples
roll 0.31°, pitch 0.45°. For scale: our older complementary-filter AHRS differs from ins_vel by 0.7–0.9° in roll
and pitch on the same samples.

## Findings in detail

### 1. Auto-ZUPT velocity gate opens at high speed when the GNSS velocity is only moderately accurate

- **Code:** `ins_auto_zupt_record_ext_vel()` (ins.c:5351) stores a GNSS velocity for the gate only if
  `ins_cov_stddev_within(Qll, 0.5, 0.5)`, i.e. every axis sigma ≤ `INS_AUTOZUPT_DEFAULT_MAX_VEL_STDDEV_MPS` = 0.5 m/s.
  If no velocity was stored within `INS_AUTOZUPT_EXT_VEL_MAX_AGE_SEC` (2 s), `ins_auto_zupt_velocity_gate_ok()`
  (ins.c:5333) returns true: the gate is "not applied" and the IMU stillness test alone decides.
- **What happens:** an M9N reports sAcc 0.26–0.37 m/s in flight, so the vertical sigma is 0.52–0.74 m/s (with r = 2)
  and the observation is dropped. In calm, straight gliding flight the IMU passes the stillness test (|f| ≈ g,
  low variance, ~1°/s rotation). INSLIB then injects a zero-velocity update at 30–50 m/s.
- **The documented reason for the accuracy check doesn't hold here:** the ins.h comment says "a low speed reported with
  a large uncertainty is not evidence of standstill". True, but a *high* speed with a 0.6 m/s sigma is very strong
  evidence of motion, and it is discarded as well.
- **Evidence:** in-flight auto-ZUPTs at GNSS ground speed > 5 m/s, counted with a trace on `diag.n_auto_zupt`:

  | Flight | maginit | tuned | GNSS speed at the ZUPTs |
  |---|---|---|---|
  | 0d406a4d_220726_104110 | 0 | 193 | 45–51 m/s |
  | 06347617_260418_093153 | 4 | 23 | 33–34 m/s |
  | 72416759_231021_113842 | 0 | 16 | 14–34 m/s |
  | 0d426a4c_220730_104220 | 0 | 4 | 30–37 m/s |

  With the default stop gates (0.4 / 0.5 m/s) the INS often isn't in the 3D solution in these conditions, which hides
  the problem. With wider gates it shows up.
- **One such update, flight 0d426a4c_220730_104220, sample 1492489** (straight flight, GNSS ground speed 30.5 m/s,
  TAS 36 m/s, sAcc 0.30 m/s, smooth inputs). `n_auto_zupt` 169 → 170, `ins_auto_zupt_active()` = 1, no GNSS fused in
  that epoch. In a single `ins_update()`:
  - pitch 4.5° → 31.5°, yaw −36.2° → −22.4°
  - v_N 26.55 → 7.13 m/s, v_E −14.87 → −4.05 m/s (×0.27)
  - latitude jumps by about 40 m, gyro bias y 0.068 → 0.018 °/s
  - pitch sigma *decreases* to 0.11°

  Afterwards the GNSS velocity residual grows from 24 to 37 m/s, yet the epochs are still counted as "used".
  The velocity error peaks at 195 m/s and the position rms over the flight is 1.7 km.
  No re-acquisition, no health reset.
- **Worst case:** 0d406a4d_220726_104110: 193 such updates, velocity error up to 838 m/s, position rms 47 km.
- **Suggestions:**
  - Let any recent GNSS velocity close the gate when |v| − k·sigma > `auto_zupt_max_vel_mps`, whatever its sigma
    (or check the horizontal sigma only).
  - Chi²-gate the ZUPT / ZARU pseudo-measurements like real ones. A 30 m/s innovation against a ~0.1 m/s velocity
    sigma should never be fused.
  - Optionally forbid auto-ZUPT while the strapdown speed is far above `auto_zupt_max_vel_mps`. The comment says the
    filter's own velocity must not be used for the gate, which is right for arming it, but it is a sound veto.

### 2. Auto-init heading bootstrap ignores `ins_set_world_model()`

- **Code:** the heading bootstrap (ins.c:4946 ff.) uses `f->init.magnetic_n` (`mh`, `model_hdg` at ins.c:4987).
  `ins_set_world_model()` (ins.c:4666) writes `f->magnetic_n` only. Yet the comment in `ins_init()` (ins.c ~4300–4307)
  explicitly supports callers "that only supply magnetic_n through ins_set_world_model()".
- **Effect:** such a caller always gets "ins: initial heading unknown" (ins.c:4996): yaw 0 with
  `INS_YAW_UNKNOWN_STDDEV`. Our first runs did exactly that.
  - With D-GNSS heading: no harm.
  - With single GNSS: the yaw was often not recovered at all. Example 72416759_240427_122521: after init the yaw
    error wandered over ±180° for about 3 hours, roll errors up to 15°, velocity error rms 42 m/s, position rms 6.8 km.
    The reported yaw sigma meanwhile was 0.4–0.7°.
- **Second aspect:** after an unknown-heading start the yaw covariance collapses far faster than the heading is
  actually observed. That makes the filter reject the information that would correct it: chi² downweighting counted
  92611 times on that flight versus 0–800 on good single-GNSS flights.
- **Suggestions:**
  - Use `f->magnetic_n` in the bootstrap (or copy it into `f->init.magnetic_n` in `ins_set_world_model()`), or document
    that `init.magnetic_n` is required for a magnetometer start.
  - Look at the yaw covariance growth / observability after an unknown-heading start without a yaw sensor.

### 3. GNSS velocity noise scaled with acceleration

- **Code:** `INS_DEFAULT_GNSS_VEL_NOISE_ACC_SCALE_HOR/VER` = 0.20 / 0.30 (m/s per m/s²) and
  `INS_DEFAULT_GNSS_ACC_ENVELOPE_TAU_SEC` = 5 s, active by default.
- **Effect:** in a 45° thermalling turn (≈ 10 m/s² centripetal) the GNSS velocity sigma grows by about 2 m/s, in 5 g
  aerobatics by about 10 m/s. With Doppler velocities from u-blox receivers (sAcc 0.05–0.3 m/s, valid also under
  acceleration) this throws away most of the information exactly when the attitude is best observable.
- **Measured (D-GNSS, default → off):**
  - INSLIB velocity − GNSS rms 0.49 → 0.35 m/s (ins_vel: 0.34)
  - roll difference to ins_vel 0.29 → 0.21° rms, pitch 0.54 → 0.43° rms
  - circling velocity difference to ins_vel, north component: p95 0.89 → 0.34 m/s
- **Suggestion:** default off, or tie it to the type of velocity source (time-differenced positions vs Doppler), or at
  least document the impact for dynamic platforms.

### 4. 3D start gate too tight for a single GNSS receiver on the ground

- **Code:** `INS_DEFAULT_GNSS_START_MAX_HVEL_STDDEV_MPS` = 0.25, `..._VVEL_...` = 0.30;
  stop gates 0.4 / 0.5 m/s with a 10 s dwell.
- **Effect:** a standing M9N gives sAcc 0.16–0.46 m/s, i.e. vertical sigma 0.33–0.92 m/s with r = 2. The log fills with
  "GNSS fusable but below the 3D entry gate". In 13 of 21 single-GNSS flights INSLIB initialized only after takeoff:
  3 s … 48 min late, typically during the winch launch or aerotow.
  With the default stop gates, 12 exits from the 3D solution with re-arming occurred in flight (4 flights).
- **Effect of looser gates:** 0.5 / 1.0 m/s start, 1.0 / 2.0 m/s stop. All 21 flights then initialize on the ground and
  single-GNSS yaw improves (rms 6.7° → 2.8°, 1.8° with finding 3 off as well), but this exposes finding 1.
- **Suggestion:** the warning message is very helpful. A gate relative to the receiver's typical accuracy, or one that
  weighs the horizontal more than the vertical velocity for the start, would avoid the late starts.
  Our r = 2 may be conservative, but vAcc/hAcc ≈ 2 is what the receivers report.

### 5. In-flight bootstrap in dynamic flight

- **What happens:** when the first usable fix comes in flight (finding 4) or after a 3D exit, auto-init levels from a
  non-quasi-static window ("auto-init leveling window was not quasi-static, roll/pitch stddev widened to >= 15 deg":
  33 times in maginit, 9 with loose gates).
- **Example:** aerobatic flight 06347617_250817_083047 (single GNSS, −2.5 … +5.2 g), bootstrap 239 s after takeoff
  during the tow. The yaw error stayed at 60–160° for the rest of the flight while the reported yaw sigma was 0.4–1.4°.
  Velocity − GNSS up to 160 m/s, position rms 3.6 km.
- **Suggestion:** a consistency check (normalized innovation statistics over a window) that triggers the existing
  re-acquisition path when the GNSS velocity residuals stay at tens of m/s while the sigmas claim decimetres. Neither
  `n_reacquire` nor `n_health_reset` ever counted in any of our runs, although the residual statistic
  (`n_gnss_large_residual`, `last_gnss_vel_residual_mps`) clearly showed the divergence.

### 6. Minor observations

- "standing still, but avg. accelerometer is … m/s² off gravity … prior is too tight for this sensor":
  - in 15–17 flights per variant, 0.12–0.28 m/s² (median 0.18)
  - against the default initial accelerometer bias sigma of 0.03 m/s²
  - for consumer MEMS (after our calibration) a default around 0.1–0.2 m/s² looks more realistic
- "gyro bias runaway" / "accel bias runaway" warnings:
  - 18 / 15 in maginit, 0 / 4 in tuned
  - mostly in the flights that diverged
  - useful diagnostics, but they don't feed into any recovery

## Reproduction

- **Repos:** `larus-breeze/sw_tools`, branch `inslib_ins_compare`, with the lib submodule on
  `larus-breeze/sw_sensor_algorithms` branch `inslib_ins_compare`.
- **Wrapper:** `sensor_data_analyzer/src/inslib_ins_runner.h`.
- **Build:** CMake Release with `-O2 -fno-tree-vectorize -fno-tree-slp-vectorize` (-O3 vectorization trips the
  analyzer's FP traps in unrelated code).
- **Run:** `INSLIB_OPTIONS=<comma list> larus_emulator <flight>.lrsx` writes `<flight>.lrsx.parquet`.
  - INSLIB outputs: columns `inslib_*`
  - ins_vel outputs: `insvel_*`
  - INSLIB diagnostics summary at the end of stdout
  - options: `no_vel_acc_scale`, `no_acc_envelope`, `loose_gates`, `no_chi2`, `kalman_100Hz`, `mag_every_sample`,
    `no_position`
- **Finding 1 without a debugger:**
  - `inslib_auto_zupt_active`: 1 in the sample in which INSLIB's detector fired
  - `inslib_auto_zupt`: cumulative count
  - `inslib_zupt_fed`: the zero velocity update we feed (on ground only)
  - `inslib_downweighted`: cumulative chi2 downweightings
- **Batch and statistics:** `sensor_data_analyzer/tools/inslib_compare/` (`run_batch.py`, `compare_ins.py`,
  `aggregate.py`, `compare_variants.py`, flight set `flights.tsv`), see its README.
- **Flight logs and the per-flight statistics** (JSON + 1 Hz traces) can be provided on request. Single reference cases:
  - finding 1: 0d426a4c_220730_104220 (variant tuned, sample 1492489) and 0d406a4d_220726_104110
  - finding 2: 72416759_240427_122521 (variant default)
  - finding 5: 06347617_250817_083047 (variant maginit)
