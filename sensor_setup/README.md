# Sensor setup from one flight

`sensor_setup.py` derives the installation-specific configuration of a Larus sensor from one recorded flight
and writes `larus_sensor_config.ini`. Put that file into the root directory of the sensor's SD card: the sensor
applies it at the next boot and renames it to `larus_sensor_config.ini.used`.

    python3 sensor_setup.py flight.lrsx --analyzer <path>/sensor_data_analyzer [--out DIR] [--circling-pitch -1.5]

Requirements: Python 3 with numpy, pyarrow and matplotlib (`requirements.txt`; without matplotlib no pdf), and a build of the
[Sensor Data Analyzer](../sensor_data_analyzer/README.md) (path via `--analyzer` or `$LARUS_ANALYZER`).
A run takes about 3 analyzer runs per iteration, typically 10 to 15 minutes for a 3 to 5 hour flight.

## The flight

| phase | needed for | recommendation |
|---|---|---|
| standstill on the ground before the takeoff, no airflow at the pitot | pitot offset | ≥ 1 min, pitot covered or calm wind |
| wings held level a few seconds before the ground roll | roll | as usual at the launch |
| left and right circles, 20..50° bank | pitch zero, yaw | ≥ 1 min each direction, better several minutes |
| full circles in the circling state | pitot span | ≥ 5 circles |
| flight time after the first minutes | in-flight compass calibration | ≥ 30 min with turns in both directions |

The log must contain GNSS data, and the flight must start on the ground.

## What is determined

| ini parameter | method |
|---|---|
| `SensTilt_Roll/Pitch/Yaw` | iteration (below) |
| `Pitot_Offset` | mean pitot pressure standing still before the takeoff (the analyzer's measurement; kept from the log if not constant) |
| `Pitot_Span` | per full circle: GNSS velocity = k · R(δ) · TAS · heading + wind (linear least squares), span · k² with the median k |
| `ANT_BASELEN`, `ANT_SLAVE_DOWN` | D-GNSS only: logged baseline vector rotated into the airframe in straight flight (length, sign front/back, down component) |
| `ANT_SLAVE_RIGHT` | kept from the log: not observable from the D-GNSS data (the AHRS yaw is derived from it); a wrong value shows as heading bias in the report |
| `GNSS_CONFIG`, `QNH-delta`, preferences, `HorizBlockUntil` | taken over from the log's configuration |

Orientation iteration:

1. Analyzer run with the log's configuration → first estimate.
2. With the current mounting angles: recursive in-flight compass calibration (3 analyzer runs, the first one
   without compass matrices, each further run starts with the previous end configuration).
3. Attitude errors (computed − true) from the last run:
   - roll: median roll 0.5 .. 3 s before the ground roll starts (wings held level) → 0
   - pitch: mean of the median pitch in left and in right circles → `--circling-pitch` (default −1.5°)
   - yaw: a yaw error ψ of the mounting tilts the pitch by ±ψ·sin(bank) in right / left circles:
     ψ = (pitch_left − pitch_right) / (2 sin bank)
4. Corrected angles: R(corrected) = R(errors) · R(current) (lib Euler convention 3-2-1), back to 2.
   until all errors are below 0.05° (at most 4 iterations).

The report also shows the pitch in straight flight at steady speed per IAS band with the new angles, as a check
of the pitch zero against the glide angle.

## Output (in `<flight stem>_setup/`)

- `larus_sensor_config.ini`: for the SD card (at most 1022 bytes are read by the firmware, plain decimal numbers)
- `report.md`: results, iteration history, checks and warnings
- `configuration.lrsx`, `config.EEPROM`: the analyzer's end configuration including the compass calibration
  (the ini cannot carry the compass matrices; the sensor calibrates its compass in flight itself)
- `result.json`: all numbers
- `quality.md`, `quality.pdf`: expected quality of the calibration. For every parameter: the statistical
  uncertainty (1σ) from the flight's own scatter (circles, standstill samples) and the systematic limits of the
  method; plots of the pitch per circle, the circling pitch over IAS, the straight-flight pitch over IAS and
  the pitot span fit (pdf needs matplotlib)

## Notes

- `ANT_BASELEN < 0` means: secondary antenna behind the primary one (lib `D_GNSS_baseline.h`).
- The horizon block is `HorizBlockUntil = YYYY-MM-DD` (older versions of the sw_sensor ini template showed a
  `Horizon_active` entry, which the firmware does not know).
- The firmware ignores a `larus_sensor_config.ini` of 1022 bytes or more completely; the tool checks the size.
