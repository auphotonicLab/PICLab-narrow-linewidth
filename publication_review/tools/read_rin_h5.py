#!/usr/bin/env python3
"""
Read one *_rin_data.h5 (one RIN measurement) and recompute its RIN from the raw ESA traces.

    py -3 read_rin_h5.py "C:\\...\\2026-11-15_12-54-11_rin_data.h5"

Everything comes from the file itself:
    raw laser traces       channels/<name>/laser/s00 ... s04/trace_dBm   (+ frequency_Hz, attrs rbw_hz, v_before, v_after)
    raw background traces  channels/<name>/background/s00 ... s04/...      (laser blocked, same session)
    AC path loss used      channels/<name>/ac_path_loss_dB                  (bias tee + DC block - detector response, per point)
    detector output R      channels/<name> attr setting_pd_output_ohm
The only thing not repeated here is the bias tee stage-3 DC correction (0.9995 - 1.0000, i.e. < 0.005 dB in RIN).
"""

import sys

import h5py
import numpy as np

R_IN = 50.0                    # ESA input resistance (ohm)


def read_segments(group):
    """laser/ or background/ group -> list of dicts, one per ESA segment, in frequency order."""
    segs = []
    for key in sorted(group):                                   # 's00', 's01', ...
        g = group[key]
        segs.append(dict(name=key,
                         f=g['frequency_Hz'][()],
                         dbm=g['trace_dBm'][()].astype(float),       # power in the RBW, as read from the ESA
                         rbw=float(g.attrs['rbw_hz']),
                         v_dc=0.5 * (float(g.attrs['v_before']) + float(g.attrs['v_after']))))   # Keithley, mean of before/after
    return segs


def join(segs, key):
    """Concatenate one quantity over the segments; the boundary point shared by two segments is taken from the later one."""
    parts = []
    for i, s in enumerate(segs):
        x = s[key] if np.ndim(s[key]) else np.full(len(s['f']), s[key])
        if i + 1 < len(segs) and np.isclose(s['f'][-1], segs[i + 1]['f'][0]):
            x = x[:-1]
        parts.append(x)
    return np.concatenate(parts)


def recompute_rin(ch, noise_bw_factor=1.065):
    """One channel group of the h5 -> dict with f, RIN as measured and RIN with the background subtracted (dBc/Hz)."""
    laser, bg = read_segments(ch['laser']), read_segments(ch['background'])
    f = join(laser, 'f')
    psd_laser = 1e-3 * 10 ** (join(laser, 'dbm') / 10) / (noise_bw_factor * join(laser, 'rbw'))   # W/Hz at the ESA input
    psd_bg = 1e-3 * 10 ** (join(bg, 'dbm') / 10) / (noise_bw_factor * join(bg, 'rbw'))
    r_out = float(ch.attrs['setting_pd_output_ohm'])
    loss_db = ch['ac_path_loss_dB'][()]                                    # what the script used, per point
    to_voc2 = R_IN * ((R_IN + r_out) / R_IN) ** 2                          # W/Hz into 50 ohm -> V^2/Hz open circuit
    v_dark = np.mean([s['v_dc'] for s in bg])                              # laser blocked
    v = join(laser, 'v_dc') - v_dark                                       # DC voltage caused by the light, per point
    s_laser = psd_laser * 10 ** (loss_db / 10) * to_voc2
    s_bg = psd_bg * 10 ** (loss_db / 10) * to_voc2
    return dict(f=f, rin_raw_db=10 * np.log10(s_laser / v ** 2),
                rin_db=10 * np.log10(np.where(s_laser >= 2 * s_bg, s_laser - s_bg, np.nan) / v ** 2),   # 3 dB rule
                v_signal=float(np.mean(v)), v_dark=float(v_dark))


def main(path):
    with h5py.File(path, 'r') as h:
        print(h.attrs['label'])
        print('laser %s ... %s, background from %s' % (h.attrs['laser_t_start'], h.attrs['laser_t_end'],
                                                     h.attrs.get('background_t_start', '?')))
        for name in h['channels']:
            ch = h['channels'][name]
            r = recompute_rin(ch)
            stored = ch['rin_as_measured_dBc_Hz'][()]
            d = r['rin_raw_db'] - stored
            print('\n[%s] %s | %s' % (name, ch.attrs['esa_idn'][:22], ch.attrs['keithley_idn'][:32]))
            print('   segments: %s' % ', '.join('%s %g-%g Hz RBW %g' % (k, ch['laser'][k].attrs['start_hz'],
                                                                         ch['laser'][k].attrs['stop_hz'],
                                                                         ch['laser'][k].attrs['rbw_hz']) for k in sorted(ch['laser'])))
            print('   V signal %.4f V, V dark %.4f V' % (r['v_signal'], r['v_dark']))
            print('   recomputed - stored RIN (as measured): median %+.4f dB, max |diff| %.4f dB over %d points'
                  % (np.nanmedian(d), np.nanmax(np.abs(d)), len(d)))


if __name__ == '__main__':
    main(sys.argv[1])
