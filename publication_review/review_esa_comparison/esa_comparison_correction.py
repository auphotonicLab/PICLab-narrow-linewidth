#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ESA noise correction from esa_comparison.py runs: FSV30 - FSW50 for the noise PSD (dB), on the log bins of the RIN ratio.

Uses the runs made with the ESA settings of a RIN run (esa_comparison.py RIN_REFERENCE_H5), so the noise grid is the RIN
grid and rin_utils.log_bin gives the very bins of a RIN h5 ('ratio/frequency_Hz', 'channels/<ch>/binned/frequency_Hz').
Per run: the net PSD (trace minus the SDG-off background, linear power) of each ESA is log-binned, bins where either ESA is
less than MIN_ABOVE_BACKGROUND_DB above its background are left out, d = 10 log10(B / A) per pass, run value = mean of the
normal and swapped pass (the cable + EF500 paths cancel). Correction = mean over the runs, uncertainty = their standard
error. The runs need the same RIN reference settings; levels may differ (2026-11-15: -25, -30, -35 dBm gave the same
difference within ~0.1 dB, so it scales with the signal).

Using it: a RIN ratio of a chain on the FSV30 over one on the FSW50 contains + correction_dB  ->  subtract it
(the other way round: add it). Valid for the sweep layout of the reference run only (see attrs 'noise_segments').

Run with  py -3 esa_comparison_correction.py . Writes OUTPUT_H5 (+ .png / .pdf); the input files are not changed.
"""

import glob
import json
import os
from datetime import datetime

import numpy as np
import h5py
import matplotlib.pyplot as plt

import rin_utils as rin

bt = rin.bt

# =============================================================================
# Settings
# =============================================================================
COMPARISON_FOLDER = r'C:\Users\Group Login\Documents\Jeppe_Surrow\Characterization\ESA_comparison'
INPUT_GLOBS = ['FSV30_vs_FSW50_SDG_sweep_RIN_settings/*_esa_comparison.h5',          # -30 dBm, 3 runs
               'FSV30_vs_FSW50_SDG_sweep_RIN_settings_-25dBm/*_esa_comparison.h5',
               'FSV30_vs_FSW50_SDG_sweep_RIN_settings_-35dBm/*_esa_comparison.h5']
ESA_A, ESA_B = 'FSW50', 'FSV30'          # correction = ESA_B - ESA_A
BINS_PER_DECADE = None                   # None = as the RIN reference run of the inputs (its config: 50 on 2026-11-13)
MIN_ABOVE_BACKGROUND_DB = 10             # as esa_comparison.py
OUTPUT_H5 = os.path.join(COMPARISON_FOLDER, 'FSV30_minus_FSW50_noise_correction_2026-11-15.h5')
SHOW_PLOTS = True


# =============================================================================
def correction_at(f_hz, path=None):
    """The correction (dB) and its uncertainty at the frequencies f_hz (e.g. a RIN h5's 'ratio/frequency_Hz'), interpolated
    in log f between the correction's bins; NaN outside its range (it covers the noise segments, 500 Hz - 10 MHz on
    2026-11-15: nothing for a 10 - 30 MHz segment). The 13 Nov runs' bins lie within 0.05 % of the correction's."""
    with h5py.File(path or OUTPUT_H5, 'r') as h:
        fb, c, u = h['frequency_Hz'][:], h['correction_dB'][:], h['uncertainty_dB'][:]
    ok = np.isfinite(c)
    lf, x = np.log10(fb[ok]), np.log10(np.asarray(f_hz, float))
    out = np.interp(x, lf, c[ok], left=np.nan, right=np.nan)
    unc = np.interp(x, lf, np.where(np.isfinite(u[ok]), u[ok], np.nan), left=np.nan, right=np.nan)
    tol = 1e-3                                           # a bin a hair outside the end (edge rounding) still gets the end value
    out[(x < lf[0]) & (x > lf[0] - tol)], out[(x > lf[-1]) & (x < lf[-1] + tol)] = c[ok][0], c[ok][-1]
    return out, unc


def bins_per_decade(path):
    """BINS_PER_DECADE, or that of the RIN reference run the esa_comparison run at path copied its settings from."""
    if BINS_PER_DECADE:
        return BINS_PER_DECADE
    with h5py.File(path, 'r') as h:
        ref = json.loads(h['config'].attrs['config_json']).get('RIN_REFERENCE_H5')
    if not ref:
        raise SystemExit('%s has no RIN_REFERENCE_H5: set BINS_PER_DECADE' % path)
    with h5py.File(ref, 'r') as h:
        return int(json.loads(h['config'].attrs['config_json'])['BINS_PER_DECADE'])


def run_curve(path, nbin):
    """One esa_comparison run -> (f_bin, ESA difference dB per bin (mean of passes), per-pass dB, settings)."""
    with h5py.File(path, 'r') as h:
        cfg = json.loads(h['config'].attrs['config_json'])
        passes = json.loads(h.attrs['passes'])
        per_pass, fb = [], None
        for p in passes:
            ng = h['pass_%s' % p]['noise']
            f = ng['frequency_Hz'][:]
            net, ok = {}, np.ones(len(f), bool)
            for n in (ESA_A, ESA_B):
                s = 10 ** (ng['%s_dBm' % n][:] / 10)
                g = 10 ** (ng['%s_background_dBm' % n][:] / 10)
                net[n] = s - g
                ok &= s > g * 10 ** (MIN_ABOVE_BACKGROUND_DB / 10)
            fb_p, pa = rin.log_bin(f, np.where(ok, net[ESA_A], np.nan), nbin)
            _, pb = rin.log_bin(f, np.where(ok, net[ESA_B], np.nan), nbin)
            if fb is not None and not np.allclose(fb, fb_p):
                raise RuntimeError('%s: the passes have different frequency grids' % path)
            fb = fb_p
            with np.errstate(divide='ignore', invalid='ignore'):
                per_pass.append(10 * np.log10(pb / pa))
        if 'swapped' not in passes:
            bt.warn('%s has no swapped pass: its value includes the path difference' % os.path.basename(path))
    return fb, np.nanmean(per_pass, axis=0) if len(per_pass) > 1 else per_pass[0], np.array(per_pass), cfg


def tone_curve(path):
    with h5py.File(path, 'r') as h:
        t = {p: h['pass_%s/tones' % p] for p in json.loads(h.attrs['passes']) if 'tones' in h['pass_%s' % p]}
        if not t:
            return None, None
        f = next(iter(t.values()))['frequency_Hz'][:]
        d = np.mean([g['%s_dBm' % ESA_B][:] - g['%s_dBm' % ESA_A][:] for g in t.values()], axis=0)
    return f, d


def main():
    files = sorted(set(p for gpat in INPUT_GLOBS for p in glob.glob(os.path.join(COMPARISON_FOLDER, gpat))))
    if not files:
        raise SystemExit('no input files for INPUT_GLOBS in %s' % COMPARISON_FOLDER)
    nbin = bins_per_decade(files[0])
    print('log bins: %d per decade' % nbin)
    curves, levels, segs_ref, fb = [], [], None, None
    for path in files:
        f_b, d, per_pass, cfg = run_curve(path, nbin)
        segs = [list(map(float, s)) for s in cfg['NOISE_SEGMENTS']]
        if segs_ref is None:
            segs_ref, fb, ref_cfg = segs, f_b, cfg
        elif segs != segs_ref or len(f_b) != len(fb) or not np.allclose(f_b, fb):
            raise SystemExit('%s: other noise segments than %s - runs with different sweep layouts cannot be combined'
                             % (path, files[0]))
        for k in ('NOISE_AVERAGES', 'SYNC_BLOCK_AVERAGES', 'ESA_REF_LEVEL_DBM', 'ESA_ATTEN_DB', 'ESA_SWEEP_TYPE'):
            if cfg.get(k) != ref_cfg.get(k):
                raise SystemExit('%s: %s = %r, first run %r' % (path, k, cfg.get(k), ref_cfg.get(k)))
        curves.append(d)
        levels.append(cfg['NOISE_TOTAL_DBM'])
        print('%s  %+g dBm  passes %d' % (os.path.relpath(path, COMPARISON_FOLDER), cfg['NOISE_TOTAL_DBM'], len(per_pass)))
    c = np.array(curves)
    n_runs = np.sum(np.isfinite(c), axis=0)
    corr = np.nanmean(c, axis=0)
    with np.errstate(invalid='ignore'):
        sem = np.nanstd(c, axis=0, ddof=1) / np.sqrt(n_runs)
    sem[n_runs < 2] = np.nan

    tf, td = zip(*(tone_curve(p) for p in files))
    tones = [d for d in td if d is not None]
    tone_f = next((f for f in tf if f is not None), None)
    tone_d = np.mean(tones, axis=0) if tones else None

    print('\n%s - %s noise correction (dB), %d runs, mean per band:' % (ESA_B, ESA_A, len(files)))
    bands = ((500, 700), (700, 1e3), (1e3, 1.5e3), (1.5e3, 3e3), (3e3, 1e4), (1e4, 1e5), (1e5, 1e6), (1e6, 3e6), (3e6, 1e7))
    for lo, hi in bands:
        m = (fb >= lo) & (fb < hi) & np.isfinite(corr)
        if m.any():
            print('   %8s - %-8s  %+.2f dB  (bin scatter over runs +- %.2f dB)' % (rin._hz(lo), rin._hz(hi), corr[m].mean(),
                                                                                    np.nanmean(sem[m])))

    with h5py.File(OUTPUT_H5, 'w') as hf:
        hf.attrs.update(created=datetime.now().isoformat(timespec='seconds'), esa_a=ESA_A, esa_b=ESA_B,
                        quantity='noise PSD difference %s - %s (dB), background removed, mean of normal and swapped pass, '
                                 'mean over runs' % (ESA_B, ESA_A),
                        use='a RIN ratio with the other chain on %s and the reference on %s contains +correction_dB: subtract '
                            'it (reversed: add it). Valid for the sweep layout in noise_segments only.' % (ESA_B, ESA_A),
                        noise_segments=json.dumps(segs_ref), noise_averages=ref_cfg['NOISE_AVERAGES'],
                        sync_block_averages=json.dumps(ref_cfg['SYNC_BLOCK_AVERAGES']),
                        esa_ref_level_dbm=ref_cfg['ESA_REF_LEVEL_DBM'], esa_atten_db=json.dumps(ref_cfg['ESA_ATTEN_DB']),
                        esa_sweep_type=str(ref_cfg['ESA_SWEEP_TYPE']), rin_reference_h5=str(ref_cfg.get('RIN_REFERENCE_H5')),
                        bins_per_decade=nbin, min_above_background_db=MIN_ABOVE_BACKGROUND_DB,
                        input_files=json.dumps([os.path.relpath(p, COMPARISON_FOLDER) for p in files]),
                        noise_total_dbm_per_run=json.dumps(levels))
        for name, data in (('frequency_Hz', fb), ('correction_dB', corr), ('uncertainty_dB', sem), ('n_runs', n_runs),
                           ('per_run_dB', c)):
            hf.create_dataset(name, data=np.asarray(data, float), compression='gzip', compression_opts=4, shuffle=True)
        hf['uncertainty_dB'].attrs['meaning'] = 'standard error of the run values (NaN with fewer than 2 runs)'
        hf['per_run_dB'].attrs['rows'] = json.dumps([os.path.basename(p) for p in files])
        if tone_d is not None:
            g = hf.create_group('tones')
            g.attrs['meaning'] = 'tone peak %s - %s (dB), mean of passes and runs: gain only, for comparison' % (ESA_B, ESA_A)
            g.create_dataset('frequency_Hz', data=tone_f)
            g.create_dataset('difference_dB', data=tone_d)
        bt._write_provenance(hf)
        rin.write_sources(hf['script'], [os.path.abspath(__file__)])
    print('\nSaved: %s' % OUTPUT_H5)

    with plt.rc_context({'pdf.fonttype': 42, 'font.family': 'sans-serif', 'font.size': 9}):
        fig, ax = plt.subplots(figsize=(7.2, 3.8))
        fig.patch.set_facecolor(bt.SURFACE)
        for i, d in enumerate(c):
            ax.semilogx(fb, d, color=bt.MUTED, lw=0.7, alpha=0.8, label='single runs (%s dBm)' % ', '.join('%g' % x for x in levels) if i == 0 else None)
        ax.fill_between(fb, corr - sem, corr + sem, color=bt.CATEGORICAL[0], alpha=0.2, lw=0, label='+- standard error')
        ax.semilogx(fb, corr, color=bt.CATEGORICAL[0], lw=2, label='noise correction (mean of %d runs)' % len(files))
        if tone_d is not None:
            ax.semilogx(tone_f, tone_d, color=bt.CATEGORICAL[1], lw=1, marker='o', ms=3, label='tones (gain only)')
        ax.axhline(0, color=bt.INK2, lw=0.8, ls='--')
        ax.set_xlabel('Frequency (Hz)')
        ax.set_ylabel('%s - %s (dB)' % (ESA_B, ESA_A))
        ax.set_title('%s - %s noise correction on the RIN bins (subtract from %s-over-%s ratios)'
                     % (ESA_B, ESA_A, ESA_B, ESA_A), loc='left', fontsize=9, color=bt.INK)
        ax.legend(frameon=False, fontsize=8)
        bt._style_axes(ax)
        fig.tight_layout()
        for ext in ('png', 'pdf'):
            fig.savefig(OUTPUT_H5[:-3] + '.' + ext, dpi=150, facecolor=fig.get_facecolor())
        if SHOW_PLOTS:
            plt.show()
        plt.close(fig)


if __name__ == '__main__':
    main()
