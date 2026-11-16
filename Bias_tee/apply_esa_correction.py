#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
Applies a FSV30 - FSW50 correction to the RIN ratio of parallel RIN runs. CORRECTION selects which:
    'chain' - chain_correction.py: whole chain (ESA + DC block + bias tee + Keithley) from swapped split runs on real detector
              signals; applied only where both chains are paired exactly as in its split (esa, bias tee, Keithley). Preferred.
    'esa'   - esa_comparison_correction.py: ESA only, from the SDG (both ESAs on one T); misses the ~0.4 dB that the ESA
              input impedance makes with a 50 ohm detector (2026-11-15).
Each goes to its own OUTPUT_ROOT with its own file names; the raw runs are never changed.

The raw run files are only READ. For every run whose ESA settings match the correction (noise segments up to 10 MHz,
averages, lockstep blocks, reference level, attenuation, sweep type, log bins) it writes a NEW file
    OUTPUT_ROOT\<run folder>\<run stamp><SUFFIX>   (SUFFIX _rin_ratio_chain_corrected.h5 / _rin_ratio_ESA_corrected.h5)
with the raw ratio, the correction as applied, and the corrected ratio. Runs with other settings are listed and skipped.
Sign: ratio = other - reference. Other on ESA_B / CHAIN_B (FSV30) and reference on ESA_A / CHAIN_A (FSW50): the ratio
contains +correction -> subtracted; the other way round: added; both on the same ESA: nothing ('esa' only).

Run with  py -3 apply_esa_correction.py . Existing output files are replaced (they are derived data); the raw data never.
"""

import glob
import hashlib
import json
import os
from datetime import datetime

import numpy as np
import h5py

import rin_utils as rin
import esa_comparison_correction as corrmod
import chain_correction as chainmod

bt = rin.bt

# =============================================================================
# Settings
# =============================================================================
SOURCE_ROOT = r'C:\Users\Group Login\Documents\Jeppe_Surrow\Measurements\RIN\Parallel'
SOURCE_GLOB = '*/*_rin_data.h5'                          # relative to SOURCE_ROOT; non-matching runs are skipped
CORRECTION = 'chain'                                     # 'chain' (preferred) or 'esa', see above
CORRECTIONS = {
    'chain': dict(h5=chainmod.OUTPUT_H5,                 # ...\Characterization\RIN_chain_correction\FSV30chain_minus_FSW50chain_correction_2026-11-15.h5
                  out=r'C:\Users\Group Login\Documents\Jeppe_Surrow\Measurements\RIN\Parallel_chain_corrected_2026-11-15',
                  suffix='_rin_ratio_chain_corrected.h5'),
    'esa': dict(h5=corrmod.OUTPUT_H5,                    # ...\Characterization\ESA_comparison\FSV30_minus_FSW50_noise_correction_2026-11-15.h5
                out=r'C:\Users\Group Login\Documents\Jeppe_Surrow\Measurements\RIN\Parallel_ESA_corrected_2026-11-15',
                suffix='_rin_ratio_ESA_corrected.h5')}
CORRECTION_H5, OUTPUT_ROOT, SUFFIX = (CORRECTIONS[CORRECTION][k] for k in ('h5', 'out', 'suffix'))
MATCH_KEYS = {'ESA_AVERAGES': 'noise_averages', 'SYNC_BLOCK_AVERAGES': 'sync_block_averages',
              'ESA_REF_LEVEL_DBM': 'esa_ref_level_dbm', 'ESA_ATTEN_DB': 'esa_atten_db', 'ESA_SWEEP_TYPE': 'esa_sweep_type',
              'BINS_PER_DECADE': 'bins_per_decade'}


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for b in iter(lambda: fh.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def same(a, b):
    """Run setting a vs correction attribute b (attributes are stored as JSON strings or numbers)."""
    if isinstance(b, (bytes, str)):
        try:
            b = json.loads(b)
        except (ValueError, TypeError):
            pass
    if isinstance(a, (int, float)) and isinstance(b, (int, float, np.integer, np.floating)):
        return np.isclose(float(a), float(b))
    return str(a) == str(b)


def main():
    with h5py.File(CORRECTION_H5, 'r') as hc:
        ca = dict(hc.attrs)
        esa_a, esa_b = str(ca['esa_a']), str(ca['esa_b'])
        csegs = json.loads(ca['noise_segments'])
    chain_a = json.loads(ca['chain_a']) if 'chain_a' in ca else None
    chain_b = json.loads(ca['chain_b']) if 'chain_b' in ca else None
    csha = sha256(CORRECTION_H5)
    files = sorted(glob.glob(os.path.join(SOURCE_ROOT, SOURCE_GLOB)))
    done, skipped = [], []
    for src in files:
        rel = os.path.relpath(src, SOURCE_ROOT)
        try:
            h = h5py.File(src, 'r')
        except OSError as e:
            skipped.append((rel, 'cannot open (%s)' % e)); continue
        with h:
            if 'ratio' not in h:
                skipped.append((rel, 'no ratio group')); continue
            cfg = json.loads(h['config'].attrs['config_json'])
            segs = [list(map(float, s)) for s in cfg['ESA_SEGMENTS'] if s[1] <= csegs[-1][1] * 1.0001]
            why = []
            if segs != csegs:
                why.append('other ESA segments below %s' % rin._hz(csegs[-1][1]))
            why += ['%s = %r (correction %s)' % (k, cfg.get(k), ca[a]) for k, a in MATCH_KEYS.items() if not same(cfg.get(k), ca[a])]
            if why:
                skipped.append((rel, '; '.join(why))); continue
            r = h['ratio']
            ref, oth = str(r.attrs['reference_channel']), str(r.attrs['ratio_channel'])
            e_ref, e_oth = (str(h['channels/%s' % c].attrs['setting_esa']) for c in (ref, oth))
            if chain_a:                                      # whole-chain correction: esa + bias tee + Keithley must match
                try:
                    k_ref, k_oth = (chainmod.chain_of(cfg, h, c) for c in (ref, oth))
                except (KeyError, ValueError) as e:
                    skipped.append((rel, 'chains not readable (%s)' % e)); continue
                sign = 1 if (k_oth, k_ref) == (chain_b, chain_a) else -1 if (k_oth, k_ref) == (chain_a, chain_b) else None
                if sign is None:
                    skipped.append((rel, "chain pairing %s / %s is not the correction's %s / %s" % (k_oth, k_ref, chain_b, chain_a)))
                    continue
            else:
                sign = 1 if (e_oth, e_ref) == (esa_b, esa_a) else -1 if (e_oth, e_ref) == (esa_a, esa_b) else 0
            f = r['frequency_Hz'][:]
            c, u = corrmod.correction_at(f, CORRECTION_H5)
            applied = sign * c                                  # what the raw ratio contains from the ESAs
            if sign == 0:
                applied, u = np.zeros_like(f), np.zeros_like(f)
            raw = r['ratio_dB'][:]
            data = dict(frequency_Hz=f, ratio_dB_raw=raw, correction_dB=applied, correction_uncertainty_dB=np.abs(u),
                        ratio_dB_corrected=raw - applied, rin_other_dBc_Hz_raw=r['rin_other_dBc_Hz'][:],
                        rin_reference_dBc_Hz_raw=r['rin_reference_dBc_Hz'][:])
            if 'response_fully_calibrated' in r:
                data['response_fully_calibrated'] = r['response_fully_calibrated'][:]
            rattrs = {k: r.attrs[k] for k in r.attrs}
            t_start = h.attrs.get('laser_t_start', '')
        out = os.path.join(OUTPUT_ROOT, os.path.dirname(rel), os.path.basename(src).replace('_rin_data.h5', SUFFIX))
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with h5py.File(out, 'w') as ho:
            ho.attrs.update(created=datetime.now().isoformat(timespec='seconds'), derived_data='YES - %s-corrected ratio, not raw data' % CORRECTION, source_file=os.path.join(os.path.basename(SOURCE_ROOT), rel), source_sha256=sha256(src),
                            source_laser_t_start=str(t_start), correction_kind=CORRECTION, correction_file=CORRECTION_H5, correction_sha256=csha,
                            correction_created=str(ca.get('created', '')), reference_channel=ref, reference_esa=e_ref,
                            ratio_channel=oth, ratio_esa=e_oth, sign=sign,
                            correction_quantity=str(ca.get('quantity', '')),
                            formula='ratio_dB_corrected = ratio_dB_raw - correction_dB; correction_dB = sign x (%s - %s '
                                    'correction) at the ratio bins, sign = +1 for other on %s / reference on %s, -1 reversed, '
                                    '0 same ESA. NaN where the correction has no value (outside %s - %s).'
                                    % (esa_b, esa_a, esa_b, esa_a, rin._hz(csegs[0][0]), rin._hz(csegs[-1][1])),
                            harmonic_order=float(rattrs.get('harmonic_order', np.nan)), ideal_dB=float(rattrs.get('ideal_dB', np.nan)),
                            source_ratio_note=str(rattrs.get('note', '')))
            for k, v in data.items():
                ho.create_dataset(k, data=np.asarray(v, float), compression='gzip', compression_opts=4, shuffle=True)
            bt._write_provenance(ho)
            rin.write_sources(ho['script'], [os.path.abspath(__file__), os.path.abspath(corrmod.__file__),
                                             os.path.abspath(chainmod.__file__)])
        done.append((rel, sign, e_oth, e_ref))
    readme = os.path.join(OUTPUT_ROOT, 'README.txt')
    os.makedirs(OUTPUT_ROOT, exist_ok=True)
    with open(readme, 'w', encoding='utf-8') as fh:
        fh.write('DERIVED DATA - %s-corrected RIN ratios. The raw runs are in %s and were not changed.\n\n' % (CORRECTION, SOURCE_ROOT))
        fh.write('Made %s by Code\\PICLab-narrow-linewidth\\Bias_tee\\apply_esa_correction.py\n' % datetime.now().isoformat(timespec='seconds'))
        fh.write('Correction: %s (sha256 %s)\n' % (CORRECTION_H5, csha))
        fh.write('  = %s\n' % ca.get('quantity', ''))
        fh.write('Each <stamp>%s holds ratio_dB_raw, correction_dB (as subtracted), ratio_dB_corrected, the raw\n'
                 'per-chain RIN of the ratio group, and the source file name + sha256.\n\n' % SUFFIX)
        fh.write('%d runs corrected (sign +1 = other on %s, reference on %s), %d skipped:\n' % (len(done), esa_b, esa_a, len(skipped)))
        for rel, why in skipped:
            fh.write('  SKIPPED %s: %s\n' % (rel, why))
    print('%d runs corrected -> %s' % (len(done), OUTPUT_ROOT))
    signs = {}
    for rel, s, eo, er in done:
        signs.setdefault((s, eo, er), set()).add(os.path.dirname(rel))
    for (s, eo, er), folders in sorted(signs.items()):
        print('   sign %+d (other on %s, reference on %s): %d folders' % (s, eo, er, len(folders)))
    print('%d skipped (listed in README.txt)' % len(skipped))
    for rel, why in skipped[:8]:
        print('   %s: %s' % (rel[:100], why[:120]))


if __name__ == '__main__':
    main()
