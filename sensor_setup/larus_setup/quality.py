"""Expected quality of the calibration: uncertainty of every determined parameter from the flight's own statistics.

Statistical uncertainties (1 sigma) come from the scatter of the single observations (circles, samples);
systematic limits of the methods are stated separately. Writes quality.md and quality.pdf (matplotlib).
"""
import numpy as np

from .airspeed import circle_windows
from .metrics import HZ, CIRCLING_BANK, CIRCLING_IAS

G = 9.81


def circle_table(d):
    """one row per full circle: direction, mean pitch, bank, IAS (degrees, m/s)"""
    rows = []
    roll, pitch = np.degrees(d['roll_angle']), np.degrees(d['pitch_angle'])
    for w in circle_windows(d):
        b = np.median(np.abs(roll[w]))
        if CIRCLING_BANK[0] < b < CIRCLING_BANK[1] and np.median(d['ias'][w]) > CIRCLING_IAS:
            rows.append((1.0 if np.median(roll[w]) > 0 else -1.0, float(np.mean(pitch[w])), float(b),
                         float(np.median(d['ias'][w])), float(w[0]) / HZ))
    return np.array(rows) if rows else np.zeros((0, 5))


def estimate(d, m, span, pitot, antenna, circling_target):
    """returns a list of rows (parameter, value, sigma_stat, note) and data for the plots"""
    q = {'rows': [], 'plots': {}}
    add = lambda *r: q['rows'].append(r)
    ct = circle_table(d)
    q['plots']['circles'] = ct
    L, R = ct[ct[:, 0] < 0], ct[ct[:, 0] > 0]

    # roll: the wings are held level by hand
    if m.get('roll_before_takeoff') is not None:
        add('SensTilt roll (aircraft roll)', '0 before takeoff', m.get('roll_before_takeoff_sd'),
            'scatter in the 2.5 s window; how level the wing is held is the real limit: typically ±0.5..1° '
            'between launches (from the approved archives)')
    else:
        add('SensTilt roll (aircraft roll)', 'not determined', None, 'no standstill before the ground roll')

    # pitch zero and yaw from the circles
    if len(L) >= 2 and len(R) >= 2:
        sl, sr = L[:, 1].std(ddof=1) / np.sqrt(len(L)), R[:, 1].std(ddof=1) / np.sqrt(len(R))
        sb = np.sin(np.radians(np.median(ct[:, 2])))
        add('pitch zero (aircraft pitch)', 'circling pitch %.1f°' % circling_target, 0.5 * np.hypot(sl, sr),
            '%d left / %d right circles, pitch scatter per circle %.2f° / %.2f°. Method limit: the circling pitch depends '
            'on speed, bank and wing loading (between flights ±0.3..1.5°, see the IAS / bank dependence below)'
            % (len(L), len(R), L[:, 1].std(ddof=1), R[:, 1].std(ddof=1)))
        add('SensTilt yaw (mounting)', 'left = right circling pitch', np.hypot(sl, sr) / (2 * sb),
            'from the same circles; thermal asymmetries add ±0.2..0.5° between flights')
        if len(ct) >= 10:
            A = np.c_[np.ones(len(ct)), ct[:, 3] - np.median(ct[:, 3]), ct[:, 2] - np.median(ct[:, 2])]
            coef, *_ = np.linalg.lstsq(A, ct[:, 1], rcond=None)
            q['circling_slopes'] = {'per_ms_ias': round(float(coef[1]), 3), 'per_deg_bank': round(float(coef[2]), 3)}
    else:
        add('pitch zero / yaw', 'not determined', None, 'fewer than 2 full circles per direction')

    # pitot
    if pitot.get('stddev') is not None:
        sig = float(np.hypot(pitot['stddev'] / np.sqrt(max(pitot['samples'] / HZ, 1)), pitot['half_difference']))
        dv = sig / (1.2 * 25.0)          # dq = rho V dV at 25 m/s
        add('Pitot_Offset', '%.0f Pa' % pitot['offset'] if pitot.get('offset') is not None else 'kept', sig,
            'Pa; at 90 km/h this is %.2f km/h IAS. %s' % (dv * 3.6, pitot['line']))
    if 'span_new' in span:
        k = np.array(span['k_all'])
        sk = 1.2533 * k.std(ddof=1) / np.sqrt(len(k))           # standard error of the median
        add('Pitot_Span', '%.4f' % span['span_new'], 2 * sk * span['span_used'],
            '%d circles, TAS scale scatter per circle %.3f; IAS error %.1f %% per 0.01 span' %
            (len(k), k.std(ddof=1), 0.5))
        q['plots']['k'] = k

    # compass
    fa = m.get('field_after_5min') or {}
    if fa.get('rms_err_uT') is not None:
        bh = np.hypot(*np.array(m.get('model_field', [20.0, 0.0, 45.0]))[:2]) if m.get('model_field') else 20.0
        add('compass (in-flight calibration)', '%.2f µT rms field error' % fa['rms_err_uT'], None,
            'heading error of the magnetic solution roughly atan(error / horizontal field) = %.1f°; '
            'good < 1 µT, acceptable < 3 µT' % np.degrees(np.arctan(fa['rms_err_uT'] / bh)))
    if antenna and 'error' not in antenna:
        add('ANT_BASELEN / ANT_SLAVE_DOWN', '%.3f / %.3f m' % (antenna['ANT_BASELEN'], antenna['ANT_SLAVE_DOWN']),
            antenna['length_sd'] / np.sqrt(max(antenna['samples_10Hz'] / 10, 1)),
            'm; baseline length scatter %.3f m per sample' % antenna['length_sd'])
    return q


def write_md(path, q, header):
    L = ['# Expected calibration quality', ''] + header + ['',
         '| parameter | result | statistical uncertainty (1σ) | notes |', '|---|---|---|---|']
    for name, val, sig, note in q['rows']:
        L.append('| %s | %s | %s | %s |' % (name, val, '-' if sig is None else '±%.2g' % sig, note))
    if 'circling_slopes' in q:
        s = q['circling_slopes']
        L += ['', 'Circling pitch dependence in this flight: %+.2f° per m/s IAS, %+.2f° per degree of bank. '
              'A pitch zero from another flight with 2 m/s faster circling differs by about %.1f°.'
              % (s['per_ms_ias'], s['per_deg_bank'], 2 * s['per_ms_ias'])]
    L += ['', 'Statistical uncertainties shrink with more circles and longer standstill; the method limits do not.',
          'Repeat the setup with a second flight to see the flight-to-flight scatter.', '']
    open(path, 'w').write('\n'.join(L))


def write_pdf(path, q, header, m):
    """quality.pdf with matplotlib; returns False if matplotlib is missing"""
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        from matplotlib.backends.backend_pdf import PdfPages
    except ImportError:
        return False
    with PdfPages(path) as pdf:
        fig = plt.figure(figsize=(8.27, 11.69))
        y = 0.96
        fig.text(0.06, y, 'Expected calibration quality', fontsize=16, weight='bold')
        y -= 0.03
        for h in header:
            fig.text(0.06, y, h.replace('`', ''), fontsize=8.5)
            y -= 0.018
        y -= 0.01
        for name, val, sig, note in q['rows']:
            fig.text(0.06, y, name, fontsize=10, weight='bold')
            fig.text(0.50, y, '%s   %s' % (val, '' if sig is None else '±%.2g (1σ)' % sig), fontsize=10)
            y -= 0.018
            import textwrap
            for line in textwrap.wrap(note, 110):
                fig.text(0.08, y, line, fontsize=8, color='#444444')
                y -= 0.015
            y -= 0.008
        if 'circling_slopes' in q:
            sl = q['circling_slopes']
            fig.text(0.06, y, 'Circling pitch dependence in this flight: %+.2f° per m/s IAS, %+.2f° per degree of bank.'
                     % (sl['per_ms_ias'], sl['per_deg_bank']), fontsize=8.5)
            y -= 0.02
        fig.text(0.06, y, 'Statistical uncertainties shrink with more circles and longer standstill; the method limits '
                 'do not.\nRepeat with a second flight to see the flight-to-flight scatter.', fontsize=8.5,
                 va='top', linespacing=1.6)
        pdf.savefig(fig)
        plt.close(fig)

        ct = q['plots'].get('circles')
        fig, ax = plt.subplots(2, 2, figsize=(11.69, 8.27))
        if ct is not None and len(ct):
            for sgn, col, lab in ((-1, '#0072B2', 'left'), (1, '#D55E00', 'right')):
                s = ct[ct[:, 0] == sgn]
                ax[0, 0].plot(s[:, 4] / 60, s[:, 1], 'o', ms=3, color=col, label='%s circles (%d)' % (lab, len(s)))
                ax[0, 1].plot(s[:, 3], s[:, 1], 'o', ms=3, color=col, label=lab)
            ax[0, 0].set_xlabel('time / min'); ax[0, 0].set_ylabel('mean pitch per circle / deg')
            ax[0, 0].set_title('pitch per full circle'); ax[0, 0].legend(); ax[0, 0].grid(alpha=0.3)
            ax[0, 1].set_xlabel('IAS / m/s'); ax[0, 1].set_ylabel('pitch / deg'); ax[0, 1].grid(alpha=0.3)
            ax[0, 1].set_title('circling pitch over IAS'); ax[0, 1].legend()
        sp = m.get('straight_pitch_by_ias') or []
        if sp:
            x = [np.mean(t['ias']) for t in sp]
            ax[1, 0].plot(x, [t['pitch'] for t in sp], 'o-', color='#009E73')
            for xi, t in zip(x, sp):
                ax[1, 0].annotate('%d' % t['pieces'], (xi, t['pitch']), fontsize=7, xytext=(2, 3), textcoords='offset points')
        ax[1, 0].set_xlabel('IAS / m/s'); ax[1, 0].set_ylabel('pitch / deg'); ax[1, 0].grid(alpha=0.3)
        ax[1, 0].set_title('straight flight, steady speed (number of 10-s pieces)')
        k = q['plots'].get('k')
        if k is not None:
            ax[1, 1].hist(k, bins=30, color='#CC79A7')
            ax[1, 1].axvline(np.median(k), color='k', lw=1)
        ax[1, 1].set_xlabel('TAS scale k per circle'); ax[1, 1].set_title('pitot span fit'); ax[1, 1].grid(alpha=0.3)
        fig.tight_layout()
        pdf.savefig(fig)
        plt.close(fig)
    return True
