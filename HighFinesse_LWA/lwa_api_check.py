#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Check HighFinesse's beta Python API (lwa_api 0.2.1, "External Access Guide") against what we use now
===================================================================================================

    lwa_api_check.py   <- this file: settings at the top, then  py -3 lwa_api_check.py
    lwa_utils.py       <- our interface to the old GUI (LWA_Control.exe); its analysis functions are reused here

What lwa_api is (from the guide, the wheel and HighFinesse's own example scripts)
    * It opens the instrument ITSELF (PicoScope 5000A digitizer + analyzer on its FTDI serial port) and does the
      acquisition and analysis in the background - it does not talk to LWA_Control.exe. The guide: an instrument
      that is "already opened somewhere else" raises InstrumentNotFound, so the old GUI must be CLOSED while it runs.
    * Frequency noise only: Dataset.fnd (Hz/rtHz) = sqrt(scipy.signal.periodogram(timeseries)), plus timeseries,
      lineshape, effective_lw (beta line), intrinsic_lw (white floor 1-10 MHz), Gaussian / Lorentzian FWHM.
      There is NO intensity-noise / RIN output and no way to set the analyzer's output mode.
    * Settings: wavelength, resolution (10 Hz ... 1 kHz = 100 ms ... 1 ms observation), averaging mode
      (0 incremental, 1 single shot, 2-10 rolling), cutoff (LWA-1k). get_dataset() blocks until a NEW dataset.

Run (from the VS Code terminal, in this folder)
    0. py -3 -m pip install "<folder>\\lwa_api-0.2.1-cp310-abi3-win_amd64.whl"
       (the wheel is proprietary, "Private :: Do Not Upload": do NOT put it into the git repository)
    1. DEMO = True: py -3 lwa_api_check.py   -> LWA.demo(), a simulated instrument: checks that the package runs on this
       Python; the old GUI may stay open. The numbers are those of the simulation.
    2. Reference with the OLD GUI right before step 3 (same laser, same power; GUI: FN mode, Averaging Off):
           cd diag_out;  py -3 ..\\lwa_utils.py probe --repeat 20 --datasets noise,lineshape;  cd ..
       -> diag_out\\probe.h5 (20 captures, noise/mean = power average in Hz^2/Hz).
    3. CLOSE LWA_Control.exe, set DEMO = False, run again (~1 min). Afterwards start the GUI again.

Checks (PASS / FAIL / INFO in the console; everything in diag_out\\lwa_api_check_<time>.h5 and .png)
    A  connection: the devices found, status (locked, optical power, wavelength, cutoff)
    B  speed: seconds per get_dataset() in single-shot mode (old GUI via lwa_utils: ~0.45 s per capture)
    C  fnd = sqrt(periodogram(timeseries)) recomputed here (HighFinesse's own definition) - units, single-sided
    D  effective_lw = beta separation of fnd: our beta_separation_linewidth (= old GUI's Effective to 1e-9) and
       HighFinesse's example effective_linewidth_comparison.py
    E  intrinsic_lw against pi x mean floor and the Mode(stat)-like estimate, 1-10 MHz (INFO: definition unknown)
    F  consecutive single-shot datasets independent (correlation of their 1-10 MHz floors ~ 0), new timestamps
    G  averaging mode N: level against the power average of single shots ->  0 dB = power average,
       -0.93 dB (N = 10) = amplitude average (as the old GUI's FN), -2.17 dB = dB average (as the old GUI's RIN)
    H  absolute level against the old GUI (probe.h5 of step 2): ratio of the power-averaged spectra in the same
       log bins (median per decade), and the effective linewidth of both. Not the same capture (the two cannot run
       at the same time), so only a statistical comparison: expect |median| < ~0.2 dB if both agree.
"""
from __future__ import annotations

import datetime as _dt
import math
import os
import sys
import time

import numpy as np

import lwa_utils as lu

# =============================================================================
# Settings
# =============================================================================
DEMO = True                       # True: LWA.demo() (simulated, no hardware). False: the real instrument (GUI closed!)
ANALYZER_SN = None                # e.g. 'LWA-1k-1550-SN1006'; None = the only one enumerate_devices() finds
DIGITIZER_SN = None               # e.g. 'LWA-D-10xx';          None = the only one found
WAVELENGTH_NM = 1550
RESOLUTION_HZ = 50                # 50 Hz = the old GUI's grid (49.99996 Hz lines, 20 ms), so H compares like with like
CUTOFF = None                     # None = leave as it is; '10Hz' / '1kHz' / '10kHz' / '100kHz' (LWA-1k)
N_SINGLE = 20                     # single-shot datasets (B-F, and the power average for G, H)
AVG_MODE = 10                     # rolling-average mode tested in G (2 ... 10); 0 = skip G
N_AVG = 3                         # independent averaged datasets for G (AVG_MODE new shots apart)
LOCK_TIMEOUT_S = 30.0             # wait this long for 'locked' before giving up
REFERENCE_H5 = os.path.join('diag_out', 'probe.h5')   # old-GUI reference for H (lwa_utils probe, FN mode); None = skip H
REFERENCE_MAX_AGE_MIN = 60        # warn if the reference is older than this
OUT_FOLDER = 'diag_out'
SAVE_TIMESERIES = 1               # number of single-shot timeseries saved in the h5 (they can be large)
BINS_PER_DECADE = 20
F_BAND = (1e3, 1e7)               # band of the level comparisons G, H
FLOOR_BAND = (1e6, 1e7)           # white floor (E, F) - the API's own intrinsic band


# =============================================================================
def periodogram_fnd(x, fs):
    """scipy.signal.periodogram(x, fs) (constant detrend, boxcar, one-sided density) -> (f, sqrt(Pxx)), numpy only."""
    x = np.asarray(x, float)
    x = x - x.mean()
    n = len(x)
    p = np.abs(np.fft.rfft(x)) ** 2 / (fs * n)
    p[1:-1 if n % 2 == 0 else None] *= 2
    return np.fft.rfftfreq(n, 1.0 / fs), np.sqrt(p)


def hf_effective_lw(freq, fnd, f_cut=10.0):
    """HighFinesse's effective_linewidth_comparison.py (installer 1.0.14, examples/python), unchanged in substance."""
    df = freq[1] - freq[0]
    m = (f_cut <= freq) & (freq <= 10e6)
    freq, fnd = freq[m], fnd[m]
    beta = 2 * np.sqrt(2 * np.log(2) * freq) / np.pi
    area = (fnd[beta < fnd] ** 2).sum() * df
    if fnd[0] > beta[0]:
        area += fnd[0] ** 2 * freq[0]
    return float(2 * np.sqrt(2 * np.log(2) * area))


def level_db(f1, s1, f2, s2, band=F_BAND, per_decade=BINS_PER_DECADE):
    """s1 / s2 (linear PSDs on their own grids) in the same log bins (linear means) -> (median dB, {decade: dB},
    (f_bins, dB per bin))."""
    out = []
    for f, s in ((f1, s1), (f2, s2)):
        m = (f >= band[0]) & (f < band[1]) & np.isfinite(s)      # < : not the Nyquist line at 10 MHz
        out.append(lu.log_bin(f[m], s[m], per_decade))
    (fa, a), (fb, b) = out
    common, ia, ib = np.intersect1d(np.round(np.log10(fa) * per_decade, 6), np.round(np.log10(fb) * per_decade, 6),
                                    return_indices=True)
    f, d = fa[ia], 10 * np.log10(a[ia] / b[ib])
    dec = {}
    for lo in 10.0 ** np.arange(math.floor(math.log10(band[0])), math.ceil(math.log10(band[1]))):
        s = (f >= lo) & (f < 10 * lo)
        if s.sum() >= 3:
            dec['%g-%g Hz' % (lo, 10 * lo)] = float(10 * np.log10(np.mean(10 ** (d[s] / 10))))
    return float(np.median(d)), dec, (f, d)


class Report:
    def __init__(self):
        self.rows = []

    def __call__(self, check, verdict, text):
        self.rows.append((check, verdict, text))
        print('  %-2s %-5s %s' % (check, verdict, text))

    def tree(self):
        return {'_attrs': {'%s_%d' % (c, i): '%s: %s' % (v, t) for i, (c, v, t) in enumerate(self.rows)}}


def wait_locked(lwa, api):
    t0 = time.time()
    while True:
        try:
            st = lwa.get_status()
            if st.locked:
                return st
        except api.exceptions.TimedOut:
            pass
        if time.time() - t0 > LOCK_TIMEOUT_S:
            raise RuntimeError('analyzer not locked after %.0f s (status: %s)' % (LOCK_TIMEOUT_S, st))
        time.sleep(0.2)


def get_datasets(lwa, api, n):
    """n NEW datasets that were taken while locked -> (list, seconds per get_dataset)."""
    out, dt = [], []
    while len(out) < n:
        t0 = time.time()
        try:
            d = lwa.get_dataset()
            ok = lwa.get_status().locked
        except api.exceptions.TimedOut:
            continue
        dt.append(time.time() - t0)
        if ok:
            out.append(d)
        else:
            print('    (dataset dropped: analyzer not locked)')
    return out, dt


def stack(ds, key):
    return np.vstack([np.asarray(getattr(d, key), float) for d in ds])


def main():
    stamp = _dt.datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
    os.makedirs(OUT_FOLDER, exist_ok=True)
    rep = Report()
    try:
        import lwa_api as api
    except ImportError:
        sys.exit('lwa_api is not installed:  py -3 -m pip install "<folder>\\lwa_api-0.2.1-cp310-abi3-win_amd64.whl"')
    print('lwa_api %s (%s)  |  %s' % (getattr(api, '__version__', '?'), os.path.dirname(api.__file__),
                                      'DEMO (simulated instrument)' if DEMO else 'REAL instrument'))

    # ---- A: connection -------------------------------------------------------
    if not DEMO and lu.IS_WINDOWS and lu.find_gui_processes():
        sys.exit('LWA_Control.exe is running: close it first - lwa_api opens the digitizer and analyzer itself '
                 '(only one program can).')
    devices = {} if DEMO else api.LWA.enumerate_devices()
    if DEMO:
        lwa = api.LWA.demo()
    else:
        print('  devices found: %s' % devices)
        an = ANALYZER_SN or (devices.get('analyzers') or [None])[0]
        dg = DIGITIZER_SN or (devices.get('digitizers') or [None])[0]
        if not an or not dg:
            sys.exit('no analyzer / digitizer found (%s) - USB connected, GUI closed, drivers installed?' % devices)
        lwa = api.LWA(an, dg)
    try:
        lwa.set_wavelength(WAVELENGTH_NM)
        lwa.set_resolution(RESOLUTION_HZ)
        lwa.set_averaging_mode(1)
        if CUTOFF:
            lwa.set_cutoff(CUTOFF)
        st = wait_locked(lwa, api)
        rep('A', 'PASS', '%r  -  %r' % (lwa, st))
        status = {'wavelength_nm': st.wavelength, 'optical_power': st.optical_power, 'cutoff': str(st.cutoff),
                  'locked': bool(st.locked)}

        # ---- B: speed, single shots ------------------------------------------
        get_datasets(lwa, api, 2)                                # settle after the settings
        t0 = time.time()
        singles, dts = get_datasets(lwa, api, N_SINGLE)
        t_singles = time.time() - t0
        rep('B', 'INFO', '%d single-shot datasets in %.1f s: %.3f s each (median get_dataset %.3f s); old GUI via '
            'lwa_utils ~0.45 s per capture' % (N_SINGLE, t_singles, t_singles / N_SINGLE, float(np.median(dts))))

        f = np.asarray(singles[0].fnd_axis, float)
        S = stack(singles, 'fnd') ** 2                             # Hz^2/Hz, one row per dataset
        df = float(np.median(np.diff(f)))
        rep('B', 'INFO', 'fnd: %d lines, %.6g Hz apart, %.6g - %.6g Hz, dtype %s'
            % (len(f), df, f[0], f[-1], np.asarray(singles[0].fnd).dtype))

        # ---- C: fnd = sqrt(periodogram(timeseries)) ---------------------------
        t = np.asarray(singles[0].timeseries_axis, float)
        x = np.asarray(singles[0].timeseries, float)
        fs = (len(t) - 1) / (t[-1] - t[0])
        fp, fndp = periodogram_fnd(x, fs)
        k = np.clip(np.round(f / (fp[1] - fp[0])).astype(int), 0, len(fp) - 1)
        same_grid = np.allclose(fp[k], f, rtol=1e-4, atol=1e-3 * df)
        sel = (f >= 10) & (f <= 1e7)
        rel = np.abs(np.sqrt(S[0][sel]) / fndp[k][sel] - 1)
        verdict = 'PASS' if same_grid and np.median(rel) < 1e-3 else 'FAIL'
        rep('C', verdict, 'timeseries %d samples at %.6g MS/s (%.4g ms): periodogram lines on the fnd grid: %s; '
            'fnd / sqrt(periodogram) - 1: median %.2g, max %.2g' % (len(x), fs / 1e6, 1e3 * len(x) / fs, same_grid,
                                                                   np.median(rel), np.max(rel)))

        # ---- D: effective linewidth ------------------------------------------
        eff_api = np.array([d.effective_lw for d in singles], float)
        eff_ours = np.array([lu.beta_separation_linewidth(f, s, f_min=10.0) for s in S])
        eff_hf = np.array([hf_effective_lw(f, np.sqrt(s)) for s in S])
        r1, r2 = np.max(np.abs(eff_ours / eff_api - 1)), np.max(np.abs(eff_hf / eff_api - 1))
        match = ('our beta_separation_linewidth (= the old GUI)' if r1 < 0.01 else
                 "HighFinesse's example formula (+ S(f0) f0 for the area below the first line: NOT what the old GUI "
                 "does, more with more 1/f noise)" if r2 < 0.01 else 'neither formula')
        rep('D', 'PASS' if min(r1, r2) < 0.01 else 'FAIL',
            'effective_lw (API) %.4g Hz (median of %d) = %s | max rel. diff: ours %.2g, HighFinesse example %.2g'
            % (np.median(eff_api), N_SINGLE, match, r1, r2))

        # ---- E: intrinsic linewidth ------------------------------------------
        int_api = np.array([d.intrinsic_lw for d in singles], float)
        int_mean = np.array([lu.intrinsic_linewidth(f, s, FLOOR_BAND) for s in S])
        int_mode = np.array([lu.intrinsic_mode_amplitude(f, s, FLOOR_BAND) for s in S])
        rep('E', 'INFO', 'intrinsic_lw (API) %.4g Hz | pi x mean floor %.4g Hz | Mode(stat)-like pi x mode(amplitude)^2 '
            '%.4g Hz (medians, %g-%g Hz)' % (np.median(int_api), np.median(int_mean), np.median(int_mode), *FLOOR_BAND))

        # ---- F: independence ---------------------------------------------------
        fl = (f >= FLOOR_BAND[0]) & (f <= FLOOR_BAND[1])
        cc = np.array([np.corrcoef(S[i][fl], S[i + 1][fl])[0, 1] for i in range(len(S) - 1)])
        ts = [d.timestamp for d in singles]
        lim = 5 / math.sqrt(fl.sum())
        rep('F', 'PASS' if np.max(np.abs(cc)) < max(lim, 0.02) and len(set(ts)) == len(ts) else 'FAIL',
            'correlation of consecutive floors: median %.3g, max |.| %.3g (independent: ~0, < %.2g); %d different '
            'timestamps of %d, %.3f s apart (median)'
            % (np.median(cc), np.max(np.abs(cc)), max(lim, 0.02), len(set(ts)), len(ts),
               np.median(np.diff([x.timestamp() for x in ts])) if len(ts) > 1 else float('nan')))

        # ---- G: averaging mode ---------------------------------------------------
        S_pow = S.mean(axis=0)
        tree_avg = None
        if AVG_MODE:
            lwa.set_averaging_mode(AVG_MODE)
            avg = []
            for _ in range(N_AVG):
                ds, _ = get_datasets(lwa, api, AVG_MODE)            # AVG_MODE new shots: the next one is independent
                avg.append(ds[-1])
            lwa.set_averaging_mode(1)
            S_avg = stack(avg, 'fnd') ** 2
            med, dec, _ = level_db(f, S_avg.mean(axis=0), f, S_pow)
            n = AVG_MODE
            expect = {'power average': 0.0,
                      'amplitude average': 10 * math.log10(math.pi / 4 + (1 - math.pi / 4) / n),
                      'dB average': 10 * n * math.log10(math.gamma(1 + 1.0 / n))}
            best = min(expect, key=lambda k_: abs(expect[k_] - med))
            fl_ratio = (S_avg[:, fl].std(axis=1) / S_avg[:, fl].mean(axis=1)).mean()
            rep('G', 'INFO', 'averaging mode %d vs power average of %d single shots: %+.2f dB (median of the bins %g-%g Hz)'
                ' -> closest: %s (expected %s); scatter of the floor %.3f (1/sqrt(%d) = %.3f)'
                % (n, N_SINGLE, med, *F_BAND, best.upper(), ', '.join('%s %+.2f dB' % kv for kv in expect.items()),
                   fl_ratio, n, 1 / math.sqrt(n)))
            tree_avg = {'_attrs': {'mode': n, 'level_vs_power_dB': med, 'closest': best, 'decades_dB': dec},
                        'fnd': stack(avg, 'fnd').astype(np.float32),
                        'effective_lw': np.array([d.effective_lw for d in avg]),
                        'intrinsic_lw': np.array([d.intrinsic_lw for d in avg])}

        # ---- H: level against the old GUI ------------------------------------------
        tree_ref = None
        if REFERENCE_H5 and not DEMO:
            if not os.path.isfile(REFERENCE_H5):
                rep('H', 'SKIP', '%s not found - run step 2 of the docstring first' % REFERENCE_H5)
            else:
                age = (time.time() - os.path.getmtime(REFERENCE_H5)) / 60
                ref = lu.read_h5(REFERENCE_H5)
                fr, Sr = np.asarray(ref['noise']['x'], float), np.asarray(ref['noise']['mean'], float)
                unit = str(ref['noise']['_attrs'].get('unit', ''))
                if 'Hz2' not in unit:
                    rep('H', 'FAIL', '%s is not an FN reference (unit %r): GUI in FN mode for step 2' % (REFERENCE_H5, unit))
                else:
                    med, dec, (fb, d) = level_db(f, S_pow, fr, Sr)
                    e_api, e_gui = lu.beta_separation_linewidth(f, S_pow, 10.0), lu.beta_separation_linewidth(fr, Sr, 10.0)
                    rep('H', 'PASS' if abs(med) < 0.2 else 'CHECK',
                        'API - old GUI (power averages, %d vs %d shots, reference %.0f min old%s): %+.2f dB median; %s | '
                        'effective linewidth of the averages: API %.4g Hz, GUI %.4g Hz'
                        % (N_SINGLE, int(ref['noise']['_attrs'].get('n_captures', 0)), age,
                           '  <-- OLD' if age > REFERENCE_MAX_AGE_MIN else '', med,
                           '  '.join('%s: %+.2f' % kv for kv in dec.items()), e_api, e_gui))
                    tree_ref = {'_attrs': {'file': os.path.abspath(REFERENCE_H5), 'age_min': age, 'median_dB': med,
                                           'decades_dB': dec, 'effective_api_Hz': e_api, 'effective_gui_Hz': e_gui},
                                'f_bins': fb, 'api_minus_gui_dB': d}
                    plot(stamp, f, S_pow, fr, Sr, fb, d)
        elif DEMO:
            rep('H', 'SKIP', 'demo mode (simulated data): no comparison with the old GUI')
    finally:
        lwa.close()

    tree = {'checks': rep.tree(),
            'single': {'_attrs': {'n': N_SINGLE, 'seconds_each': t_singles / N_SINGLE, 'unit_fnd': 'Hz/rtHz'},
                       'fnd_axis': f, 'fnd': np.sqrt(S).astype(np.float32),
                       'power_mean_Hz2_Hz': S_pow, 'get_dataset_s': np.array(dts),
                       'timestamp_unix_s': np.array([d.timestamp.timestamp() for d in singles]),
                       'effective_lw': eff_api, 'intrinsic_lw': int_api,
                       'fwhm_gaussian': np.array([d.fwhm_gaussian for d in singles]),
                       'fwhm_cauchy': np.array([d.fwhm_cauchy for d in singles]),
                       'sigma': np.array([d.sigma for d in singles]),
                       'timeseries': {'_attrs': {'unit': 'Hz', 'fs_Hz': fs},
                                      **{'ts%02d' % i: np.asarray(d.timeseries, np.float32)
                                         for i, d in enumerate(singles[:SAVE_TIMESERIES])}}},
            'averaged': tree_avg, 'reference_gui': tree_ref}
    path = os.path.join(OUT_FOLDER, 'lwa_api_check_%s%s.h5' % (stamp, '_demo' if DEMO else ''))
    lu.write_h5(path, tree, {'created': stamp, 'demo': DEMO, 'lwa_api_version': getattr(api, '__version__', '?'),
                             'devices': devices, 'status': status, 'resolution_Hz': RESOLUTION_HZ,
                             'wavelength_nm': WAVELENGTH_NM})
    print('\nSaved: %s' % path)
    bad = [r for r in rep.rows if r[1] == 'FAIL']
    print('RESULT: %s' % ('%d check(s) FAILED: %s' % (len(bad), ', '.join(r[0] for r in bad)) if bad else
                          'no check failed (see the INFO lines)'))


def plot(stamp, f, S_api, fr, S_gui, fb, d):
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
    except ImportError:
        return
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(8, 7), sharex=True, gridspec_kw={'height_ratios': [2, 1]})
    for x, s, lab in ((fr, S_gui, 'old GUI (lwa_utils probe, power average)'), (f, S_api, 'lwa_api (power average)')):
        m = (x > 0) & (x < 0.9999 * x.max())                      # without the last (Nyquist) line
        xb, sb = lu.log_bin(x[m], s[m], BINS_PER_DECADE)
        a1.loglog(xb, sb, label=lab)
    a1.set_ylabel('Frequency noise (Hz$^2$/Hz)')
    a1.legend()
    a1.set_title('lwa_api vs old GUI  %s' % stamp, loc='left')
    a2.semilogx(fb, d, 'o-', ms=3)
    a2.axhline(0, color='k', lw=0.8)
    a2.set_ylabel('API - GUI (dB)')
    a2.set_xlabel('Frequency (Hz)')
    for a in (a1, a2):
        a.grid(True, which='both', alpha=0.3)
    fig.tight_layout()
    p = os.path.join(OUT_FOLDER, 'lwa_api_check_%s.png' % stamp)
    fig.savefig(p, dpi=120)
    print('Saved: %s' % p)


if __name__ == '__main__':
    main()
