# Sensor Data Analyzer
Software-In-The-Loop Simulator for the Larus Glider Flight Sensor

* Headless program to **replay and process recorded flight sensor data** (`*.lrsx` log files, LRSX V1 and V2)
  through the **Larus** flight-computer algorithms.
* The output is a **Parquet file** `<infile>.parquet` containing raw measurements plus derived data,
  one row per IMU sample (100 Hz).

This software needs a subproject [lib](https://github.com/larus-breeze/sw_algorithms_lib) that contains the **Larus** flight-computer algorithms to be SIL-tested using this software.

A Doxygen-generated documentation can be found [here](https://schaefer.eit.h-da.de/Larus_SIL/).

### Prerequisites
* C++ compiler (g++), CMake >= 3.16 or Eclipse CDT
* Apache Arrow / Parquet C++ libraries, e.g. on Debian/Ubuntu:

      sudo apt install libarrow-dev libparquet-dev

  (see [Apache Arrow install](https://arrow.apache.org/install/) for the package repository)

### How to build
**Step one:** Get the files for the project including the "lib"-subproject:

      git clone --recurse-submodules https://github.com/larus-breeze/sw_tools

**Step two, with CMake** (Linux, Windows):

      cmake -S sw_tools/sensor_data_analyzer -B build
      cmake --build build

This creates the executable `larus_emulator` in the `build` directory.

**Alternative to step two, with Eclipse CDT:** Within an empty workspace do:

      File/Import_General/Existing Projects into Workspace

The root within Eclipse shall point to the directory "sensor_data_analyzer".
"Search for nested projects" must be activated to resolve the library subproject.
After that you will be able to say "build all" to compile and link the project.
This creates the executable `sensor_data_analyzer` in `Release_Linux`.

### How to use it

    sensor_data_analyzer [-r=roll] [-p=pitch] [-y=yaw] infile.lrsx [configuration.lrsx]

* `infile.lrsx`: recorded flight data (IMU, pitot and static pressure, (D-)GNSS, external magnetometer).
  The sensor and airframe configuration (e.g. the rotation angles from the sensor coordinate system
  into the airframe's coordinates) is taken from the log file.
* `configuration.lrsx` (optional): use this configuration instead of the one recorded in the log file.
* `-r= -p= -y=` (optional): sensor orientation in degrees, overrides the configuration.
* The pitot offset is measured while standing still before the takeoff; if it is constant,
  it overrides the configuration.

Development options (environment variables):
* `LARUS_ANT=baselength,down,right` (m): D-GNSS antenna geometry, overrides the configuration
  (`ANT_BASELENGTH`, `ANT_SLAVE_DOWN`, `ANT_SLAVE_RIGHT`; negative baselength = secondary antenna
  behind the primary one, e.g. in the tail unit).
* `LARUS_DGNSS_SIM=file`: replaces the logged D-GNSS baseline (relPosNED, relPosHeading), e.g. to
  simulate another antenna geometry. Binary records `{ int32 key, float N, E, D, heading }`,
  sorted by key = GNSS day * 86400000 + time of day in ms (as in the D-GNSS record, nano / 1000000
  truncated); D-GNSS epochs without a record lose the heading flag.
  `tools/dgnss_sim/make_baseline_sim.py` creates such a file from the attitude of a previous run.

Output, written next to the input file:
* `infile.lrsx.parquet`: the processing results. Writing starts 2 minutes before the detected takeoff,
  see `OUTPUT_START_BEFORE_TAKEOFF_S` in `src/system_configuration.h` (0: write all samples).
* `configuration.lrsx` and `config.EEPROM`: the configuration at the end of the run.

Sample flight data can be found [here](https://schaefer.eit.h-da.de/Larus_SIL_testdata/)

Build-time options are collected in `src/system_configuration.h`.

**Regression test** on recorded flights: `tests/flight_regression.py` runs the
SIL on each flight listed in `tests/flight_reference.json` and compares key
figures of the output (vario, wind, air density, circling share, ...) with the
stored reference. The flight logs are not part of this repository; point
`LARUS_FLIGHT_DATA` to the folder that holds them (Linux, needs Python 3 with
numpy and pyarrow). Without it the test is skipped.

      cmake -S sw_tools/sensor_data_analyzer -B build -DLARUS_FLIGHT_DATA=/path/to/flights
      # on x86 Linux with GCC, add -DCMAKE_CXX_FLAGS=-fno-tree-slp-vectorize until #77 is fixed
      cmake --build build
      ctest --test-dir build --output-on-failure

If a change is meant to alter the results, regenerate the reference with
`tests/flight_regression.py --emulator build/larus_emulator --data /path/to/flights flight_01 --update`
and commit it with the change.

### How to use on Windows
- w64devkit recommended for compiling within Eclipse
- In system_configuration.h  set #define _WIN32 1

## Links
The Parquet column layout is defined in `lib/parquet/larus_parquet_schema.h`
and documented in `src/parquet_export.h`.

The software is licensed under the GNU Public License V3.
