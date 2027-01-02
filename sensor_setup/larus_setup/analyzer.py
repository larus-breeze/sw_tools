"""Run the sensor data analyzer (sw_tools/sensor_data_analyzer) on one flight and collect its results."""
import os, re, shutil, subprocess
import numpy as np
import pyarrow.parquet as pq

from .lrsx_config import read_text_config

# parquet columns used by the setup steps
COLUMNS = ['ias', 'tas', 'speed_ground', 'track_ground', 'velocity_north', 'velocity_east',
           'roll_angle', 'pitch_angle', 'yaw_angle', 'circle_mode', 'turn_rate',
           'magnetic_north', 'magnetic_east', 'magnetic_down',
           'dev_nav_ind_expected_north', 'dev_nav_ind_expected_east', 'dev_nav_ind_expected_down',
           'dev_acc_right', 'dev_acc_down', 'air_density', 'pitot',
           'relpos_north', 'relpos_east', 'relpos_down', 'sat_fix_type']


class AnalyzerRun:
    """one analyzer run: stdout, end configuration (configuration.lrsx, config.EEPROM), parquet data"""

    def __init__(self, workdir, log, config_lrsx, config_text, parquet):
        self.workdir, self.log = workdir, log
        self.config_lrsx, self.config_text, self.parquet = config_lrsx, config_text, parquet
        self._data = None

    @property
    def end_config(self):
        """configuration at the end of the run, ini units (angles in degrees)"""
        return read_text_config(self.config_text)

    @property
    def firmware(self):
        m = re.search(r'Firmware: (\S+)', self.log)
        return m.group(1) if m else None

    @property
    def log_eeprom_ids(self):
        """EEPROM ids found in the log (or the given configuration), as printed by the analyzer"""
        return {int(i) for i in re.findall(r'ID: (\d+) sz:', self.log)}

    @property
    def pitot_offset_measured(self):
        """(offset Pa rounded as stored, measured mean Pa) if the analyzer found a constant offset before takeoff"""
        m = re.search(r'Pitot offset override: (-?[\d.]+) Pa \(measured (-?[\d.]+) Pa', self.log)
        return (float(m.group(1)), float(m.group(2))) if m else None

    @property
    def pitot_offset_eeprom(self):
        """pitot offset of the configuration before the analyzer's override, None if not overridden"""
        m = re.search(r'EEPROM had (-?[\d.]+) Pa', self.log)
        return float(m.group(1)) if m else None

    @property
    def pitot_standstill(self):
        """the analyzer's pitot measurement before takeoff: samples, mean, stddev, half_difference (Pa)"""
        m = re.search(r'Pitot before takeoff: (\d+) samples, mean (-?[\d.]+) Pa, stddev ([\d.]+) Pa, '
                      r'half difference ([-+][\d.]+) Pa', self.log)
        if not m:
            return {}
        return {'samples': int(m.group(1)), 'mean': float(m.group(2)), 'stddev': float(m.group(3)),
                'half_difference': float(m.group(4))}

    @property
    def pitot_offset_line(self):
        m = re.search(r'Pitot before takeoff: .*', self.log)
        return m.group(0) if m else 'no pitot offset measurement (no takeoff / standstill found)'

    @property
    def data(self):
        """dict of numpy arrays (float), 100 Hz"""
        if self._data is None:
            t = pq.read_table(self.parquet)
            cols = [c for c in COLUMNS if c in t.column_names]
            self._data = {c: t.column(c).to_numpy().astype(float) for c in cols}
        return self._data


def run(analyzer, flight, workdir, tilt=None, config=None, timeout=1800):
    """run the analyzer in workdir on flight; tilt = (roll, pitch, yaw) degrees overrides the configuration,
    config = configuration.lrsx replacing the one in the log. Returns AnalyzerRun."""
    shutil.rmtree(workdir, ignore_errors=True)
    os.makedirs(workdir)
    name = os.path.basename(flight)
    os.symlink(os.path.abspath(flight), os.path.join(workdir, name))
    cmd = [os.path.abspath(analyzer)]
    if tilt is not None:
        cmd += ['-r=%.4f' % tilt[0], '-p=%.4f' % tilt[1], '-y=%.4f' % tilt[2]]
    cmd.append(name)
    if config is not None:
        shutil.copy(config, os.path.join(workdir, 'start_configuration.lrsx'))
        cmd.append('start_configuration.lrsx')
    r = subprocess.run(cmd, cwd=workdir, capture_output=True, timeout=timeout)
    log = r.stdout.decode(errors='replace') + r.stderr.decode(errors='replace')
    with open(os.path.join(workdir, 'analyzer.log'), 'w') as f:
        f.write(' '.join(cmd) + '\n' + log)
    parquet = os.path.join(workdir, name + '.parquet')
    cfg_lrsx = os.path.join(workdir, 'configuration.lrsx')
    cfg_text = os.path.join(workdir, 'config.EEPROM')
    if r.returncode != 0 or not all(os.path.exists(p) for p in (parquet, cfg_lrsx, cfg_text)):
        raise RuntimeError('analyzer failed (exit %d), see %s/analyzer.log:\n%s' % (r.returncode, workdir, log[-800:]))
    return AnalyzerRun(workdir, log, cfg_lrsx, cfg_text, parquet)


def remove_parquet(run_result):
    """the parquet files are large: delete when no longer needed"""
    if os.path.exists(run_result.parquet):
        os.remove(run_result.parquet)
