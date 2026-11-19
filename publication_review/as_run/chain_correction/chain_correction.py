#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
Chain correction from swapped split runs: (CHAIN_B) - (CHAIN_A) for the RIN, measured on real detector signals.

A chain = ESA + its DC block + bias tee + Keithley (+ cables). Two parallel runs on the same split light with the detectors
on swapped chains (2026-11-15: 12:41 and 12:54, VIGO and PDA10D2 on a ~10/90 coupler):
    q = RIN(detector on CHAIN_B) - RIN(detector on CHAIN_A)  per set  =  +-(detector offset) + chain difference
    -> chain difference = mean of q over the two sets (the detector offset cancels), detector offset = half their difference.
Unlike the SDG test (esa_comparison_correction.py: ESA only, both ESAs on one T) this includes the ESA input impedance
seen from a 50 ohm detector, the DC blocks, the bias tee calibrations and the Keithleys: on 2026-11-15 it differed from
the SDG correction by a flat -0.35 .. -0.55 dB (ESA path) and +0.15 dB (bias tee + Keithley).

Per set: each detector's binned RIN is averaged over the runs in linear power, then the ratio (as the RIN scripts);
uncertainty = standard error from the run-to-run scatter of the per-run ratios. The bins are those of the runs (the RIN
ratio bins); valid only for their ESA settings (stored in the attributes, checked by apply_esa_correction.py).

Run with  py -3 chain_correction.py . Writes OUTPUT_H5 (+ .png / .pdf); the runs are only read.
"""

import glob
import json
import os
from datetime import datetime

import numpy as np
import h5py
import matplotlib.pyplot as plt

import rin_utils as rin
import esa_comparison_correction as esacorr

bt = rin.bt

# =============================================================================
# Settings
# =============================================================================
RIN_ROOT = r'C:\Users\Group Login\Documents\Jeppe_Surrow\Measurements\RIN\Parallel'
SPLIT_SETS = ['Amplified_pump_RIN_50_50_splitter_VIGO*ESA_FSW50_Keithley_2450_PDA10D2*ESA_FSV30_Keithley_2401_2095.6581',  # 12:41
              'Amplified_pump_RIN_50_50_splitter_VIGO*ESA_FSV30_Keithley_2401_PDA10D2*ESA_FSW50_Keithley_2450_2095.6579']  # 12:54
CHAIN_A = dict(esa='FSW50', bias_tee='No3', keithley='2450')
CHAIN_B = dict(esa='FSV30', bias_tee='No1', keithley='2401')       # correction = CHAIN_B - CHAIN_A
OUTPUT_H5 = r'C:\Users\Group Login\Documents\Jeppe_Surrow\Characterization\RIN_chain_correction\FSV30chain_minus_FSW50chain_correction_2026-11-15.h5'
SHOW_PLOTS = True


# =============================================================================
def chain_of(cfg, h, ch):
    spec = next((c for c in cfg['CHAINS'] if c.get('name') == ch), None)
    if spec is None:
        raise ValueError('no CHAINS entry for channel %s' % ch)
    return dict(esa=str(h['channels/%s' % ch].attrs['setting_esa']), bias_tee=str(spec.get('bias_tee')),
                keithley=str(spec.get('keithley')))


def load_set(pattern):
    folders = [p for p in glob.glob(os.path.join(RIN_ROOT, pattern)) if os.path.isdir(p)]
    if len(folders) != 1:
        raise SystemExit('SPLIT_SETS entry %r matches %d folders' % (pattern, len(folders)))
    on_b, on_a, ok, per, files, cfg0, f = [], [], [], [], [], None, None
    for p in sorted(glob.glob(os.path.join(folders[0], '*_rin_data.h5'))):
        try:
            h = h5py.File(p, 'r')
        except OSError:
            print('   skipped (cannot open, still being written?): %s' % os.path.basename(p)); continue
        with h:
            cfg = json.loads(h['config'].attrs['config_json'])
            r = h['ratio']
            chans = [str(r.attrs['ratio_channel']), str(r.attrs['reference_channel'])]
            where = {c: chain_of(cfg, h, c) for c in chans}
            cb = [c for c in chans if where[c] == CHAIN_B]
            ca = [c for c in chans if where[c] == CHAIN_A]
            if len(cb) != 1 or len(ca) != 1:
                raise SystemExit('%s: chains %s are not CHAIN_A %s + CHAIN_B %s' % (p, where, CHAIN_A, CHAIN_B))
            fr = r['frequency_Hz'][:]
            if f is None:
                f, cfg0, det_b = fr, cfg, cb[0]
            elif len(fr) != len(f) or not np.allclose(fr, f, rtol=1e-3):
                raise SystemExit('%s: other frequency bins than the first run' % p)
            b = 10 ** (h['channels/%s/binned/rin_dBc_Hz' % cb[0]][:] / 10)
            a = 10 ** (h['channels/%s/binned/rin_dBc_Hz' % ca[0]][:] / 10)
            on_b.append(b); on_a.append(a); ok.append(np.isfinite(r['ratio_dB'][:])); files.append(p)
            with np.errstate(all='ignore'):
                per.append(10 * np.log10(b / a))
    with np.errstate(all='ignore'):
        q = np.where(np.mean(ok, 0) >= 0.5, 10 * np.log10(np.nanmean(on_b, 0) / np.nanmean(on_a, 0)), np.nan)
        per = np.array(per)
        sem = np.nanstd(per, 0, ddof=1) / np.sqrt(np.sum(np.isfinite(per), 0))
    print('%s: %d runs, detector on CHAIN_B = %s' % (os.path.basename(folders[0])[:90], len(files), det_b))
    return dict(f=f, q=q, sem=sem, det_b=det_b, cfg=cfg0, files=files, folder=folders[0])


def main():
    sets = [load_set(p) for p in SPLIT_SETS]
    f = sets[0]['f']
    for s in sets[1:]:
        if len(s['f']) != len(f) or not np.allclose(s['f'], f, rtol=1e-3):
            raise SystemExit('the sets have different frequency bins')
        for k in ('ESA_SEGMENTS', 'ESA_AVERAGES', 'SYNC_BLOCK_AVERAGES', 'ESA_REF_LEVEL_DBM', 'ESA_ATTEN_DB', 'ESA_SWEEP_TYPE',
                  'BINS_PER_DECADE'):
            if s['cfg'][k] != sets[0]['cfg'][k]:
                raise SystemExit('the sets differ in %s' % k)
    dets = [s['det_b'] for s in sets]
    if len(sets) != 2 or dets[0] == dets[1]:
        raise SystemExit('need two sets with the detectors swapped between the chains (detector on CHAIN_B: %s)' % dets)
    corr = 0.5 * (sets[0]['q'] + sets[1]['q'])
    unc = 0.5 * np.hypot(sets[0]['sem'], sets[1]['sem'])
    det_off = 0.5 * (sets[1]['q'] - sets[0]['q'])        # d(det on CHAIN_B in set 2) - d(det on CHAIN_B in set 1)
    sdg = esacorr.correction_at(f)[0]
    cfg = sets[0]['cfg']

    print('\n(%s) - (%s) chain correction, mean per band:' % ('+'.join(CHAIN_B.values()), '+'.join(CHAIN_A.values())))
    for lo, hi in ((500, 700), (700, 1e3), (1e3, 1.5e3), (1.5e3, 3e3), (3e3, 1e4), (1e4, 1e5), (1e5, 1e6), (1e6, 3e6), (3e6, 1e7)):
        m = (f >= lo) & (f < hi) & np.isfinite(corr)
        if m.any():
            print('   %8s - %-8s  %+.2f dB +- %.2f   (SDG ESA part %+.2f, detector offset %s - %s %+.2f)'
                  % (rin._hz(lo), rin._hz(hi), corr[m].mean(), np.nanmean(unc[m]), np.nanmean(sdg[m]), dets[1], dets[0],
                     np.nanmean(det_off[m])))

    os.makedirs(os.path.dirname(OUTPUT_H5), exist_ok=True)
    with h5py.File(OUTPUT_H5, 'w') as hf:
        hf.attrs.update(created=datetime.now().isoformat(timespec='seconds'), esa_a=CHAIN_A['esa'], esa_b=CHAIN_B['esa'],
                        chain_a=json.dumps(CHAIN_A), chain_b=json.dumps(CHAIN_B),
                        quantity='RIN difference (CHAIN_B) - (CHAIN_A) in dB on the same light, detector offset removed by the '
                                 'detector swap; chain = ESA + DC block + bias tee + Keithley',
                        use='a RIN ratio with the other chain = CHAIN_B and the reference = CHAIN_A contains +correction_dB: '
                            'subtract it (reversed: add it). Only for the chain pairing and the ESA settings stored here.',
                        noise_segments=json.dumps([list(map(float, s)) for s in cfg['ESA_SEGMENTS'] if s[1] <= 1e7 * 1.0001]),
                        noise_averages=cfg['ESA_AVERAGES'], sync_block_averages=json.dumps(cfg['SYNC_BLOCK_AVERAGES']),
                        esa_ref_level_dbm=cfg['ESA_REF_LEVEL_DBM'], esa_atten_db=json.dumps(cfg['ESA_ATTEN_DB']),
                        esa_sweep_type=str(cfg['ESA_SWEEP_TYPE']), bins_per_decade=cfg['BINS_PER_DECADE'],
                        input_sets=json.dumps([os.path.basename(s['folder']) for s in sets]),
                        input_files=json.dumps([os.path.basename(p) for s in sets for p in s['files']]),
                        detector_on_chain_b_per_set=json.dumps(dets), sdg_correction_file=esacorr.OUTPUT_H5)
        for name, data in (('frequency_Hz', f), ('correction_dB', corr), ('uncertainty_dB', unc),
                           ('detector_offset_dB', det_off), ('per_set_dB', [s['q'] for s in sets]),
                           ('sdg_esa_correction_dB', sdg)):
            hf.create_dataset(name, data=np.asarray(data, float), compression='gzip', compression_opts=4, shuffle=True)
        hf['detector_offset_dB'].attrs['meaning'] = 'RIN(%s) - RIN(%s) on the same light, chains removed' % (dets[1], dets[0])
        hf['per_set_dB'].attrs['meaning'] = 'q = RIN(detector on CHAIN_B) - RIN(detector on CHAIN_A), one row per input set'
        hf['sdg_esa_correction_dB'].attrs['meaning'] = 'the SDG ESA-only correction at these bins, for comparison'
        bt._write_provenance(hf)
        rin.write_sources(hf['script'], [os.path.abspath(__file__)])
    print('\nSaved: %s' % OUTPUT_H5)

    band = np.isfinite(corr)
    with plt.rc_context({'pdf.fonttype': 42, 'font.family': 'sans-serif', 'font.size': 9}):
        fig, ax = plt.subplots(figsize=(7.2, 3.9))
        fig.patch.set_facecolor(bt.SURFACE)
        for s, col in zip(sets, (bt.MUTED, bt.INK2)):
            ax.semilogx(f, s['q'], color=col, lw=0.8, ls='--', label='%s on %s chain (detector offset included)' % (s['det_b'], CHAIN_B['esa']))
        ax.fill_between(f[band], (corr - unc)[band], (corr + unc)[band], color=bt.CATEGORICAL[0], alpha=0.2, lw=0)
        ax.semilogx(f, corr, color=bt.CATEGORICAL[0], lw=2, label='chain correction (mean of the two)')
        ax.semilogx(f, sdg, color=bt.CATEGORICAL[1], lw=1.2, label='SDG ESA-only correction')
        ax.axhline(0, color=bt.INK2, lw=0.8, ls=':')
        ax.set_xlim(400, 1.2e7)
        ax.set_xlabel('Frequency (Hz)')
        ax.set_ylabel('%s chain - %s chain (dB)' % (CHAIN_B['esa'], CHAIN_A['esa']))
        ax.set_title('RIN chain correction (%s) - (%s), real detector signals' % (' + '.join(CHAIN_B.values()), ' + '.join(CHAIN_A.values())),
                     loc='left', fontsize=9, color=bt.INK)
        ax.legend(frameon=False, fontsize=7.5, loc='lower right')
        bt._style_axes(ax)
        fig.tight_layout()
        for ext in ('png', 'pdf'):
            fig.savefig(OUTPUT_H5[:-3] + '.' + ext, dpi=150, facecolor=fig.get_facecolor())
        if SHOW_PLOTS:
            plt.show()
        plt.close(fig)


if __name__ == '__main__':
    main()
