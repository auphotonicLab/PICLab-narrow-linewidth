#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Bias tee insertion loss with the REAL detector as the source (AM tone, ESA)
==========================================================================
developer: Jeppe Surrow

Why: the bias tee AC loss used by the RIN / AM scripts (stage 2 of bias_tee_characterization.py) was measured with the
SDG as a 50 ohm source. A detector with another output impedance (HP11982A: ~276 ohm effective) can see a different
loss. This script measures it directly with the AM tone of rin_comparison_test.py, in two wirings:

    'tee'     detector -> bias tee AC+DC in, AC out -> EF500 -> ESA,  DC out -> Keithley (as in the RIN / AM runs)
    'direct'  detector -> EF500 -> ESA   (bias tee taken out; the Keithley may stay on the bias tee DC port)

    measured loss = tone(direct) - tone(tee)   [dB, positive = the bias tee loses signal]

in the order SEQUENCE (default tee, direct, tee: the two 'tee' passes bracket the 'direct' one, their difference is the
drift). The detector's DC level sees an open circuit in both wirings (Keithley Hi-Z / the EF500 capacitor), so its
operating point is the same. Drift of the modulation depth and of the laser power is removed with the SCOPE detector
(other splitter arm, same modulator): every ESA tone is referred to the scope tone of the same moment,
    level = ESA tone [dBm] - 20 log10(scope tone [V pk])
so only a change of the split ratio would remain (it shows up as the tee - tee drift).

The result is compared with the calibrated loss of the bias tee ALONE from the stage 2 characterization in BIAS_TEE_CAL
('ref EF500' - 'tee+EF500' sweeps of its _summary.csv; the EF500 is in both wirings here, so it cancels):
    calibrated - measured = how much the RIN / AM scripts OVER-correct the bias tee part for this detector (dB).
(The scripts correct with tee + EF500 = 'ref direct' - 'tee+EF500'; the EF500 part is not tested here.)

Settings: the AM / RIN settings come from rin_comparison_test.py (detectors, modulator, ESA, scope); the block below
only overrides what this test needs. Run from the VS Code terminal:  py -3 bias_tee_insertion_test.py
Output (SAVE_FOLDER/<label>/): <stamp>_insertion.h5 (everything), _summary.csv, _log.txt, .pdf / .png
"""

import os
import csv
import json
import time
from datetime import datetime

import numpy as np
import matplotlib.pyplot as plt
import h5py

import rin_comparison_test as am
import rin_utils as rin

bt, pic = rin.bt, am.pic

# =============================================================================
# Settings (everything else: rin_comparison_test.py)
# =============================================================================
TONES_HZ = [10.2e3, 49e3, 204.2e3, 489.8e3, 1.0233e6, 2.9512e6, 8.1283e6]
SEQUENCE = ['tee', 'direct', 'tee']     # must start with 'tee' (the wiring of the AM / RIN runs)
TONE_AVERAGES = 10                       # power-averaged ESA sweeps per tone (span / RBW / points as rin_comparison_test)
USE_SCOPE_REFERENCE = True               # refer every ESA tone to the scope tone (removes modulator / laser drift)
DIRECT_KEITHLEY_ON_T = True              # 'direct': Keithley on a BNC T at the detector output, so the detector's own DC
                                         # level is read in EVERY pass and each tone is referred to it AND to the scope
                                         # tone in dBc: removes a change of the light on this detector (e.g. a moved
                                         # fibre - the scope cannot see that) and the modulator drift
DC_CHANGE_WARN = 0.02                    # warn when the detector DC level differs by more than this between passes
SAVE_FOLDER = am.SAVE_FOLDER
DEFAULT_SAVE_LABEL = 'bias_tee_no_1_insertion_loss_%s' % am.ESA_DETECTOR
SHOW_PLOT = True

WIRING = {
    'tee': ('  detector %s  ->  bias tee AC+DC input\n'
            '  bias tee AC output  ->  EF500 DC block (stays ON the ESA input)  ->  ESA\n'
            '  bias tee DC output  ->  Keithley HI / LO (0 A, high-Z)'),
    'direct': ('  detector %s  ->  BNC T:  one arm  ->  EF500 DC block (stays ON the ESA input)  ->  ESA\n'
               '                          other arm  ->  Keithley HI / LO (moved from the bias tee DC port)\n'
               '  bias tee: out of the signal path. Same cable / adapters as in the tee wiring otherwise.\n'
               '  Do not move the detector or its fibre - change the cabling at the ESA / bias tee end.'),
    'direct_no_keithley': ('  detector %s  ->  EF500 DC block (stays ON the ESA input)  ->  ESA\n'
                           '  bias tee: out of the signal path (the Keithley may stay on its DC port)\n'
                           '  Same cable / adapters as in the tee wiring - only the bias tee should differ.\n'
                           '  Do not move the detector or its fibre - change the cabling at the ESA / bias tee end.'),
}


def build_cfg():
    am.TONES_HZ = list(TONES_HZ)                 # checked by am.check_tones
    am.TONE_AVERAGES = TONE_AVERAGES
    am.COMPARE_HIGHFINESSE = False
    am.FULL_SPAN_RIN = False
    am.SCOPE_ENABLE = USE_SCOPE_REFERENCE
    am.SAVE_FOLDER = SAVE_FOLDER
    cfg = am.build_cfg()
    cfg.CHANNELS[0]['response_cal'] = ''         # loss_fn = tee + EF500 only (no detector response correction)
    if not SEQUENCE or SEQUENCE[0] != 'tee' or set(SEQUENCE) - {'tee', 'direct'}:
        raise ValueError("SEQUENCE must start with 'tee' and contain only 'tee' / 'direct'")
    if 'direct' not in SEQUENCE:
        raise ValueError("SEQUENCE needs a 'direct' step")
    return cfg


def rewire(R, cfg, step):
    """ESA to AC coupling, wiring question, DC-block confirmation (typed 'yes'), ESA back to DC coupling."""
    for ch in R.channels:
        if ch.esa.has_coupling:
            ch.esa.set_coupling('AC')
            print('ESA [%s] input coupling: AC (safe while re-cabling)' % ch.name)
    key = step if (step == 'tee' or DIRECT_KEITHLEY_ON_T) else 'direct_no_keithley'
    bt.ask('REWIRE to "%s":\n%s\n  Do NOT take the EF500 off the ESA input. The modulator keeps running.'
           % (step, WIRING[key] % cfg.ESA_DETECTOR))
    rin.confirm('*** ESA SAFETY CHECK ***\n  The ESA input will be switched back to DC coupling.\n'
                '  Is the EF500 DC block connected directly at the ESA RF input?')
    for ch in R.channels:
        if ch.esa.has_coupling:
            ch.esa.set_coupling('DC')
            print('ESA [%s] input coupling: DC' % ch.name)


def esa_tone(cfg, ch, f0, read_dc):
    """Narrow ESA sweep around f0 -> tone power (peak, integrated) in W at the ESA input, + the raw trace."""
    rb = ch.esa.configure(f0 - cfg.TONE_SPAN_HZ / 2, f0 + cfg.TONE_SPAN_HZ / 2, cfg.TONE_RBW_HZ,
                          10 * cfg.TONE_RBW_HZ, cfg.TONE_POINTS, cfg.TONE_AVERAGES)
    v_dc = ch.dc.read()[0] if read_dc else np.nan
    dbm = ch.esa.acquire()
    f = np.linspace(rb['start_hz'], rb['stop_hz'], len(dbm))
    p = 1e-3 * 10 ** (np.asarray(dbm, float) / 10.0)
    enbw = ch.spec['noise_bw_factor'] * rb['rbw_hz']
    df = float(np.median(np.diff(f)))
    d = np.abs(f - f0)
    near, side = d <= cfg.TONE_HALF_WIDTH_HZ, (d >= cfg.ESA_NOISE_HZ[0]) & (d <= cfg.ESA_NOISE_HZ[1])
    noise = float(np.mean(p[side]))
    k = int(np.argmax(np.where(near, p, -np.inf)))
    integ = float(np.sum(p[near] - noise) * df / enbw)
    ov = ch.esa.overload()
    return {'f': f, 'dbm': np.asarray(dbm, float), 'peak_W': float(p[k]), 'int_W': integ, 'f_peak_hz': float(f[k]),
            'snr_db': float(10 * np.log10(p[k] / noise)), 'overload': -1 if ov is None else int(ov), 'v_dc': v_dc,
            'rbw_hz': rb['rbw_hz']}


def measure_step(R, cfg, mod, scope, step):
    ch = R.channels[0]
    out = []
    print('\n----- %s -----' % step)
    for f0 in cfg.TONES_HZ:
        mod.set_frequency(f0)
        dc = step == 'tee' or DIRECT_KEITHLEY_ON_T
        e = esa_tone(cfg, ch, f0, read_dc=dc)
        s = scope.measure(f0) if scope else None
        ref_db = 20 * np.log10(s['vpk']) if s else 0.0
        r = {'step': step, 'f': f0, 'esa': e, 'scope': s,
             'esa_int_dbm': float(10 * np.log10(e['int_W'] * 1e3)), 'esa_peak_dbm': float(10 * np.log10(e['peak_W'] * 1e3))}
        r['level_db'] = r['esa_int_dbm'] - ref_db
        # referred to its own DC level (removes a change of the light on this detector) and to the scope's tone in dBc
        # (= modulation depth seen by the other detector: removes modulator drift)
        r['level_dc_db'] = (r['esa_int_dbm'] - 20 * np.log10(e['v_dc']) - (s['tone_dbc'] if s else 0.0)) if dc else np.nan
        flag = '  <-- ESA OVERLOAD' if e['overload'] > 0 else ''
        flag += '  <-- peak not at the tone' if abs(e['f_peak_hz'] - f0) > 2 * cfg.TONE_RBW_HZ else ''
        print('  %9s  ESA %.2f dBm (int), SNR %.0f dB%s%s  ->  level %.3f dB%s'
              % (rin._hz(f0), r['esa_int_dbm'], e['snr_db'],
                 ', Keithley %.4f V' % e['v_dc'] if dc else '',
                 ', scope %.3f mV pk / %.4f V' % (1e3 * s['vpk'], s['v_dc']) if s else '', r['level_db'], flag))
        out.append(r)
    return out


def tee_only_loss_fn(stage2_h5):
    """Calibrated loss of the bias tee ALONE (the EF500 is in both wirings of this test, so it cancels):
    mean of the stage-2 'ref EF500' sweeps - mean of the 'tee+EF500' sweeps (from the _summary.csv next to the h5).
    The RIN / AM scripts correct with tee + EF500 (ref direct - tee+EF500); only the tee part is tested here."""
    path = str(stage2_h5 or '').replace('_data.h5', '_summary.csv')
    if not os.path.exists(path):
        print('WARNING: %s not found - no tee-only calibration, comparing with tee + EF500' % path)
        return None
    with open(path, encoding='utf-8') as fh:
        rows = list(csv.DictReader(fh))
    f = np.array([float(r['freq_Hz']) for r in rows])
    mean = lambda pre: np.array([np.mean([float(r[k]) for k in r if k.startswith(pre) and k.endswith('_dBm')])
                                 for r in rows])
    loss = mean('ref EF500') - mean('tee+EF500')
    return lambda f0: float(np.interp(np.log10(f0), np.log10(f), loss))


def analyse(cfg, ch, runs):
    """runs: [(step, [row per tone])] -> one result dict per tone. The loss uses the levels referred to the detector's
    own DC level when every pass has one (DIRECT_KEITHLEY_ON_T), else the scope-referred levels."""
    res = []
    lin = lambda v: 10 * np.log10(np.mean(10 ** (np.asarray(v) / 10)))
    tee_only = tee_only_loss_fn(ch.cal.get('stage2_file'))
    for i, f0 in enumerate(cfg.TONES_HZ):
        total = float(ch.cal['loss_fn'](np.array([f0]))[0])              # tee + EF500, as used by the RIN / AM scripts
        cal = tee_only(f0) if tee_only else total
        out = {'frequency_Hz': f0}
        for key, name in (('level_dc_db', 'dc'), ('level_db', 'scope')):
            tee = [rows[i][key] for step, rows in runs if step == 'tee']
            direct = [rows[i][key] for step, rows in runs if step == 'direct']
            out['loss_%s_ref_dB' % name] = lin(direct) - lin(tee)
            out['tee_drift_%s_ref_dB' % name] = (tee[-1] - tee[0]) if len(tee) > 1 else np.nan
        v = [rows[i]['esa']['v_dc'] for step, rows in runs]
        out['detector_dc_change'] = float(np.nanmax(v) / np.nanmin(v) - 1) if np.isfinite(v).sum() > 1 else np.nan
        use = 'dc' if np.isfinite(out['loss_dc_ref_dB']) else 'scope'
        out['loss_measured_dB'] = out['loss_%s_ref_dB' % use]
        out['tee_drift_dB'] = out['tee_drift_%s_ref_dB' % use]
        out['loss_calibrated_dB'] = cal                                   # bias tee alone (50 ohm SDG, stage 2)
        out['loss_calibrated_tee_plus_EF500_dB'] = total
        out['overcorrection_dB'] = cal - out['loss_measured_dB']
        out['reference'] = use
        res.append(out)
    return res


def save(cfg, base, label, runs, res, R, scope, log_idx, settings):
    cols = list(res[0])
    with open(base + '_summary.csv', 'w', encoding='utf-8') as fh:
        fh.write(','.join(cols) + '\n')
        for r in res:
            fh.write(','.join('%.6g' % r[c] if isinstance(r[c], float) else str(r[c]) for c in cols) + '\n')
    ch = R.channels[0]
    with h5py.File(base + '.h5', 'w') as h:
        h.attrs['format'] = 'bias tee insertion test h5 v1'
        h.attrs['created'] = datetime.now().isoformat()
        h.attrs['label'] = label
        h.attrs['detector'] = cfg.ESA_DETECTOR
        h.attrs['sequence'] = json.dumps(SEQUENCE)
        h.attrs['definition'] = ('level_dc = ESA tone integrated [dBm] - 20 log10(detector DC level, Keithley) - scope tone '
                                 '[dBc]; '
                                 'level = ESA tone integrated [dBm] - 20 log10(scope tone V pk); loss_<ref> = power mean '
                                 'of the direct levels - power mean of the tee levels; loss_measured = loss_dc_ref when '
                                 'every pass has a DC level, else loss_scope_ref; loss_calibrated = bias tee alone '
                                 '(stage 2 ref EF500 - tee+EF500); overcorrection = loss_calibrated - '
                                 'loss_measured')
        h.attrs['detector_calibration'] = str(ch.cal['pd_text'])
        h.attrs['bias_tee_calibration'] = str(ch.cal['loss_text'])
        h.attrs['settings_json'] = json.dumps(settings, default=str, indent=1, sort_keys=True)
        g = h.create_group('results')
        for c in cols:
            vals = [r[c] for r in res]
            g.create_dataset(c, data=np.array(vals, float) if not isinstance(vals[0], str) else np.array(vals, 'S'))
        kw = dict(compression='gzip', compression_opts=4, shuffle=True)
        for n, (step, rows) in enumerate(runs):
            sg = h.create_group('steps/%02d_%s' % (n, step))
            for r in rows:
                tg = sg.create_group('%dHz' % int(round(r['f'])))
                e = r['esa']
                tg.create_dataset('esa_f_Hz', data=e['f'], **kw)
                tg.create_dataset('esa_dBm', data=e['dbm'], **kw)
                for k in ('peak_W', 'int_W', 'f_peak_hz', 'snr_db', 'overload', 'v_dc', 'rbw_hz'):
                    tg.attrs['esa_' + k] = e[k]
                tg.attrs['level_db'] = r['level_db']
                tg.attrs['level_dc_db'] = r['level_dc_db']
                if r['scope']:
                    for k in ('vpk', 'v_dc', 'tone_dbc', 'snr_db', 'f_peak_hz', 'pp_codes', 'clipped'):
                        tg.attrs['scope_' + k] = r['scope'][k]
        h.create_dataset('log/console_log', data='\n'.join(R.tee.lines[log_idx:]), dtype=h5py.string_dtype('utf-8'))
        src = os.path.abspath(__file__)
        h.create_dataset('files/' + os.path.basename(src), data=np.frombuffer(open(src, 'rb').read(), np.uint8), **kw)
    with open(base + '_log.txt', 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(R.tee.lines[log_idx:]) + '\n')


def plot(res, label, base, show):
    f = np.array([r['frequency_Hz'] for r in res])
    fig, ax = plt.subplots(figsize=(8, 4.5))
    ax.semilogx(f, [r['loss_measured_dB'] for r in res], 'o-',
                label='measured with the detector (direct - tee, %s reference)' % res[0]['reference'])
    ax.semilogx(f, [r['loss_calibrated_dB'] for r in res], 's--', label='calibrated, bias tee alone (50 ohm SDG, stage 2)')
    ax.semilogx(f, [r['tee_drift_dB'] for r in res], 'x:', color='0.5', label='drift (tee 2nd - 1st)')
    ax.axhline(0, color='k', lw=0.5)
    ax.set_xlabel('frequency [Hz]'); ax.set_ylabel('bias tee loss [dB]')
    ax.set_title(label, fontsize=9); ax.grid(True, which='both', alpha=0.3); ax.legend(fontsize=8)
    fig.tight_layout()
    for ext in ('.pdf', '.png'):
        fig.savefig(base + ext, dpi=150)
    if show:
        plt.show()


def main():
    cfg = build_cfg()
    settings = {k: v for k, v in globals().items() if k.isupper()}
    label = bt.safe_name(bt.ask_label(cfg.SAVE_FOLDER, DEFAULT_SAVE_LABEL, title='Bias tee insertion test')) or 'unlabelled'
    folder = rin.prepare_label_folder(cfg, label)
    base = os.path.join(folder, pic.datetimestring() + '_insertion')
    d = cfg.DETECTORS[cfg.ESA_DETECTOR]
    print('Label: %s\nSaving in: %s\nDetector on the ESA: %s (output R %g ohm)\nSequence: %s\nTones: %s'
          % (label, folder, cfg.ESA_DETECTOR, d['output_ohm'], ' -> '.join(SEQUENCE),
             ', '.join(rin._hz(f) for f in cfg.TONES_HZ)))
    R = rin.RinSetup(cfg)                      # detector + bias tee calibration pop-ups (the calibrated loss)
    log_idx = 0
    mod = scope = None
    runs = []
    try:
        if len(R.channels) != 1:
            raise RuntimeError('this test uses one ESA channel (CHANNELS has %d)' % len(R.channels))
        ch = R.channels[0]
        R.prepare_dc_monitors()
        R.confirm_dc_block()                   # 'tee' wiring, ESA DC-coupled after 'yes'
        att = float(ch.esa.instr.query('INP:ATT?'))
        ch.esa.instr.write('INP:ATT %g' % att)  # fixed attenuation: the same ESA gain in both wirings
        print('ESA attenuation fixed at %g dB' % att)
        if USE_SCOPE_REFERENCE:
            scope = am.ScopeDetector(cfg)
            print('Scope reference: %s on CH%d (%s)' % (cfg.SCOPE_DETECTOR, cfg.SCOPE_AC_CH, scope.idn))
        mod = am.Modulator(cfg)
        mod.set_frequency(cfg.TONES_HZ[0])
        mod.on()
        print('Modulator ON: %g Vpp sine' % cfg.DRIVE_VPP)
        current = 'tee'
        for step in SEQUENCE:
            if step != current:
                rewire(R, cfg, step)
                current = step
            runs.append((step, measure_step(R, cfg, mod, scope, step)))
        if current != 'tee':
            rewire(R, cfg, 'tee')              # leave it as the AM / RIN runs expect
        res = analyse(cfg, ch, runs)
        for r in res:
            if np.isfinite(r['detector_dc_change']) and r['detector_dc_change'] > DC_CHANGE_WARN:
                print('WARNING %s: the detector DC level changed by %.1f %% between the passes (light on the detector '
                      'moved) - %s' % (rin._hz(r['frequency_Hz']), 100 * r['detector_dc_change'],
                                       'corrected: each tone is referred to its own DC level' if r['reference'] == 'dc'
                                       else 'NOT corrected (no DC level in the direct pass)'))
        print('\n%10s %10s %10s %14s %8s %10s %9s' % ('f', 'measured', 'calibrated', 'over-correct.', 'drift',
                                                    '(scope ref', 'DC chg)'))
        for r in res:
            print('%10s %+9.2f %+10.2f %+13.2f %+8.2f %+10.2f %8.1f %%' % (
                rin._hz(r['frequency_Hz']), r['loss_measured_dB'], r['loss_calibrated_dB'], r['overcorrection_dB'],
                r['tee_drift_dB'], r['loss_scope_ref_dB'], 100 * r['detector_dc_change']))
        print('reference: %s level. over-correction = how much the RIN / AM scripts read %s too HIGH because of the '
              'bias tee correction' % ('the detector\'s own DC' if res[0]['reference'] == 'dc' else 'the scope tone',
                                       cfg.ESA_DETECTOR))
        save(cfg, base, label, runs, res, R, scope, log_idx, settings)
        print('Saved %s .h5 / _summary.csv / _log.txt / .pdf / .png' % base)
        plot(res, label, base, SHOW_PLOT)
    finally:
        if mod:
            mod.close()
        if scope:
            try:
                scope.close()
            except Exception as e:
                print('cleanup warning:', e)
        R.close()


if __name__ == '__main__':
    main()
