#!/usr/bin/env python3
"""Larus sensor setup from one flight: writes larus_sensor_config.ini for this installation.

usage: sensor_setup.py flight.lrsx [--analyzer PATH] [--out DIR] [--circling-pitch -1.5]

The flight needs
  - a standstill on the ground before the takeoff (>= 30 s, pitot without airflow): pitot offset
  - the wings held level for a few seconds before the ground roll: roll
  - left and right circles (>= 1 min each, better several minutes): pitch zero and yaw
  - enough flight time for the in-flight compass calibration and the pitot span (>= 5 full circles)

Steps (see README.md):
  1. analyzer run with the log's configuration: log values, first attitude estimate
  2. iteration: mounting angles -> recursive in-flight compass calibration (3 analyzer runs, starting without
     compass matrices) -> attitude errors -> corrected mounting angles, until the corrections are small
  3. pitot offset (analyzer, standstill before takeoff), pitot span (full circles), D-GNSS antenna geometry
  4. larus_sensor_config.ini, configuration.lrsx (incl. compass calibration), report.md, result.json
"""
import argparse, datetime, json, os, re, shutil, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from larus_setup import analyzer
from larus_setup.lrsx_config import drop, MAG_MATRIX, EXT_MAG_MATRIX
from larus_setup.orientation import corrected
from larus_setup.metrics import flight_metrics, corrections, MIN_CIRCLING_S
from larus_setup.airspeed import span_estimate
from larus_setup.antenna import antenna_geometry
from larus_setup.ini_file import write_ini
from larus_setup import quality

TILT_KEYS = ('SensTilt_Roll', 'SensTilt_Pitch', 'SensTilt_Yaw')
D_GNSS_TYPES = (2.0, 3.0, 4.0)


def default_analyzer():
    env = os.environ.get('LARUS_ANALYZER')
    if env:
        return env
    here = os.path.dirname(os.path.abspath(__file__))
    for p in ('../sensor_data_analyzer/build/larus_emulator', '../sensor_data_analyzer/Release_Linux/sensor_data_analyzer'):
        p = os.path.normpath(os.path.join(here, p))
        if os.path.exists(p):
            return p
    return None


def calibrate(args, base_cfg, tilt, tag):
    """recursive in-flight compass calibration with the given mounting angles, starting without compass matrices"""
    cfg, run = base_cfg, None
    for k in range(args.calibration_runs):
        if run is not None:
            analyzer.remove_parquet(run)
        run = analyzer.run(args.analyzer, args.flight, os.path.join(args.work, '%s_cal%d' % (tag, k)), tilt, cfg)
        cfg = run.config_lrsx
    return run


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('flight', help='flight log *.lrsx (with the sensor configuration recorded)')
    ap.add_argument('--analyzer', default=default_analyzer(), help='sensor_data_analyzer binary (or $LARUS_ANALYZER)')
    ap.add_argument('--out', help='output directory (default: <flight stem>_setup)')
    ap.add_argument('--circling-pitch', type=float, default=-1.5,
                    help='mean pitch of left and right circles defining the pitch zero / deg (default -1.5)')
    ap.add_argument('--max-iterations', type=int, default=4)
    ap.add_argument('--tolerance', type=float, default=0.05, help='stop when all corrections are below / deg')
    ap.add_argument('--calibration-runs', type=int, default=3, help='recursive compass calibration runs')
    ap.add_argument('--keep-work', action='store_true', help='keep the analyzer runs (parquet files are large)')
    args = ap.parse_args()
    if not args.analyzer or not os.path.exists(args.analyzer):
        sys.exit('sensor data analyzer not found: use --analyzer or $LARUS_ANALYZER')
    stem = os.path.basename(args.flight).split('.')[0]
    args.out = args.out or stem + '_setup'
    args.work = os.path.join(args.out, 'work')
    os.makedirs(args.work, exist_ok=True)
    warnings, history = [], []

    # 1. log configuration
    run0 = analyzer.run(args.analyzer, args.flight, os.path.join(args.work, 'log_config'))
    log_cfg = {k: v for k, v in run0.end_config.items() if not re.fullmatch(r'(Ext)?Mag_[0-9a-f]', k)}
    if run0.pitot_offset_eeprom is not None:   # the analyzer replaced it with the measured one
        log_cfg['Pitot_Offset'] = run0.pitot_offset_eeprom
    m0 = flight_metrics(run0.data)
    if 'error' in m0:
        sys.exit('flight not usable: ' + m0['error'])
    for side in ('left', 'right'):
        s = m0['circling'].get(side, {}).get('s', 0)
        if s < MIN_CIRCLING_S:
            if s == 0:
                sys.exit('no %s circles (bank 20..50 deg): pitch zero and yaw cannot be determined' % side)
            warnings.append('only %d s of %s circling (recommended >= %d s)' % (s, side, MIN_CIRCLING_S))
    if m0.get('roll_before_takeoff') is None:
        warnings.append('no standstill before the ground roll: roll NOT determined, logged value kept')
    tilt = tuple(log_cfg[k] for k in TILT_KEYS)
    history.append({'step': 'log configuration', 'tilt': [round(v, 3) for v in tilt],
                    'roll_before_takeoff': m0.get('roll_before_takeoff'), 'circling_pitch': m0.get('circling_pitch'),
                    'yaw_error': m0.get('yaw_error')})
    d_roll, d_pitch, d_yaw = corrections(m0, args.circling_pitch)
    tilt = corrected(tilt, d_roll or 0.0, d_pitch or 0.0, d_yaw or 0.0)
    base_cfg = os.path.join(args.work, 'base_configuration.lrsx')
    drop(run0.config_lrsx, base_cfg, {MAG_MATRIX, EXT_MAG_MATRIX})
    analyzer.remove_parquet(run0)

    # 2. iteration: orientation <-> compass calibration
    converged = False
    for it in range(1, args.max_iterations + 1):
        run = calibrate(args, base_cfg, tilt, 'it%d' % it)
        m = flight_metrics(run.data)
        d_roll, d_pitch, d_yaw = corrections(m, args.circling_pitch)
        history.append({'step': 'iteration %d' % it, 'tilt': [round(v, 3) for v in tilt],
                        'roll_before_takeoff': m.get('roll_before_takeoff'), 'circling_pitch': m.get('circling_pitch'),
                        'yaw_error': m.get('yaw_error'),
                        'field_rms_uT': (m.get('field_after_5min') or {}).get('rms_err_uT')})
        corr = [abs(v) for v in (d_roll, d_pitch, d_yaw) if v is not None]
        if max(corr) < args.tolerance:
            converged = True
            break
        if it < args.max_iterations:
            analyzer.remove_parquet(run)
            tilt = corrected(tilt, d_roll or 0.0, d_pitch or 0.0, d_yaw or 0.0)
    if not converged:
        warnings.append('orientation not converged after %d iterations (last corrections %s)' %
                        (args.max_iterations, [d_roll, d_pitch, d_yaw]))

    # 3. pressure calibration, GNSS
    final_cfg = run.end_config
    values = dict(log_cfg)
    values.update(zip(TILT_KEYS, tilt))
    po = run.pitot_offset_measured
    if po:
        values['Pitot_Offset'] = po[0]
    else:
        warnings.append('pitot offset not measured (%s): logged value kept' % run.pitot_offset_line)
    span = span_estimate(run.data, final_cfg.get('Pitot_Span', 1.0))
    if 'span_new' in span:
        values['Pitot_Span'] = span['span_new']
        if not 0.9 <= span['span_new'] <= 1.1:
            warnings.append('pitot span %.3f is far from 1: check the pitot / static installation' % span['span_new'])
    else:
        warnings.append('pitot span not determined (%s): logged value kept' % span.get('error'))
    ant = None
    if final_cfg.get('GNSS_CONFIG') in D_GNSS_TYPES:
        ant = antenna_geometry(run.data, final_cfg)
        if 'error' in ant:
            warnings.append('D-GNSS antenna geometry not determined (%s): logged values kept' % ant['error'])
        else:
            values['ANT_BASELEN'], values['ANT_SLAVE_DOWN'] = ant['ANT_BASELEN'], ant['ANT_SLAVE_DOWN']
    field = (m.get('field_after_5min') or {}).get('rms_err_uT')
    if field is None or field > 3.0:
        warnings.append('compass calibration poor: earth field error %s uT after 5 min (limit 3)' % field)

    # 4. output
    os.makedirs(args.out, exist_ok=True)
    ini = os.path.join(args.out, 'larus_sensor_config.ini')
    size = write_ini(ini, values, ['Larus sensor setup from %s (%s)' % (os.path.basename(args.flight),
                                                                       datetime.date.today().isoformat()),
                                   'pitch zero: circling pitch %.1f deg' % args.circling_pitch])
    shutil.copy(run.config_lrsx, os.path.join(args.out, 'configuration.lrsx'))
    shutil.copy(run.config_text, os.path.join(args.out, 'config.EEPROM'))
    result = {'flight': os.path.abspath(args.flight), 'firmware': run0.firmware, 'analyzer': os.path.abspath(args.analyzer),
              'circling_pitch_target': args.circling_pitch, 'converged': converged, 'history': history,
              'final_metrics': m, 'pitot_offset': {'measured': po, 'analyzer': run.pitot_offset_line},
              'pitot_span': span, 'antenna': ant, 'log_configuration': log_cfg, 'ini_values': values,
              'ini_bytes': size, 'warnings': warnings}
    with open(os.path.join(args.out, 'result.json'), 'w') as f:
        json.dump(result, f, indent=1)
    write_report(os.path.join(args.out, 'report.md'), result)

    # expected quality of the calibration
    pit = dict(run.pitot_standstill, offset=po[0] if po else None, line=run.pitot_offset_line)
    q = quality.estimate(run.data, m, span, pit, ant, args.circling_pitch)
    header = ['Flight: `%s`, firmware %s, %s' % (os.path.basename(args.flight), run0.firmware, datetime.date.today().isoformat()),
              'Airborne %s min, circling %s min; pitch zero: circling pitch %.1f°.' %
              (m.get('airborne_min'), m.get('circling_min'), args.circling_pitch)]
    quality.write_md(os.path.join(args.out, 'quality.md'), q, header)
    if not quality.write_pdf(os.path.join(args.out, 'quality.pdf'), q, header, m):
        print('matplotlib not available: quality.pdf not written')
    if not args.keep_work:
        shutil.rmtree(args.work, ignore_errors=True)
    print(open(os.path.join(args.out, 'report.md')).read())


def write_report(path, r):
    m, v, log = r['final_metrics'], r['ini_values'], r['log_configuration']
    L = ['# Larus sensor setup', '', 'Flight: `%s`, firmware %s' % (r['flight'], r['firmware']), '']
    if r['warnings']:
        L += ['## Warnings', ''] + ['- ' + w for w in r['warnings']] + ['']
    L += ['## Result (larus_sensor_config.ini)', '', '| parameter | log | new |', '|---|---|---|']
    for k in ('SensTilt_Roll', 'SensTilt_Pitch', 'SensTilt_Yaw', 'Pitot_Offset', 'Pitot_Span', 'GNSS_CONFIG',
              'ANT_BASELEN', 'ANT_SLAVE_DOWN', 'ANT_SLAVE_RIGHT'):
        if k in v:
            L.append('| %s | %s | %s |' % (k, '%.3f' % log[k] if k in log else '-', '%.3f' % v[k]))
    L += ['', '## Orientation iteration', '',
          '| step | roll / pitch / yaw | roll before takeoff | circling pitch | yaw error | field rms µT |',
          '|---|---|---|---|---|---|']
    for h in r['history']:
        L.append('| %s | %s | %s | %s | %s | %s |' % (h['step'], ' / '.join('%.3f' % x for x in h['tilt']),
                                                     h['roll_before_takeoff'], h['circling_pitch'], h['yaw_error'],
                                                     h.get('field_rms_uT', '-')))
    c = m.get('circling', {})
    L += ['', 'Pitch zero: mean pitch of left and right circles = %.1f°.' % r['circling_pitch_target'],
          'Circling: ' + ', '.join('%s %d s, pitch %.2f°, bank %.1f°, IAS %.1f m/s' %
                                   (s, c[s]['s'], c[s]['pitch'], c[s]['bank'], c[s]['ias']) for s in c),
          'Rest pitch on the ground (information): %s°; airborne %s min, circling %s min.' %
          (m.get('rest_pitch'), m.get('airborne_min'), m.get('circling_min')), '',
          '']
    sp = m.get('straight_pitch_by_ias')
    if sp:
        L += ['Straight flight at steady speed (10-s pieces, IAS sd < 1 m/s), pitch with the new angles - check: '
              'near the best-glide speed about the glide angle (-1/(L/D)):', '',
              '| IAS m/s | km/h | pieces | pitch ° |', '|---|---|---|---|']
        L += ['| %d-%d | %.0f-%.0f | %d | %.2f |' % (t['ias'][0], t['ias'][1], t['ias'][0] * 3.6, t['ias'][1] * 3.6,
                                                   t['pieces'], t['pitch']) for t in sp]
    L += ['', '## Pressure calibration', '', '- pitot offset: ' + r['pitot_offset']['analyzer']]
    s = r['pitot_span']
    if 'span_new' in s:
        L.append('- pitot span: %d of %d full circles, TAS scale k = %.4f (IQR %.4f .. %.4f), span %.4f -> %.4f, '
                 'median wind %.1f m/s' % (s['circles_used'], s['circles'], s['k_median'], *s['k_iqr'],
                                          s['span_used'], s['span_new'], s['wind_median']))
        if 'heading_bias' in s:
            L.append('- air track - heading: left %.2f°, right %.2f°, mean (heading bias) %.2f°' %
                     (s['air_track_minus_heading_left'], s['air_track_minus_heading_right'], s['heading_bias']))
    else:
        L.append('- pitot span: %s' % s.get('error'))
    a = r['antenna']
    if a:
        L += ['', '## D-GNSS antenna geometry', '']
        if 'error' in a:
            L.append('- ' + a['error'])
        else:
            L.append('- baseline %.3f m (sd %.3f), body frame front %.3f / right %.3f / down %.3f m '
                     '(%d samples in straight flight)' % (a['length'], a['length_sd'], a['body_front'],
                                                          a['body_right'], a['body_down'], a['samples_10Hz']))
            L.append('- ANT_SLAVE_RIGHT is not observable from the D-GNSS data itself (the AHRS yaw uses it); '
                     'a wrong value shows as heading bias above. Logged value kept.')
    fa = m.get('field_after_5min') or {}
    L += ['', '## Compass', '', '- earth field error after 5 min: %s µT rms, |B| %s µT (calibration in '
          'configuration.lrsx; the sensor calibrates itself in flight, the ini cannot carry it)' %
          (fa.get('rms_err_uT'), fa.get('abs_B_uT')), '']
    open(path, 'w').write('\n'.join(L))


if __name__ == '__main__':
    main()
