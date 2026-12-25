# D-GNSS antenna geometry simulation

Test the D-GNSS handling for an antenna geometry without a log of such an installation
(e.g. a secondary antenna in the tail unit).

1. Reference run of a real D-GNSS flight; its attitude (`q0..q3`) is used as truth:

       sensor_data_analyzer flight.lrsx              # -> flight.lrsx.parquet

2. Synthetic baselines for the geometry to test (`L < 0`: secondary antenna behind the primary one),
   relPosNED = R(truth, 80 ms earlier) * b * |L| + noise (default 5 mm horizontal, 10 mm vertical):

       make_baseline_sim.py ref/flight.lrsx.parquet tail.bin -4.7 -1.3 0.0

3. Run with the synthetic baselines and the matching configuration (in another directory,
   the analyzer writes next to its input):

       LARUS_ANT=-4.7,-1.3,0.0 LARUS_DGNSS_SIM=tail.bin sensor_data_analyzer flight.lrsx

4. Compare attitude and wind with the reference run:

       compare_truth.py ref/flight.lrsx.parquet sim/flight.lrsx.parquet label

Python with numpy and pyarrow. Results of the first study (lib PR "D-GNSS: support any antenna
geometry"): tail antenna 4.7 m behind and 1.3 m higher on an 8 h Nimbus flight, roll / pitch / yaw
0.015 / 0.020 / 0.084 deg rms vs. truth; the old heading conversion was 180 deg off.
