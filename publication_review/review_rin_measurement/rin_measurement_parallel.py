#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RIN measurement of two (up to three) detector chains at the same time: each chain is its own
    detector -> bias tee, AC output -> EF500 DC block -> ESA
                bias tee, DC output -> Keithley (0 A source = high-Z voltmeter)
and all ESAs sweep together. Same physics, calibrations, safety prompts and files as rin_measurement.py (this script only
fills CHANNELS from CHAINS below and adds the comparison of two chains); everything not set here is taken from
rin_measurement.py (DETECTORS, BIAS_TEES, ESA_AVERAGES, Keithley settings, SAVE_FOLDER root ...).

Light:
    HARMONIC_ORDER = 1   the same laser split onto both detectors (e.g. another wavelength/detector pair, or a cross-check):
                         the two RIN spectra should agree, the ratio is a check of both chains.
    HARMONIC_ORDER = 2   one chain sees the laser (REFERENCE_CHANNEL), the other its second harmonic (RATIO_CHANNEL).
    HARMONIC_ORDER = 3   ... its third harmonic.
For an ideal undepleted conversion P_n ~ P^n, so RIN_n = n^2 RIN: the RATIO_CHANNEL - REFERENCE_CHANNEL difference is
20 log10(n) dB (+6.02 dB SHG, +9.54 dB THG). Pump depletion, a resonant (cavity) converter or a slow thermal response of the
crystal changes it - the measured ratio is shown against the ideal value, nothing is fitted.

Run with  py -3 rin_measurement_parallel.py . Everything is saved in SAVE_FOLDER/<label>/ like rin_measurement.py
(<timestamp>_rin_data.h5 with all channels, a csv per channel, plots, ESA screenshots, log) plus <timestamp>_rin_ratio.pdf/.svg
and a 'ratio' group in the h5.

Optional power meters (POWER_METERS, e.g. the THG output): read before and after every segment, saved in the h5.

Not used here: the HighFinesse (1550 nm only). The FSV30 allows 32001 sweep points per sweep, so ESA_SEGMENTS below are
split in segments of at most that many points (all chains use the same segments, so their frequency grids are identical).

Do not run it while another script uses one of the instruments (FSW50, FSV30, Keithley 2450 / 2401; addresses in
rin_measurement.py). The 2450 is also used by bias_tee_characterization.py, the 2401 by absolute_response_test.py.
"""

import os
import time

import numpy as np
import h5py
import matplotlib.pyplot as plt

import rin_measurement as base
import rin_utils as rin

bt = rin.bt
pic = rin.pic

# =============================================================================
# Settings
# =============================================================================

# --- the chains. detector = key of DETECTORS (or a unique start of one, e.g. 'VIGO'), bias_tee = key of BIAS_TEES, esa = key of ESA_ADDRESSES ('FSW50', 'FSV30'),
# keithley = key of KEITHLEY_ADDRESSES ('2450', '2401') - all in rin_measurement.py, which also holds the addresses.
# wavelength_nm: laser wavelength at THIS detector (the second harmonic detector sees the converted wavelength).
# None = not chosen yet: the script stops and asks you to set it (the instruments of each chain follow from the single-chain
# tests). Chains are named after their detector (file names, plots).
# 2026-11-12: VIGO (tap) on No3 + 2450 + FSW50, PDA10D2 (residual) on No1 + 2401 + FSV30 (split test, then before / after the chip).
# 2026-11-13 cascaded RIN, VIGO removed (the user's detectors): PDA10D2 = 1 % tap (pump, before the chip), PDA05CF2 = SHG
# (co-linear with the residual pump: block 2.1 um, the PDA05CF2 stops at 1700 nm), PDA10A2 = THG (fibre output).
# The FSV reads low below ~2 kHz (to be checked with an SDG sweep): it shows as a bend in the ratio there.
tap_chain = dict(name='PDA10D2', detector='PDA10D2_SM1FCA2', wavelength_nm=2095, bias_tee='No3', esa='FSW50', keithley='2450')
residual_chain = dict(name='VIGO', detector='VIGO', wavelength_nm=2095, bias_tee='No1', esa='FSV30', keithley='2401')

shg_chain = dict(name='PDA05CF2', detector='PDA05CF2_SM1FCA2', wavelength_nm=1047, bias_tee='No1', esa='FSV30', keithley='2401')
thg_chain = dict(name='PDA10A2', detector='PDA10A2', wavelength_nm=698, bias_tee='No1', esa='FSV30', keithley='2401')  # set when wired
# Runs:        CHAINS                  REFERENCE_CHANNEL  RATIO_CHANNEL  HARMONIC_ORDER  POWER_METERS
#   tap + SHG  [tap_chain, shg_chain]  'PDA10D2'          'PDA05CF2'     2   (+6.02 dB)  THG meter
#   tap + THG  [tap_chain, thg_chain]  'PDA10D2'          'PDA10A2'      3   (+9.54 dB)  SHG meter (PM100D)
#   SHG + THG  [shg_chain, thg_chain]  'PDA05CF2'         'PDA10A2'      1.5 (+3.52 dB)  [] (both on detectors)
CHAINS = [tap_chain, residual_chain]

# --- relation between the light of the chains (see the top of the file) ---
HARMONIC_ORDER = 1                               # 1 = same wavelength on both (split test, pump / residual pump),
                                                 # 2 = second harmonic, 3 = third harmonic on RATIO_CHANNEL
REFERENCE_CHANNEL = 'PDA10D2'                       # sees the laser
RATIO_CHANNEL = 'VIGO'                        # sees the laser (1) or its harmonic (2, 3); ratio = RATIO - REFERENCE (dB)

# --- power meters (Thorlabs, found by serial number; Lab_control.PM100USB): read before and after every ESA segment like
# the Keithleys (n_read readings each), also with the laser blocked (dark level); saved in the h5 under power_meters/<name>.
# THG = the THG fibre output of the conversion module, for the pump depletion. [] = none. Close the Thorlabs power meter
# software before starting: it holds the device. ---
POWER_METERS = [dict(name='THG', serial='P0024530', wavelength_nm=700, n_read=20)]   # SHG RIN runs: THG on its meter
# POWER_METERS = [dict(name='SHG', serial='P0024530', wavelength_nm=1047, n_read=20)]  # THG RIN runs: SHG on the PM100D (not live-tested)
# POWER_METERS = [dict(name='TAP', serial='P0024530', wavelength_nm=2095, n_read=20)]   # SHG + THG runs: 1 % tap on the PM100D (sensor 191025310)


# --- saving (a subfolder of rin_measurement.py's, so the kept-session file of the single script is not mixed up) ---
SAVE_FOLDER = os.path.join(base.SAVE_FOLDER, 'Parallel')
DEFAULT_SAVE_LABEL = ''
SHOW_PLOTS = True
EXTRA_SOURCE_FILES = ('rin_measurement_parallel.py',)      # stored in the h5 next to rin_utils.py

# --- series ---
N_MEASUREMENTS = 12                               # taken in a row without questions

# --- lockstep: the ESAs sweep in blocks of this many averages (one INIT each); all start a block together and the next block
# waits for the slowest ESA, so the sweeps of the chains stay within one block of each other and the slower ESA sets the speed.
# Must divide ESA_AVERAGES (rin_measurement.py: 20). 1 = tightest, 20 = no lockstep within a segment (each ESA alone). The FSV
# measured: 20 averages as one INIT 0.87 s, 10 x 2 0.89 s, 20 x 1 0.97 s (100 kHz - 2.6 MHz): small cost. Each INIT restarts the
# average on the FSV (checked), blocks are power-averaged here. ---
SYNC_BLOCK_AVERAGES = 2

# --- ESA: (start Hz, stop Hz, RBW Hz, VBW Hz, points), at most 32001 points each (FSV30); the spacing is the one of
# rin_measurement.py (10 Hz up to 100 kHz, 100 Hz above). RANGE_FROM_CALIBRATION of rin_measurement.py cuts / extends them. ---
ESA_SEGMENTS = [(1e3, 1e5, 10, 100, 9901),
                (1e5, 2.6e6, 100, 1e3, 25001),
                (2.6e6, 5.1e6, 100, 1e3, 25001),
                (5.1e6, 7.6e6, 100, 1e3, 25001),
                (7.6e6, 1e7, 100, 1e3, 24001)]
ESA_POINTS = 32001                               # for segments without their own points

# --- not available here ---
COMPARE_HIGHFINESSE = False


# =============================================================================
def detector_key(chain, det, detectors):
    """A DETECTORS key, or a unique start of one (any case): 'VIGO' -> 'VIGO_LabM-I-10.6'. Several matches
    ('PDA10D2': two fibre adapters) or none -> ValueError with the choices."""
    if det in detectors:
        return det
    hits = [k for k in detectors if k.lower().startswith(str(det).lower())]
    if len(hits) == 1:
        print('Chain %s: detector %r = %s' % (chain, det, hits[0]))
        return hits[0]
    raise ValueError('Chain %s: detector %r %s DETECTORS (%s)' % (
        chain, det, 'matches several' if hits else 'is not in', ', '.join(hits or detectors)))


def build_cfg():
    """rin_measurement.py's settings + this file's -> cfg with CHANNELS from CHAINS; -> (cfg, {channel: (detector, bias tee)})."""
    g = {k: v for k, v in vars(base).items() if k.isupper()}
    g.update({k: v for k, v in globals().items() if k.isupper()})       # the settings of this file win
    g['COMPARE_HIGHFINESSE'] = False
    if not 2 <= len(CHAINS) <= len(bt.CATEGORICAL):
        raise ValueError('CHAINS: 2 ... %d chains, got %d (rin_measurement.py is the single-chain script)'
                         % (len(bt.CATEGORICAL), len(CHAINS)))
    unset = ['%s: %s' % (c.get('name'), ', '.join(k for k in ('bias_tee', 'esa', 'keithley') if c.get(k) is None))
             for c in CHAINS if any(c.get(k) is None for k in ('bias_tee', 'esa', 'keithley'))]
    if unset:
        raise SystemExit('Choose the instruments of each chain in CHAINS (rin_measurement_parallel.py) - not set: %s.\n'
                         'bias_tee: %s;  esa: %s;  keithley: %s' % ('; '.join(unset), ', '.join(g['BIAS_TEES']),
                                                                  ', '.join(g['ESA_ADDRESSES']), ', '.join(g['KEITHLEY_ADDRESSES'])))
    chans, used = [], {}
    for chain in CHAINS:
        c = dict(chain)
        det, tee = detector_key(c.get('name'), c.pop('detector'), g['DETECTORS']), c.pop('bias_tee')
        wl = c.pop('wavelength_nm', None)
        spec = c
        spec.update(base.detector_channel(g['DETECTORS'][det], wl, base.bias_tee_path(g['BIAS_TEES'], tee)))
        chans.append(spec)
        used[spec['name']] = (det, tee)
    tees = [t for _, t in used.values()]
    if len(set(tees)) != len(tees):
        raise ValueError('Every chain needs its own bias tee (they are separate pieces of hardware), got %s' % tees)
    dets = [d for d, _ in used.values()]
    if len(set(dets)) != len(dets):
        print('NOTE: the same DETECTORS entry is used in more than one chain - two pieces of hardware are meant.')
    for key in ('REFERENCE_CHANNEL', 'RATIO_CHANNEL'):
        if g[key] not in used:
            raise ValueError('%s = %r is not a chain name (%s)' % (key, g[key], ', '.join(used)))
    if g['REFERENCE_CHANNEL'] == g['RATIO_CHANNEL']:
        raise ValueError('REFERENCE_CHANNEL and RATIO_CHANNEL must be two different chains')
    if not isinstance(g['HARMONIC_ORDER'], (int, float)) or g['HARMONIC_ORDER'] < 1:
        raise ValueError('HARMONIC_ORDER must be 1 (same light), 2 (SHG), 3 (THG) ..., got %r' % (g['HARMONIC_ORDER'],))
    g['CHANNELS'] = chans
    g['N_MEASUREMENTS'] = N_MEASUREMENTS
    cfg = bt.config_from_globals(g)
    rin.validate_config(cfg)
    return cfg, used


# =============================================================================
# Comparison of two chains
# =============================================================================

def relate(cfg, R, results):
    """RATIO_CHANNEL minus REFERENCE_CHANNEL (log-binned RIN, dB) against the ideal 20 log10(HARMONIC_ORDER): printed per
    decade, stored in the 'ratio' group of the run's h5 and plotted. Both chains use the same segments, so the bins agree."""
    ref, oth = cfg.REFERENCE_CHANNEL, cfg.RATIO_CHANNEL
    a, b = results[ref]['binned'], results[oth]['binned']
    if len(a['f']) != len(b['f']) or not np.allclose(a['f'], b['f'], rtol=1e-9):
        bt.warn('The binned frequency grids of %s and %s differ - no comparison made.' % (ref, oth))
        return
    f = np.asarray(a['f'], float)
    ideal = 20.0 * np.log10(cfg.HARMONIC_ORDER)
    ratio = np.asarray(b['rin_db'], float) - np.asarray(a['rin_db'], float)
    full = (np.asarray(a.get('calibrated', 1.0)) == rin.CAL_FULL) & (np.asarray(b.get('calibrated', 1.0)) == rin.CAL_FULL)

    print('\nRIN %s - RIN %s (order %g: ideal %+.2f dB; bins above the measurement floor of both chains)' % (oth, ref, cfg.HARMONIC_ORDER, ideal))
    for lo in 10.0 ** np.arange(0, 10):
        sel = (f >= lo) & (f < 10 * lo) & np.isfinite(ratio)
        if sel.any():
            print('   %9s - %-9s  %+6.2f dB  (%+.2f dB from ideal, %d bins)%s'
                  % (rin._hz(lo), rin._hz(10 * lo), np.median(ratio[sel]), np.median(ratio[sel]) - ideal, int(sel.sum()),
                     '' if full[sel].all() else '   * detector response not fully calibrated in part of it'))

    base_path = R.last_h5[:-len('_data.h5')]
    ckw = dict(compression='gzip', compression_opts=4, shuffle=True)
    with h5py.File(R.last_h5, 'a') as h:
        if 'ratio' in h:
            del h['ratio']
        g = h.create_group('ratio')
        for key, arr in (('frequency_Hz', f), ('rin_reference_dBc_Hz', a['rin_db']), ('rin_other_dBc_Hz', b['rin_db']),
                         ('ratio_dB', ratio), ('response_fully_calibrated', full.astype(np.uint8))):
            g.create_dataset(key, data=np.asarray(arr), **ckw)
        g.attrs.update(reference_channel=ref, ratio_channel=oth, harmonic_order=float(cfg.HARMONIC_ORDER), ideal_dB=ideal,
                       note='ratio_dB = rin_other - rin_reference (log-binned RIN, background subtracted; NaN where either '
                            'chain is within MIN_ABOVE_BACKGROUND_DB of its floor). ideal_dB = 20 log10(order): undepleted P ~ P0^n.')
    plot_relation(cfg, R, results, f, ratio, ideal, ref, oth, base_path)


def plot_relation(cfg, R, results, f, ratio, ideal, ref, oth, base_path):
    names = [ch.name for ch in R.channels]
    stamp = os.path.basename(base_path)[:19]
    with plt.rc_context({'pdf.fonttype': 42, 'font.family': 'sans-serif', 'font.size': 9}):
        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(8.5, 7.2), sharex=True, gridspec_kw={'height_ratios': [3, 2]})
        fig.patch.set_facecolor(bt.SURFACE)
        for name in (ref, oth):
            c, r = bt.CATEGORICAL[names.index(name)], results[name]['binned']
            wl = next((x['wavelength_nm'] for x in cfg.CHANNELS if x['name'] == name and x.get('wavelength_nm')), None)
            rin.shade_uncalibrated((ax1, ax2), r, name)
            ax1.plot(r['f'], r['rin_db'], '-', color=c, lw=1.4, label='%s  RIN%s' % (name, (' (%g nm)' % wl) if wl else ''))
            if np.isfinite(r['floor_db']).any():
                ax1.plot(r['f'], r['floor_db'], ':', color=c, lw=1.1, label='%s  measurement floor' % name)
        ax2.plot(f, ratio, '-', color=bt.INK, lw=1.4, label='%s - %s' % (oth, ref))
        ax2.axhline(ideal, color=bt.INK2, ls='--', lw=1.0, label='ideal 20 log10(%g) = %+.2f dB' % (cfg.HARMONIC_ORDER, ideal))
        ax1.set_ylabel('RIN (dBc/Hz), single-sided')
        ax2.set_ylabel('RIN difference (dB)')
        ax2.set_xlabel('Frequency (Hz)')
        ax1.set_title('Parallel RIN   %s\n%s - %s,  harmonic order %g' % (stamp, oth, ref, cfg.HARMONIC_ORDER),
                      loc='left', color=bt.INK, fontsize=10)
        for ax in (ax1, ax2):
            ax.set_xscale('log')
            bt._style_axes(ax)
            ax.legend(fontsize=8, frameon=False, labelcolor=bt.INK2)
        fig.tight_layout()
        rin._finish(fig, base_path + '_ratio', cfg.SHOW_PLOTS)


# =============================================================================
def main():
    cfg, used = build_cfg()
    rin.bt.VERBOSE = cfg.VERBOSE
    print('Chains:')
    for c in cfg.CHANNELS:
        print('   %-4s %-20s bias tee %-4s  ESA %s %s   Keithley %s %s   laser %s'
              % (c['name'], used[c['name']][0], used[c['name']][1], c['esa'], c['esa_ip'], c['keithley'],
                 c['keithley_ip'] or c['keithley_port'], ('%g nm' % c['wavelength_nm']) if c['wavelength_nm'] else 'not set'))
    for p in cfg.POWER_METERS or []:
        print('   power meter %s: serial %s at %g nm' % (p['name'], p['serial'], p['wavelength_nm']))
    print('Relation: %s - %s, harmonic order %g (ideal %+.2f dB)'
          % (cfg.RATIO_CHANNEL, cfg.REFERENCE_CHANNEL, cfg.HARMONIC_ORDER, 20 * np.log10(cfg.HARMONIC_ORDER)))
    print('Sweeps: %s\n' % (('lockstep, blocks of %d of the %d averages, the slowest ESA sets the pace' % (
        cfg.SYNC_BLOCK_AVERAGES, cfg.ESA_AVERAGES)) if cfg.SYNC_BLOCK_AVERAGES else 'each ESA runs all its averages alone'))

    label = rin.bt.safe_name(rin.bt.ask_label(cfg.SAVE_FOLDER, cfg.DEFAULT_SAVE_LABEL, title='Parallel RIN measurement')) or 'unlabelled'
    print('Label: %s   (saved in %s)' % (label, os.path.join(cfg.SAVE_FOLDER, label)))
    rin.prepare_label_folder(cfg, label)

    R = rin.RinSetup(cfg, range_from_calibration=cfg.RANGE_FROM_CALIBRATION)     # connects every ESA and Keithley
    try:
        R.prepare_dc_monitors()                          # Keithleys: reset only if not a high-Z voltmeter
        R.confirm_dc_block()                             # every ESA: DC coupling only after 'yes' for ITS chain
        for ch in R.channels:
            try:
                print('ESA [%s]: reference level %s dBm, attenuation %s dB%s'
                      % (ch.name, ch.esa.instr.query('DISP:TRAC:Y:RLEV?').strip(), ch.esa.instr.query('INP:ATT?').strip(),
                         ' (auto)' if cfg.ESA_ATTEN_DB is None else ''))
            except Exception:
                pass
        background = R.get_background()
        n = cfg.N_MEASUREMENTS
        while True:
            for i in range(n):
                if n > 1:
                    print('\n----- measurement %d of %d -----' % (i + 1, n))
                results = rin.run_measurement(R, label, background)
                try:
                    relate(cfg, R, results)              # after the data are saved: a failure here loses nothing
                except Exception as e:
                    bt.warn('comparison of the chains failed (%s) - the RIN data are saved' % e)
                if i + 1 < n:
                    time.sleep(cfg.PAUSE_BETWEEN_S)
            nxt = rin.ask_next(cfg, label, n)
            if nxt is None:                              # q
                break
            if nxt == 'k':
                R.keep_session = True
                break
            if nxt == 'b':
                background = R.measure_background()
            else:
                if nxt[0] != label:
                    rin.prepare_label_folder(cfg, nxt[0])
                label, n = nxt
    except rin.NotConfirmed as e:
        print('\n%s' % e)
    finally:
        R.close()


if __name__ == '__main__':
    main()
