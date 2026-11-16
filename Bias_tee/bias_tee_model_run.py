#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Bias tee model vs measurement (replaces bias_tee.ipynb)
=======================================================
Plots the component impedances, the DC and AC path, the predicted insertion loss (design values, bias_tee_model.py)
for several source impedances, and the measured loss of a stage 2 run (bias_tee_characterization.py).
The model is a simple design prediction; the calibration is the measured loss. Run with  py -3 bias_tee_model_run.py
Output (SAVE_FOLDER): <timestamp>_bias_tee_model.pdf/.png, .h5 (predicted curves, circuit)
"""

import os
import json
from datetime import datetime

import numpy as np
import h5py
import matplotlib.pyplot as plt

import bias_tee_model as btm

# =============================================================================
# Settings
# =============================================================================
_DATA = r'C:\Users\Group Login\Documents\Jeppe_Surrow\Characterization\Bias_tee\Legacy'
SCOPE_SUMMARY = _DATA + r'\bias_tee_no1_full_charac_inc_DC_fine_sweep\2026-10-27_12-53-50_stage2_summary.csv'   # '' = none
ESA_SUMMARY = _DATA + r'\bias_tee_no_1_ESA_FSW_charac\2026-10-17_15-49-18_stage2_summary.csv'          # '' = none
CIRCUIT = dict(btm.CIRCUIT)            # design values; change single entries here
SOURCE_OHMS = {'50 ohm (SDG, PDA05CF2)': 50.0, '276 ohm (HP11982A)': 276.0, 'current source': np.inf}
F_MIN, F_MAX, N_F = 1e3, 1e8, 600
SAVE_FOLDER = _DATA + r'\model'


# =============================================================================
def main():
    f = np.logspace(np.log10(F_MIN), np.log10(F_MAX), N_F)
    c = CIRCUIT
    meas = {k: btm.load_stage2_summary(p) for k, p in (('scope', SCOPE_SUMMARY), ('ESA', ESA_SUMMARY))
            if p and os.path.isfile(p)}

    # --- printout ---
    if 'scope' in meas and 'tee_only' in meas['scope']:
        m = meas['scope']
        pred = btm.stage2_prediction(m['f'], c)
        print('Scope, tee only vs direct (loss in dB), %s' % os.path.basename(SCOPE_SUMMARY))
        print('%10s %9s %8s %9s' % ('f', 'measured', 'model', 'meas-mod'))
        for i in range(len(m['f'])):
            print('%10s %+8.3f %+8.3f %+8.3f' % ('%g' % m['f'][i], m['tee_only'][i], pred[i], m['tee_only'][i] - pred[i]))
    print('\nPredicted loss at 10 kHz / 1 MHz / 10 MHz / 30 MHz:')
    for name, rs in SOURCE_OHMS.items():
        print('  %-24s %s dB' % (name, ' / '.join('%.2f' % x for x in btm.insertion_loss_db([1e4, 1e6, 1e7, 3e7], c, rs))))

    # --- figure ---
    fig, ax = plt.subplots(2, 2, figsize=(14, 9))
    a = ax[0, 0]
    a.loglog(f, np.abs(btm.inductor(f, c['large_L'], c['large_srf'], c['large_dcr'], c['large_r_damp'])),
             label='100 mH || %g ohm' % c['large_r_damp'])
    a.loglog(f, np.abs(btm.inductor(f, c['small_L'], c['small_srf'], c['small_dcr'])), label='100 uH')
    a.loglog(f, np.abs(btm.capacitor(f, c['ac_C'], c['ac_esl'], c['ac_esr'])), label='C_ac %.1f uF' % (1e6 * c['ac_C']))
    a.loglog(f, np.abs(btm.capacitor(f, c['feed_C'], esr=c['feed_esr'], srf=c['feed_srf'])),
             label='C_feed %g nF' % (1e9 * c['feed_C']))
    a.set_ylabel('|Z| [ohm]'); a.set_title('components')

    a = ax[0, 1]
    a.loglog(f, np.abs(btm.dc_path(f, c)), 'k', label='DC path')
    a.loglog(f, np.abs(btm.ac_path(f, c)), 'tab:green', label='AC path + 50 ohm load')
    a2 = a.twinx()
    a2.semilogx(f, btm.dc_port_leak_db(f, c), 'k:', lw=1)
    a2.set_ylabel('AC at the DC port vs node [dB] (dotted)')
    a.set_ylabel('|Z| [ohm]'); a.set_title('paths from the common node')

    a = ax[1, 0]
    for k, mk in (('scope', 'o'), ('ESA', 's')):
        if k in meas:
            m = meas[k]
            if 'tee_only' in m:
                a.errorbar(m['f'], m['tee_only'], m['tee_only_std'], fmt=mk, ms=3, capsize=2, color='tab:blue',
                           label='%s: tee only (+- spread over DC levels)' % k)
            if 'tee_ef500' in m:
                a.semilogx(m['f'], m['tee_ef500'], mk, ms=3, mfc='none', label='%s: tee+EF500' % k)
    for (name, rs), ls in zip(SOURCE_OHMS.items(), ('-', '--', ':')):
        a.semilogx(f, btm.insertion_loss_db(f, c, rs), ls, color='k', lw=1.2, label='model, ' + name)
    a.set_ylabel('insertion loss [dB] (positive = loses)'); a.set_title('loss: model vs stage 2 (mean over DC levels)')

    a = ax[1, 1]
    for k, mk in (('scope', 'o'), ('ESA', 's')):
        if k in meas:
            m = meas[k]
            if 'tee_only' in m:
                a.semilogx(m['f'], m['tee_only'] - btm.stage2_prediction(m['f'], c), mk + '-', ms=3,
                           label='%s: tee only - model' % k)
            if 'tee_ef500' in m:
                a.semilogx(m['f'], m['tee_ef500'] - btm.stage2_prediction(m['f'], c, with_ef500=True), mk + '--',
                           ms=3, mfc='none', label='%s: tee+EF500 - model' % k)
    a.axhline(0, color='k', lw=0.5)
    a.set_ylabel('measured - model [dB]'); a.set_title('difference')
    for a in ax.flat:
        a.grid(alpha=0.3, which='both'); a.legend(fontsize=7); a.set_xlabel('frequency [Hz]')
    fig.tight_layout()

    os.makedirs(SAVE_FOLDER, exist_ok=True)
    base = os.path.join(SAVE_FOLDER, datetime.now().strftime('%Y-%m-%d_%H-%M-%S') + '_bias_tee_model')
    for ext in ('pdf', 'png'):
        fig.savefig(base + '.' + ext, dpi=130)
    kw = dict(compression='gzip', compression_opts=4, shuffle=True)
    with h5py.File(base + '.h5', 'w') as h:
        h.attrs.update({'created': datetime.now().isoformat(), 'script': 'bias_tee_model_run.py (+ bias_tee_model.py)',
                        'circuit_json': json.dumps(c), 'scope_summary': SCOPE_SUMMARY, 'esa_summary': ESA_SUMMARY})
        h.create_dataset('frequency_Hz', data=f, **kw)
        for name, rs in SOURCE_OHMS.items():
            ds = h.create_dataset('loss_dB/%s' % name, data=btm.insertion_loss_db(f, c, rs), **kw)
            ds.attrs['source_ohm'] = rs
    print('\nSaved: %s.pdf / .png / .h5' % base)
    plt.show()


if __name__ == '__main__':
    main()
