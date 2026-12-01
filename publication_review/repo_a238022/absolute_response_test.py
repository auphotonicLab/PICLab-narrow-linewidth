#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Absolute response test: the detector + ESA chain AC/DC error vs frequency, from the modulator's own harmonics
=============================================================================================================
At quadrature the modulator gives  P(t) = P0 [1 + v sin(beta sin wt + d)]:
    fundamental ~ 2 v cos(d) J1(beta)      2nd harmonic ~ 2 v sin(d) J2(beta)      3rd ~ 2 v cos(d) J3(beta)
H3 / H1 = J3 / J1 depends on beta only, so a hard drive gives the TRUE modulation depth at every tone,
    m = 2 v cos(d) J1(beta) / (1 + v sin(d) J0(beta)),
without V_pi, the drive voltage, the modulator's frequency response or another detector. The detector's tone in dBc
(ESA chain, all corrections) minus 20 log10(m / sqrt 2) = its absolute error at that frequency.
    v  visibility (extinction ratio), from a bias sweep with the same detector (Keithley)
    d  bias error: the bias is set to the H2 null (quadrature) right before every tone; the remaining |d| comes from H2,
       its unknown sign gives a +- range
    3f H3 / H1 is measured through the detector, so a response change between f and 3f leaks into beta: corrected with
       the measured response at 3f (iterated; above the highest tone the response is held constant)

Steps (each asks before re-cabling):
    1. generator check   SDG -> EF500 -> ESA at every tone: drive amplitude and the SDG's own harmonics. Its H3 is
                         turned into an uncertainty per tone (it adds to the optical H3). REUSE_GENERATOR_CHECK = True
                         reuses the one of the earlier run in GENERATOR_CHECK_FROM (_absolute.h5), without the cable swap
                         (default False: measured in every run)
    2. bias sweep        modulator characterization, SDG off: visibility, V_pi (DC), coarse quadrature
    3. per tone          H2 null (exact quadrature), then H1, H2, H3 at the hard drive
                         first tone also: 10 dB more ESA attenuation (ESA distortion) and the small drive (linearity)
Tones: TONES_HZ between MIN_TONE_HZ and MAX_TONE_HZ (None = the lowest frequency / a third of the highest frequency of the
bias tee characterization, so f, 2f and 3f are all calibrated: 3.3 MHz for a 10 MHz characterization, 10 MHz for 30 MHz).
100 Hz - 10 MHz needs a bias tee characterized from 100 Hz (LOW_SWEEP) to 30 MHz; tones the tee was not measured for are skipped.
Tones are multiples of 100 Hz: the Keithley (1 PLC = 20 ms) then averages whole periods of the tone on the DC port.
Below SCALE_BELOW_HZ the neighbouring harmonics are less than 6 kHz apart, so the ESA span, RBW, tone window and noise
window shrink in proportion (RBW not below MIN_RBW_HZ): a 100 Hz tone is measured in a ~33 Hz span with a 1 Hz RBW.
The bias tee loss is taken at the detector's DC level (TEE_LOSS_AT_DC_LEVEL; it depends on the level below ~1 kHz).
Output (Characterization/Detector_AM_response/<label>/): _response.csv (the table for DETECTORS[...]['response_cal']), _absolute.h5, _plot.png,
_log.txt. Run with  py -3 absolute_response_test.py
"""

import os
import copy
import csv
import json
import math
import time
from datetime import datetime

import numpy as np
import h5py
import matplotlib.pyplot as plt

import rin_comparison_test as cmp
import rin_measurement as rm
import rin_utils as rin

bt, pic = rin.bt, cmp.pic

# =============================================================================
# Settings
# =============================================================================
TONES_HZ = [500, 700, 1e3, 2e3, 3e3, 5e3,                        # multiples of 100 Hz (see the docstring); the ones below the
            10.2e3, 20.4e3, 30.6e3, 49e3, 70.4e3, 107.2e3, 204.2e3, 295.1e3,    # lowest calibrated frequency of the bias tee are skipped
            489.8e3, 707.9e3, 1.0233e6, 1.4791e6, 2.0417e6,
            2.9512e6, 4.8978e6, 8.1283e6, 9.9e6, 12.6e6, 15.8e6, 20e6, 24.8e6, 29.7e6]   # tones above MAX_TONE_HZ are skipped (9.9 MHz: 3f = 29.7 MHz)

TONE_LIMITS_HZ = (100.0, 30e6)     # only a check: build_cfg() refuses a TONES_HZ entry outside it or not a multiple of 100 Hz
MIN_TONE_HZ = None                 # None = lowest bias tee calibration frequency
MAX_TONE_HZ = None                 # None = highest bias tee calibration frequency / 3, and not above the detector's bandwidth_hz / 3
                                   # (DETECTORS in rin_measurement.py; asked at the start when it is None there)
REQUIRE_3F_MEASURED = True         # use = 0 for tones whose 3f is above the highest tone (the response there is held flat)
BETA_FROM_GENERATOR = False        # True: beta of those tones = k * (SDG amplitude of the generator check) instead of from H3, with
                                   # k = beta / amplitude of the BETA_SCALE_TONES highest tones that have 3f measured. Assumes the
                                   # modulator's beta per volt is flat in frequency: only after a wide-band detector showed it is
BETA_SCALE_TONES = 5               # (at least 3 reference tones with H3 SNR >= 20 dB are needed, else H3 is used)

# --- ESA window per tone: rin_comparison_test.py's TONE_SPAN_HZ / TONE_RBW_HZ / TONE_HALF_WIDTH_HZ / ESA_NOISE_HZ hold from
# SCALE_BELOW_HZ up (the neighbouring harmonics are then more than 6 kHz away); below, they scale with f / SCALE_BELOW_HZ ---
SCALE_BELOW_HZ = 6e3
MIN_RBW_HZ = 1.0                   # the smallest RBW used (the ESA needs minutes per sweep below this)
TEE_LOSS_AT_DC_LEVEL = True        # bias tee loss at the detector's DC level, not the mean over the characterized levels

# --- instruments: own SDG channel and Keithley. DO NOT run it while bias_tee_characterization.py (SDG CH1, 2450) runs:
# a second connection to the SDG mixes up the replies of the two (2026-10-30, stage 3-B timed out when a read-only monitor
# polled CH2; its CH2 query received the reply to the characterization's C1:OUTP? query). Run it afterwards. ---
AFG_CH = 1                         # SDG6022X channel driving the modulator
KEITHLEY = '2450'                  # DC monitor on the bias tee DC port: '2401' (RS-232) or '2450' (LAN, rin_measurement.py)
KEITHLEY_2401_PORT = ''            # '' = KEITHLEY_ADDRESSES in rin_measurement.py (one place for the COM port); 'COM3' overrides it
KEITHLEY_2401_BAUD = None          # None = KEITHLEY_ADDRESSES (as set on the 2401: MENU -> COMMUNICATION -> RS-232)
HARMONIC_DRIVE_VPP = 3.0           # hard drive; beta ~ 0.3 at 1.2 Vpp (H3 48 dB below H1), ~0.75 at 3 Vpp, ~1 at 4 Vpp (beta ~ drive)
REUSE_GENERATOR_CHECK = False      # False (normal): every run measures the generator check (SDG -> EF500 -> ESA, with the cable swap).
                                   # True: the generator data (SDG amplitude, H2, H3 per tone) of the run in GENERATOR_CHECK_FROM are reused
                                   # and the check and the cable swap are skipped, e.g. after a stopped run. The data do not depend on the
                                   # detector or the light (4 runs on 2026-11-03/04 agree to 0.03 dB in amplitude), but on the tones,
                                   # HARMONIC_DRIVE_VPP, the ESA windows and the cabling: refused if a tone or the drive differs
GENERATOR_CHECK_FROM = (r'C:\Users\Group Login\Documents\Jeppe_Surrow\Characterization\Detector_AM_response'
                        r'\absolute_AM_response_HP11982A_full_bw\2026-11-04_11-46-33_absolute.h5')   # *_absolute.h5 of an earlier run
SMALL_DRIVE_VPP = cmp.DRIVE_VPP    # the normal AM drive, linearity check at the first tone
MODULATOR_MAX_DRIVE_VPP = 4.0      # refuse more than this (4 Vpp into 50 ohm = 16 dBm; modulator maximum RF input 28 dBm)
CHECKS_AT_EVERY_TONE = False       # attenuation and small-drive checks at every tone (True) or the first one only
MAX_BIAS_V = 12.0                  # bias limit for this script (replaces MAX_DC_VOLT); modulator data sheet: 20 V
BIAS_SWEEP_V = (0.0, 10.0, 0.05)   # start, stop, step [V]; must reach a maximum and a minimum
QUADRATURE = 'lowest'              # 'lowest' bias quadrature, or 'nearest' to V_QUAD
BIAS_SETTLE_S = 0.1
BIAS_START_SETTLE_S = 3.0          # minimum wait at the first bias point of every sweep (also after lowering the light)
START_STABLE_PCT = 0.3             # ... then wait until the last 4 readings agree within this [%] of the level
START_STABLE_MAX_S = 30.0          # give up waiting (with a warning) after this long
POST_SWEEP_SETTLE_S = 15.0
QUAD_SCAN_HALF_V = 0.3             # H2-null scan: +- this around the last quadrature
QUAD_SCAN_POINTS = 7
QUAD_SETTLE_S = 0.5
HARMONIC_REF_LEVEL_DBM = 10.0      # ESA reference level for the optical tones (raise it if the tone gets within 3 dB of it)
GENERATOR_REF_MARGIN_DB = 3.5      # generator check: reference level = SDG tone power (Vpp into 50 ohm) + this, rounded up
ATTEN_CHECK_DB = 10.0
MAX_DETECTOR_FRACTION = 0.5        # bias sweep maximum below this fraction of the detector's linear range
HARD_DETECTOR_FRACTION = 0.9       # the sweep runs on past MAX_DETECTOR_FRACTION to find the true maximum and stops only here
                                   # (set equal to MAX_DETECTOR_FRACTION to stop at the first excess, as before)
DC_CHECK_WARN = 0.05
DC_MISMATCH_MAX = 0.02             # the DC levels read during the H1, H2 and H3 spans of a tone must agree within this fraction
                                   # (a 2 % error in the level is 0.17 dB in H1); normal scatter is 0.2 %, the glitches seen were 8 %
DC_TONE_RETRIES = 4                # if not, the whole tone (H2 null + harmonics) is measured again, at most this many times;
                                   # then the least bad attempt is kept and the tone is marked use = 0
MAX_USE_UNC_DB = 0.5               # tones with a larger uncertainty are marked use = 0 in the response table
LIVE_PLOT = True
LIVE_PLOT_INTERVAL_S = 2.0
SAVE_FOLDER = cmp.SAVE_FOLDER
DEFAULT_SAVE_LABEL = 'absolute_AM_response'


# =============================================================================
# Model
# =============================================================================
def jn(n, x):
    """Bessel J_n(x), series (x < 4 here)."""
    return sum((-1) ** k * (x / 2.0) ** (2 * k + n) / (math.factorial(k) * math.factorial(k + n)) for k in range(30))


def beta_from_ratio(r31):
    """beta from the amplitude ratio H3 / H1 = J3 / J1 (monotonic for beta < 2.5)."""
    lo, hi = 1e-4, 2.5
    if not 0 < r31 < jn(3, hi) / jn(1, hi):
        raise ValueError('H3 / H1 = %.3g is outside the usable range' % r31)
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if jn(3, mid) / jn(1, mid) < r31 else (lo, mid)
    return 0.5 * (lo + hi)


def modulation_depth(beta, v, d):
    """Fundamental amplitude / DC level."""
    return 2 * v * math.cos(d) * jn(1, beta) / (1 + v * math.sin(d) * jn(0, beta))


def bias_error(db1, db2, snr2, beta):
    """|d| from H2 / H1 in dB (0 when H2 is in the noise)."""
    if not (np.isfinite(db2) and snr2 > 6):
        return 0.0
    return math.atan(10 ** ((db2 - db1) / 20) * jn(1, beta) / jn(2, beta))


def expected_range(beta, visibility, d):
    """H1 in dBc for +|d| and -|d| -> (central, half range)."""
    e = [20 * math.log10(modulation_depth(beta, visibility, s * d) / math.sqrt(2)) for s in (1, -1)]
    return 0.5 * (e[0] + e[1]), 0.5 * abs(e[0] - e[1])


def response_at(f_tones, resp, f):
    """Response interpolated in log f; held constant outside the measured tones."""
    return float(np.interp(np.log10(f), np.log10(f_tones), resp))


def scaled_beta(beta, vpk, beyond, snr3):
    """BETA_FROM_GENERATOR: k = beta / SDG amplitude [rad/V], the median over the BETA_SCALE_TONES highest tones whose 3f is
    measured (H3 SNR >= 20 dB) -> (k, scatter of k in dB); (None, 0) when off or fewer than 3 such tones."""
    if not (BETA_FROM_GENERATOR and beyond.any()):
        return None, 0.0
    ref = [i for i in range(len(beta)) if not beyond[i] and np.isfinite(beta[i]) and np.isfinite(vpk[i]) and vpk[i] > 0
           and snr3[i] >= 20][-BETA_SCALE_TONES:]
    if len(ref) < 3:
        return None, 0.0
    k = np.array([beta[i] / vpk[i] for i in ref])
    k0 = float(np.median(k))
    return k0, float(np.std(20 * np.log10(k / k0)))


def analyse_all(tones, visibility, n_iter=20):
    """tones: list of dicts (f, db1, db2, db3, snr2, snr3, gen_h3_dbc, gen_vpk_V) -> per-tone results with the 3f correction.
    With BETA_FROM_GENERATOR the tones whose 3f is above the highest tone take beta from the SDG amplitude, not from H3."""
    f = np.array([t['f'] for t in tones])
    vpk = np.array([t.get('gen_vpk_V', np.nan) for t in tones], float)
    snr3 = [t['snr3'] for t in tones]
    beyond = 3 * f > f.max() * 1.0001
    resp = np.zeros(len(tones))
    for it in range(n_iter):
        c3 = [response_at(f, resp, 3 * t['f']) - resp[i] for i, t in enumerate(tones)]   # detector response at 3f vs f
        r31_db = [t['db3'] - t['db1'] - c3[i] for i, t in enumerate(tones)]
        beta_h3 = []
        for i, r in enumerate(r31_db):
            try:
                beta_h3.append(beta_from_ratio(10 ** (r / 20)))
            except ValueError:                                       # H3 unusable: only tolerated where the SDG amplitude replaces it
                if not (BETA_FROM_GENERATOR and beyond[i]):
                    raise
                beta_h3.append(np.nan)
        k, k_scatter_db = scaled_beta(beta_h3, vpk, beyond, snr3)
        out = []
        for i, t in enumerate(tones):
            from_gen = k is not None and bool(beyond[i]) and bool(np.isfinite(vpk[i]))
            beta = k * vpk[i] if from_gen else beta_h3[i]
            c2 = response_at(f, resp, 2 * t['f']) - resp[i]
            d = bias_error(t['db1'], t['db2'] - c2, t['snr2'], beta)
            exp, unc_bias = expected_range(beta, visibility, d)
            r_gen = 10 ** ((t['gen_h3_dbc'] - r31_db[i]) / 20) if np.isfinite(t['gen_h3_dbc']) else 0.0
            unc_gen = 0.0 if from_gen else 20 * math.log10(1 + r_gen / 2)    # generator H3 adds to the optical H3
            unc_snr = 0.0 if from_gen else 20 * math.log10(1 + 10 ** (-t['snr3'] / 20) / 2)
            unc_scale = k_scatter_db if from_gen else 0.0            # spread of beta / amplitude of the reference tones
            out.append({'frequency_Hz': t['f'], 'detector_error_dB': t['db1'] - exp,
                        'raw_error_dB': np.nan, 'c3_dB': c3[i], 'beta': beta, 'bias_error_deg': math.degrees(d),
                        'unc_bias_dB': unc_bias, 'unc_generator_dB': unc_gen, 'unc_snr_dB': unc_snr,
                        'unc_scale_dB': unc_scale,
                        'uncertainty_dB': math.sqrt(unc_bias ** 2 + unc_gen ** 2 + unc_snr ** 2 + unc_scale ** 2),
                        'h1_dbc': t['db1'], 'h2_dbc': t['db2'], 'h3_dbc': t['db3'], 'h3_rel_dB': t['db3'] - t['db1'],
                        'h3_snr_dB': t['snr3'], 'generator_h3_dBc': t['gen_h3_dbc'],
                        'gen_vpk_V': float(vpk[i]), 'beta_per_V': float(beta / vpk[i]) if np.isfinite(vpk[i]) else np.nan,
                        'beta_from_generator': int(from_gen),
                        'h1_expected_dbc': exp, '3f_beyond_tones': bool(beyond[i]), 'dc_bad': bool(t.get('dc_bad', False))})
            if it == 0:
                out[-1]['raw'] = out[-1]['detector_error_dB']
        if it == 0:
            raw = [o['raw'] for o in out]
        new = np.array([o['detector_error_dB'] for o in out])
        done = np.max(np.abs(new - resp)) < 0.002
        resp = new
        if done:
            break
    for o, r0 in zip(out, raw):
        o['raw_error_dB'] = r0
        o.pop('raw', None)
        o['use'] = int(o['uncertainty_dB'] <= MAX_USE_UNC_DB and not o['dc_bad'] and
                       not (REQUIRE_3F_MEASURED and o['3f_beyond_tones'] and not o['beta_from_generator']))
    return out


def fit_bias_sweep(vb, p):
    """P(V) = A + C sin(pi V / Vpi) + D cos(pi V / Vpi), least squares over Vpi (only for V_pi)."""
    best = None
    for vpi in np.arange(0.5, 15.0, 0.005):
        x = np.pi * vb / vpi
        M = np.column_stack([np.ones_like(vb), np.sin(x), np.cos(x)])
        coef = np.linalg.lstsq(M, p, rcond=None)[0]
        r = float(np.sum((M @ coef - p) ** 2))
        if best is None or r < best[0]:
            best = (r, vpi, coef)
    r, vpi, (a, c, dd) = best
    return {'vpi': vpi, 'fit_rms_rel': math.sqrt(r / len(p)) / a}


# =============================================================================
# Live plot
# =============================================================================
class LivePlot:
    """Bias sweep | H2 searches | response vs frequency, redrawn every LIVE_PLOT_INTERVAL_S."""

    def __init__(self):
        plt.ion()
        self.fig, (self.a1, self.a2, self.a3) = plt.subplots(1, 3, figsize=(15, 4))
        self.sweep, = self.a1.plot([], [], '.-', ms=3)
        self.resp, = self.a3.semilogx([], [], 'o-', ms=4, label='as measured (no 3f correction)')
        self.a1.set_xlabel('bias [V]'); self.a1.set_ylabel('detector V - dark [V]'); self.a1.set_title('bias sweep')
        self.a2.set_xlabel('bias [V]'); self.a2.set_ylabel('H2 [dBm]'); self.a2.set_title('H2 null per tone')
        self.a3.set_xlabel('tone [Hz]'); self.a3.set_ylabel('detector error [dB]'); self.a3.set_title('absolute response')
        for a in (self.a1, self.a2, self.a3):
            a.grid(alpha=0.3, which='both')
        self.last = 0.0
        plt.show(block=False)
        plt.pause(0.1)

    def _draw(self, force):
        if force or time.time() - self.last >= LIVE_PLOT_INTERVAL_S:
            self.last = time.time()
            for a in (self.a1, self.a2, self.a3):
                a.relim(); a.autoscale_view()
            self.fig.canvas.draw_idle()
            plt.pause(0.001)

    def sweep_point(self, vb, vd, force=False):
        self.sweep.set_data(vb, vd)
        self._draw(force)

    def sweep_result(self, fit, vb_max, vb_min, vmax, vmin):
        self.a1.axhline(fit['mid_level_V'], color='0.5', ls=':', lw=1)
        self.a1.plot([vb_max, vb_min], [vmax, vmin], 'kv', ms=6)
        self.a1.axvline(fit['v_quad_coarse'], color='tab:orange', ls='--', lw=1, label='coarse quadrature')
        self.a1.legend(fontsize=8)
        self._draw(True)

    def scan(self, bs, p2_w, bq):
        line, = self.a2.plot(bs, 10 * np.log10(np.maximum(p2_w, 1e-20) * 1e3), '.-', ms=3, lw=0.8)
        self.a2.axvline(bq, color=line.get_color(), ls='--', lw=0.6)
        self._draw(True)

    def response_point(self, f, err):
        self.resp.set_data(f, err)
        self._draw(True)

    def response_final(self, res):
        f = [r['frequency_Hz'] for r in res]
        self.a3.errorbar(f, [r['detector_error_dB'] for r in res], yerr=[r['uncertainty_dB'] for r in res],
                         fmt='s-', ms=4, capsize=3, label='with 3f correction (+- uncertainty)')
        self.a3.axhline(0, color='k', lw=0.5)
        self.a3.legend(fontsize=8)
        self._draw(True)

    def save(self, path):
        self.fig.tight_layout()
        self.fig.savefig(path, dpi=120)


LIVE = None
TIMING_SHOWN = set()
LOSS_LEVEL = {'v': None}               # DC level of the last span (V); the bias tee loss function reads it
DETECTOR_BW = {'hz': None}             # bandwidth of the chosen detector (None = no limit), set by build_cfg()


# =============================================================================
# Per-tone ESA window, bias tee loss at the DC level
# =============================================================================
def _rbw_step(x):
    """Nearest value (log scale) of the ESA's 1-2-3-5 RBW sequence."""
    steps = [m * 10.0 ** e for e in range(-1, 8) for m in (1, 2, 3, 5)]
    return min(steps, key=lambda s: abs(math.log10(s / x)))


def tone_cfg(cfg, f0):
    """cfg with the ESA span, RBW, points, tone window and noise window for the tone f0 (and its harmonics 2 f0, 3 f0).
    From SCALE_BELOW_HZ up they are the rin_comparison_test.py values; below they shrink with f0 / SCALE_BELOW_HZ, as the
    neighbouring lines (the other harmonics, 0 Hz) are only f0 away. The RBW is a step of the ESA's 1-2-3-5 sequence, at
    least MIN_RBW_HZ; the tone window is at least 3 RBW wide, the noise window starts 2 RBW outside it."""
    s = min(1.0, f0 / SCALE_BELOW_HZ)
    c = copy.copy(cfg)
    c.TONE_RBW_HZ = max(_rbw_step(cfg.TONE_RBW_HZ * s), MIN_RBW_HZ) if s < 1 else cfg.TONE_RBW_HZ
    c.TONE_SPAN_HZ = cfg.TONE_SPAN_HZ * s
    c.TONE_HALF_WIDTH_HZ = max(cfg.TONE_HALF_WIDTH_HZ * s, 3 * c.TONE_RBW_HZ) if s < 1 else cfg.TONE_HALF_WIDTH_HZ
    lo = max(cfg.ESA_NOISE_HZ[0] * s, c.TONE_HALF_WIDTH_HZ + 2 * c.TONE_RBW_HZ) if s < 1 else cfg.ESA_NOISE_HZ[0]
    c.ESA_NOISE_HZ = (lo, cfg.ESA_NOISE_HZ[1] * s)
    c.TONE_POINTS = max(101, int(math.ceil(10 * c.TONE_SPAN_HZ / c.TONE_RBW_HZ)) + 1) if s < 1 else cfg.TONE_POINTS
    if not c.ESA_NOISE_HZ[0] < c.ESA_NOISE_HZ[1] <= 0.5 * c.TONE_SPAN_HZ * 1.0001:
        raise ValueError('%s: no room for the noise window (%.1f ... %.1f Hz in a %.1f Hz span at RBW %g Hz) - raise MIN_TONE_HZ '
                         'or lower MIN_RBW_HZ' % (rin._hz(f0), *c.ESA_NOISE_HZ, c.TONE_SPAN_HZ, c.TONE_RBW_HZ))
    return c


def use_level_loss(ch):
    """Bias tee loss at the detector's DC level (LOSS_LEVEL['v'], set by every span) instead of the mean over the
    characterized levels. The test has no response_cal, so ch.cal['loss_fn'] is only the bias tee + DC block."""
    path = ch.cal.get('stage2_file')
    if not (TEE_LOSS_AT_DC_LEVEL and path):
        print('Bias tee loss: %s' % ch.cal['loss_text'])
        return
    try:
        fn, levels, text = rin.ac_path_loss_by_level(path)
    except ValueError as e:
        print('Bias tee loss at the DC level not possible (%s) - the mean over the levels is used.' % e)
        return
    LOSS_LEVEL['v'] = float(np.mean(levels))
    ch.cal['loss_fn'] = lambda f: fn(np.asarray(f, float), LOSS_LEVEL['v'])
    ch.cal['loss_text'] = text
    print('Bias tee loss: %s' % text)


# =============================================================================
# Instruments
# =============================================================================
def detector_bandwidth(det):
    """DETECTORS[det]['bandwidth_hz'] -> Hz, or None for no limit. Asked (blank = no limit) when the entry has None."""
    bw = rm.DETECTORS[det].get('bandwidth_hz')
    while bw is None:
        ans = bt.prompt('Bandwidth of %s in Hz (e.g. 25e6; blank = no limit; better: set bandwidth_hz in DETECTORS): ' % det).strip()
        try:
            bw = float(ans) if ans else 0.0
        except ValueError:
            print('  not a number: %r' % ans)
    return float(bw) if bw > 0 else None


def build_cfg():
    det, tee = rm.choose_setup(rm.DETECTORS, rm.BIAS_TEES, 'ask', rm.BIAS_TEE, 'Absolute response test')
    if det is None:
        raise SystemExit('A detector from DETECTORS is needed for this test.')
    DETECTOR_BW['hz'] = detector_bandwidth(det)
    cmp.ESA_DETECTOR = det
    cmp.AFG_CH = AFG_CH
    cmp.KEITHLEY, cmp.KEITHLEY_2401_PORT, cmp.KEITHLEY_2401_BAUD = KEITHLEY, KEITHLEY_2401_PORT, KEITHLEY_2401_BAUD
    cmp.BIAS_TEE = tee
    cmp.BIAS_TEE_CAL = rm.bias_tee_path(rm.BIAS_TEES, tee) if tee else rm.BIAS_TEE_CAL
    cmp.TONES_HZ = list(TONES_HZ)
    cmp.TONE_LIMITS_HZ = tuple(TONE_LIMITS_HZ)
    cmp.CHECK_TONE_PLACEMENT = False                   # log bins / HighFinesse lines do not matter here
    cmp.COMPARE_HIGHFINESSE = False
    cmp.FULL_SPAN_RIN = False
    cmp.SCOPE_ENABLE = False
    cmp.SAVE_FOLDER = SAVE_FOLDER
    cmp.SCREENSHOT_TONES_HZ = []
    cfg = cmp.build_cfg()
    cfg.CHANNELS[0]['response_cal'] = ''               # this test measures the response: never correct with an old one
    if HARMONIC_DRIVE_VPP > MODULATOR_MAX_DRIVE_VPP:
        raise ValueError('HARMONIC_DRIVE_VPP %g V > MODULATOR_MAX_DRIVE_VPP %g V' % (HARMONIC_DRIVE_VPP, MODULATOR_MAX_DRIVE_VPP))
    cfg.MAX_DC_VOLT = MAX_BIAS_V
    if BIAS_SWEEP_V[1] > MAX_BIAS_V:
        raise ValueError('BIAS_SWEEP_V goes above MAX_BIAS_V = %g V' % MAX_BIAS_V)
    return cfg, det


def usable_tones(ch, cfg):
    """TONES_HZ with f ... 3f inside the bias tee characterization (or between MIN_TONE_HZ and MAX_TONE_HZ)."""
    f_cal = rin.load_tee_loss_h5(ch.cal['stage2_file'])[0] if ch.cal.get('stage2_file') else None
    fmax, fmin = MAX_TONE_HZ, MIN_TONE_HZ
    if fmax is None:
        fmax = float(np.max(f_cal)) / 3.0 if f_cal is not None else 10e6 / 3.0
        if DETECTOR_BW['hz']:
            fmax = min(fmax, DETECTOR_BW['hz'] / 3.0)       # 3f of the top tone stays inside the detector bandwidth
    if fmin is None:
        fmin = float(np.min(f_cal)) if f_cal is not None else 1e3
    esa_min = ch.esa.min_freq_hz
    ok = lambda f: fmin * 0.9999 <= f <= fmax * 1.0001
    tones = [f for f in TONES_HZ if ok(f)]
    skipped = [f for f in TONES_HZ if not ok(f)]
    if not tones:
        raise SystemExit('No tone between %s and %s (bias tee characterization and MIN_TONE_HZ / MAX_TONE_HZ).'
                         % (rin._hz(fmin), rin._hz(fmax)))
    low = [f for f in tones if f - 0.5 * tone_cfg(cfg, f).TONE_SPAN_HZ < esa_min]
    if low:
        raise SystemExit('The ESA span of %s reaches below the ESA minimum %s - raise MIN_RBW_HZ / remove the tone.'
                         % (', '.join(rin._hz(f) for f in low), rin._hz(esa_min)))
    print('Tones %s ... %s (f, 2f and 3f inside the bias tee characterization%s): %s%s'
          % (rin._hz(fmin), rin._hz(fmax),
             (', 3f not above the detector bandwidth %s' % rin._hz(DETECTOR_BW['hz'])) if DETECTOR_BW['hz'] else '',
             ', '.join(rin._hz(f) for f in tones),
             ('\n  skipped: %s' % ', '.join(rin._hz(f) for f in skipped)) if skipped else ''))
    return tones, fmax


def set_drive(mod, cfg, vpp, f):
    mod.afg.instr.write('C%d:BSWV FRQ,%.6f,AMP,%g' % (cfg.AFG_CH, f, vpp))
    time.sleep(cfg.SETTLE_S)
    reply = mod.afg.instr.query('C%d:BSWV?' % cfg.AFG_CH)
    amp = float(reply.split('AMP,')[1].split('V')[0])
    if not np.isclose(amp, vpp, rtol=0.02):
        raise RuntimeError('SDG amplitude reads %g V, wanted %g V (%s)' % (amp, vpp, reply.strip()))


def rewire(R, msg):
    """ESA AC-coupled while re-cabling, then DC-coupled after 'yes' (the EF500 stays on the ESA input)."""
    ch = R.channels[0]
    ch.esa.set_coupling('AC')
    bt.ask(msg + '\nDo NOT take the EF500 off the ESA input.')
    rin.confirm('is the EF500 DC block connected directly at the ESA input?\nThe ESA input is switched back to DC coupling.')
    ch.esa.set_coupling('DC')


def esa_span(R, cfg, f0, read_dc=True):
    ch = R.channels[0]
    rb = ch.esa.configure(f0 - cfg.TONE_SPAN_HZ / 2, f0 + cfg.TONE_SPAN_HZ / 2, cfg.TONE_RBW_HZ,
                          10 * cfg.TONE_RBW_HZ, cfg.TONE_POINTS, cfg.TONE_AVERAGES)
    s = dict(rb)
    if abs(s['rbw_hz'] - cfg.TONE_RBW_HZ) > 0.05 * cfg.TONE_RBW_HZ:
        bt.warn('ESA RBW is %g Hz, wanted %g Hz at %s' % (s['rbw_hz'], cfg.TONE_RBW_HZ, rin._hz(f0)))
    est = s['sweep_time_s'] * cfg.TONE_AVERAGES
    if est > 30 and round(cfg.TONE_RBW_HZ, 3) not in TIMING_SHOWN:
        TIMING_SHOWN.add(round(cfg.TONE_RBW_HZ, 3))
        print('  ESA: RBW %g Hz, %d sweeps of %.1f s = about %.0f s per span'
              % (cfg.TONE_RBW_HZ, cfg.TONE_AVERAGES, s['sweep_time_s'], est))
    v_before = ch.dc.read()[0] if read_dc else np.nan
    s['dbm'] = ch.esa.acquire()
    s['v_dc'] = 0.5 * (v_before + ch.dc.read()[0]) if read_dc else np.nan    # sweeps take minutes at low tones: both ends
    if read_dc:
        LOSS_LEVEL['v'] = s['v_dc']                                          # the bias tee loss is taken at this DC level
    s['overload'] = ch.esa.overload()
    s['f'] = np.linspace(s['start_hz'], s['stop_hz'], len(s['dbm']))
    s['attenuation_db'] = float(ch.esa.instr.query('INP:ATT?'))
    return s


def tone_power_w(cfg, s, f0):
    """Integrated tone power at the ESA input (W, noise next to it subtracted), peak / noise."""
    f, p = s['f'], 1e-3 * 10 ** (np.asarray(s['dbm'], float) / 10)
    d = np.abs(f - f0)
    near, side = d <= cfg.TONE_HALF_WIDTH_HZ, (d >= cfg.ESA_NOISE_HZ[0]) & (d <= cfg.ESA_NOISE_HZ[1])
    noise = float(np.mean(p[side]))
    return float(np.sum(p[near] - noise) * np.median(np.diff(f)) / (1.065 * s['rbw_hz'])), float(p[near].max() / noise)


# =============================================================================
# Steps
# =============================================================================
def generator_ref_level():
    """ESA reference level for the generator check: the SDG tone (sine of HARMONIC_DRIVE_VPP into 50 ohm) straight into
    the ESA is much stronger than the optical tones, so HARMONIC_REF_LEVEL_DBM may be too low."""
    p_dbm = 10 * math.log10(HARMONIC_DRIVE_VPP ** 2 / (8 * 50.0) / 1e-3)
    return max(HARMONIC_REF_LEVEL_DBM, float(math.ceil(p_dbm + GENERATOR_REF_MARGIN_DB))), p_dbm


def load_generator_check(path, tones):
    """The generator check of an earlier run (its _absolute.h5) for the tones of this run, in the format of
    generator_check(). Refused if HARMONIC_DRIVE_VPP differs or a tone is missing; warns if a setting that shapes the check
    (see the tuple below) differs. The ESA windows (rin_comparison_test.py) are not stored: unchanged is assumed."""
    with h5py.File(path, 'r') as h:
        drive = float(h.attrs['harmonic_drive_Vpp'])
        old = json.loads(str(h.attrs.get('settings_json', '{}')))
        fr = np.asarray(h['generator/frequency_Hz'], float)
        cols = {k: np.asarray(h['generator/' + k], float) for k in ('v_pk_V', 'h2_dbc', 'h3_dbc')}
        src = '%s, %s, detector %s' % (os.path.basename(path), h.attrs.get('created', '?'), h.attrs.get('detector', '?'))
    if not math.isclose(drive, HARMONIC_DRIVE_VPP, rel_tol=1e-9):
        raise ValueError('GENERATOR_CHECK_FROM: that run used %g Vpp, HARMONIC_DRIVE_VPP is %g Vpp' % (drive, HARMONIC_DRIVE_VPP))
    gen, missing = {}, []
    for f in tones:
        i = np.flatnonzero(np.isclose(fr, f, rtol=1e-9, atol=1e-6))
        if i.size:
            gen[f] = {k: float(v[i[0]]) for k, v in cols.items()}
        else:
            missing.append(f)
    if missing:
        raise ValueError('GENERATOR_CHECK_FROM: no generator data for %s in that file (it has %d tones: %s ... %s)'
                         % (', '.join(rin._hz(f) for f in missing), fr.size, rin._hz(fr.min()), rin._hz(fr.max())))
    for k in ('AFG_CH', 'SCALE_BELOW_HZ', 'MIN_RBW_HZ', 'GENERATOR_REF_MARGIN_DB', 'HARMONIC_REF_LEVEL_DBM'):
        if k in old and old[k] != globals()[k]:
            bt.warn('GENERATOR_CHECK_FROM: %s was %s in that run, now %s - the generator data may not match' % (k, old[k], globals()[k]))
    print('Generator check REUSED from %s (%d of %d tones used); the SDG -> ESA measurement and its cable swap are skipped.'
          % (src, len(gen), fr.size))
    return gen


def generator_check(R, cfg, mod, tones):
    rewire(R, 'CONNECT the SDG output to the EF500 at the ESA input.\n'
              'Unplug the SDG cable at the modulator and plug that same cable into the EF500 (adapters as needed).\n'
              'The bias tee AC output comes off the EF500 for this step.')
    ref_dbm, p_dbm = generator_ref_level()
    cmp.set_ref_level(R, ref_dbm)
    out = {}
    print('Generator at %g Vpp (%.1f dBm into 50 ohm), ESA reference level %g dBm:' % (HARMONIC_DRIVE_VPP, p_dbm, ref_dbm))
    for f0 in tones:
        set_drive(mod, cfg, HARMONIC_DRIVE_VPP, f0)
        mod.on()
        p, c = {}, tone_cfg(cfg, f0)
        for k in (1, 2, 3):
            s = esa_span(R, c, k * f0, read_dc=False)
            if s['overload']:
                bt.warn('ESA overload at %s - raise GENERATOR_REF_MARGIN_DB' % rin._hz(k * f0))
            p[k] = tone_power_w(c, s, k * f0)[0]
        out[f0] = {'v_pk_V': math.sqrt(2 * p[1] * 50.0),
                   'h2_dbc': 10 * math.log10(max(p[2], 1e-30) / p[1]), 'h3_dbc': 10 * math.log10(max(p[3], 1e-30) / p[1])}
        print('  %9s  %.3f V pk   H2 %6.1f dBc   H3 %6.1f dBc' % (rin._hz(f0), out[f0]['v_pk_V'], out[f0]['h2_dbc'],
                                                              out[f0]['h3_dbc']))
    mod.afg.output_status(channel=cfg.AFG_CH, status='OFF')
    rewire(R, 'RECONNECT for the optical measurement:\n'
              'the SDG cable back to the modulator RF input, the bias tee AC output back to the EF500 at the ESA.')
    return out


def live_light_text(ch, dark_v, aim, limit):
    """One live line for bt.ask_live: the detector DC level (dark level removed) against the aim and the limit."""
    v = ch.dc.read(3)[0] - dark_v
    return 'Detector %7.3f V   aim <= %.2f V   %s' % (v, aim, 'OK - press ENTER' if v <= limit else 'too high: lower the light')


def set_light(R, cfg):
    ch = R.channels[0]
    target = 0.25 * float(ch.cal.get('v_linear_max', np.inf))
    while True:
        v = ch.dc.read()[0] - R.dark_v
        if v <= 1.1 * target:
            print('Light: detector at %.3f V with the bias at %.2f V (target <= %.2f V) - OK' % (v, cfg.V_QUAD, target))
            return v
        bt.ask_live('LOWER the light until the detector reads at most %.2f V (it reads %.3f V now).\n'
                    'The Keithley display does not update while the script runs: watch the live line below.\n'
                    'The modulator bias is at %.2f V (about quadrature); at the modulator maximum the light doubles.'
                    % (target, v, cfg.V_QUAD),
                    lambda: live_light_text(ch, R.dark_v, target, 1.1 * target))


def wait_stable(ch):
    """First bias point of a sweep: wait BIAS_START_SETTLE_S, then until the last 4 detector readings agree within
    START_STABLE_PCT of the level (max START_STABLE_MAX_S, then a warning)."""
    time.sleep(BIAS_START_SETTLE_S)
    t0, last = time.time(), []
    while True:
        last = (last + [ch.dc.read()[0]])[-4:]
        if len(last) == 4 and max(last) - min(last) <= max(START_STABLE_PCT / 100 * abs(np.mean(last)), 0.003):
            return
        if time.time() - t0 > START_STABLE_MAX_S:
            bt.warn('the detector level was still drifting after %g s at the first bias point (last readings %s V)'
                    % (START_STABLE_MAX_S, ', '.join('%.4f' % x for x in last)))
            return
        time.sleep(0.5)


def bias_sweep(R, cfg, mod):
    """Modulator characterization with the detector's DC level (SDG off) -> visibility, V_pi, coarse quadrature."""
    ch = R.channels[0]
    vlin = float(ch.cal.get('v_linear_max', np.inf))
    limit = MAX_DETECTOR_FRACTION * vlin
    hard = max(HARD_DETECTOR_FRACTION, MAX_DETECTOR_FRACTION) * vlin
    vb = np.arange(BIAS_SWEEP_V[0], BIAS_SWEEP_V[1] + 1e-9, BIAS_SWEEP_V[2])
    while True:
        vd = []
        print('Bias sweep %.2f - %.2f V (%d points, SDG off) ...' % (vb[0], vb[-1], len(vb)))
        for i, v in enumerate(vb):
            mod.dc.setParameters(channel=cfg.DC_CHANNEL, voltage=float(v), current=cfg.DC_CURRENT)
            if i == 0:
                wait_stable(ch)                                    # also after the light was lowered and after the jump from the parking bias
            else:
                time.sleep(BIAS_SETTLE_S)
            vd.append(ch.dc.read()[0])
            if LIVE:
                LIVE.sweep_point(vb[:len(vd)], np.array(vd) - R.dark_v)
            if vd[-1] > hard:
                break
        if len(vd) == len(vb) and max(vd) <= limit:
            break
        aim = 0.8 * limit                                          # raw reading (dark level included), comparable to the limit
        if len(vd) == len(vb):                                     # complete sweep: lower the light at the modulator maximum
            park = float(vb[int(np.argmax(vd))])
            what = 'the modulator maximum (bias %.2f V) reads %.2f V' % (park, max(vd))
        else:                                                      # stopped before the maximum: the stop point is all we know
            park = float(vb[len(vd) - 1])
            what = 'the detector reached %.2f V at %.2f V bias, the sweep was stopped before the modulator maximum' % (vd[-1], park)
        mod.dc.setParameters(channel=cfg.DC_CHANNEL, voltage=park, current=cfg.DC_CURRENT)
        time.sleep(BIAS_START_SETTLE_S)
        bt.ask_live('LOWER the light: %s (limit %.2f V = %.0f %% of its linear range).\n'
                    'The Keithley display does not update while the script runs: watch the live line below.\n'
                    'The bias is parked at %.2f V (the brightest point); lower the light until the detector reads at most %.2f V '
                    '(about %.0f %% less); the sweep then starts again.'
                    % (what, limit, 100 * MAX_DETECTOR_FRACTION, park, aim, 100 * (1 - aim / max(vd))),
                    lambda: live_light_text(ch, 0.0, aim, aim))
    vd = np.array(vd) - float(R.dark_v)
    fit = fit_bias_sweep(vb, vd)
    fit.update(bias_V=vb, v_net_V=vd)
    sm = np.convolve(vd, np.ones(3) / 3, mode='same')[1:-1]
    imax, imin = int(np.argmax(sm)) + 1, int(np.argmin(sm)) + 1
    vmax, vmin = float(sm[imax - 1]), max(float(sm[imin - 1]), 0.0)
    fit['visibility'] = (vmax - vmin) / (vmax + vmin)
    fit['max_reached'] = 2 < imax < len(vd) - 3
    if not fit['max_reached']:
        bt.warn('the maximum of the modulator is at the end of the sweep (%.2f V) - extend BIAS_SWEEP_V' % vb[imax])
    half = 0.5 * (vmax + vmin)
    a = vd - half
    cross = [vb[i] + (half - vd[i]) * (vb[i + 1] - vb[i]) / (vd[i + 1] - vd[i])
             for i in range(len(vd) - 1) if a[i] < 0 <= a[i + 1] or a[i] >= 0 > a[i + 1]]   # a point exactly on it counts
    if not cross:
        q = cfg.V_QUAD
    elif QUADRATURE == 'lowest':
        q = min(cross)
    else:
        q = min(cross, key=lambda x: abs(x - cfg.V_QUAD))
    fit['v_quad_coarse'], fit['mid_level_V'] = q, half
    mod.dc.setParameters(channel=cfg.DC_CHANNEL, voltage=q, current=cfg.DC_CURRENT)
    if LIVE:
        LIVE.sweep_point(vb, vd, force=True)
        LIVE.sweep_result(fit, vb[imax], vb[imin], vmax, vmin)
    er = vmax / vmin if vmin > 0 else np.inf
    print('Modulator: max %.3f V at %.2f V, min %.4f V at %.2f V -> visibility %.4f (extinction %s), V_pi (DC) about '
          '%.2f V, coarse quadrature %.3f V' % (vmax, vb[imax], vmin, vb[imin], fit['visibility'],
                                                  '%.1f dB' % (10 * math.log10(er)) if np.isfinite(er) else '> 40 dB',
                                                  abs(vb[imax] - vb[imin]), q))
    print('Settling %g s at the coarse quadrature ...' % POST_SWEEP_SETTLE_S)
    time.sleep(POST_SWEEP_SETTLE_S)
    return fit


def lock_quadrature(R, cfg, mod, b0, f0):
    """Hard drive at f0: H2 power vs bias around b0, parabola -> bias of the H2 null (exact quadrature)."""
    c = tone_cfg(cfg, f0)
    for _ in range(3):
        bs = b0 + np.linspace(-QUAD_SCAN_HALF_V, QUAD_SCAN_HALF_V, QUAD_SCAN_POINTS)
        bs = bs[(bs >= 0) & (bs <= MAX_BIAS_V)]
        p2 = []
        for b in bs:
            mod.dc.setParameters(channel=cfg.DC_CHANNEL, voltage=float(b), current=cfg.DC_CURRENT)
            time.sleep(QUAD_SETTLE_S)
            p2.append(tone_power_w(c, esa_span(R, c, 2 * f0, read_dc=False), 2 * f0)[0])
        a, b1, _ = np.polyfit(bs, p2, 2)
        bq = -b1 / (2 * a) if a > 0 else float(bs[int(np.argmin(p2))])
        if bs[0] < bq < bs[-1]:
            break
        b0 = float(np.clip(bq, bs[0] - QUAD_SCAN_HALF_V, bs[-1] + QUAD_SCAN_HALF_V))
    mod.dc.setParameters(channel=cfg.DC_CHANNEL, voltage=float(bq), current=cfg.DC_CURRENT)
    time.sleep(QUAD_SETTLE_S)
    if LIVE:
        LIVE.scan(bs, np.asarray(p2), bq)
    return float(bq), {'bias_V': np.asarray(bs), 'h2_W': np.asarray(p2)}


def harmonics(R, cfg, f0, ref_dbm):
    """H1, H2, H3 at f0 in dBc on the ESA chain (all corrections) -> {k: (span, esa result)}."""
    ch = R.channels[0]
    cmp.set_ref_level(R, ref_dbm)
    out, c = {}, tone_cfg(cfg, f0)
    for k in (1, 2, 3):
        s = esa_span(R, c, k * f0)
        e = cmp.analyse_esa(c, ch, s, k * f0, None)
        e['attenuation_db'] = s['attenuation_db']
        out[k] = (s, e)
        if e['overload'] > 0 or e['peak_dbm'] > ref_dbm - 3:
            bt.warn('ESA overload / tone within 3 dB of the reference level at %s' % rin._hz(k * f0))
    return out


def measure_tone(R, cfg, mod, f0, q, gen, first):
    """One tone: H2 null, harmonics (+ checks at the first tone) -> (tone dict, spans, new quadrature, checks)."""
    set_drive(mod, cfg, HARMONIC_DRIVE_VPP, f0)
    cmp.set_ref_level(R, HARMONIC_REF_LEVEL_DBM)
    best = None
    for attempt in range(1 + DC_TONE_RETRIES):
        q, scan = lock_quadrature(R, cfg, mod, q, f0)
        h = harmonics(R, cfg, f0, HARMONIC_REF_LEVEL_DBM)
        v = np.array([h[k][1]['v_dc'] for k in (1, 2, 3)], float)
        mism = float(v.max() / v.min() - 1) if np.all(np.isfinite(v)) and v.min() > 0 else 0.0
        if best is None or mism < best[0]:
            best = (mism, q, scan, h)
        if mism <= DC_MISMATCH_MAX:
            break
        print('  %9s  DC level differs by %.1f %% between H1, H2 and H3 (%s V)%s' % (
            rin._hz(f0), 100 * mism, ' / '.join('%.4f' % x for x in v),
            ': measuring the tone again (%d of %d)' % (attempt + 1, DC_TONE_RETRIES) if attempt < DC_TONE_RETRIES else ''))
    mism, q, scan, h = best
    dc_bad = mism > DC_MISMATCH_MAX
    if dc_bad:
        bt.warn('%s: the DC level still differs by %.1f %% between the spans after %d tries - the tone is marked use = 0'
                % (rin._hz(f0), 100 * mism, 1 + DC_TONE_RETRIES))
    e = {k: h[k][1] for k in h}
    t = {'f': f0, 'db1': e[1]['tone_int_dbc'], 'db2': e[2]['tone_int_dbc'], 'db3': e[3]['tone_int_dbc'],
         'snr2': e[2]['snr_db'], 'snr3': e[3]['snr_db'], 'gen_h3_dbc': gen.get(f0, {}).get('h3_dbc', np.nan),
         'gen_vpk_V': gen.get(f0, {}).get('v_pk_V', np.nan),
         'bias_V': q, 'dc_bad': dc_bad}
    checks, spans = {}, {'ref': h}
    if first or CHECKS_AT_EVERY_TONE:
        h_att = harmonics(R, cfg, f0, HARMONIC_REF_LEVEL_DBM + ATTEN_CHECK_DB)
        spans['atten'] = h_att
        checks['esa_distortion_check_dB'] = (h_att[3][1]['tone_int_dbc'] - h_att[1][1]['tone_int_dbc']) - \
                                            (t['db3'] - t['db1'])
        set_drive(mod, cfg, SMALL_DRIVE_VPP, f0)
        cmp.set_ref_level(R, cfg.ESA_REF_LEVEL_DBM)
        c = tone_cfg(cfg, f0)
        s = esa_span(R, c, f0)
        es = cmp.analyse_esa(c, R.channels[0], s, f0, None)
        es['attenuation_db'] = s['attenuation_db']
        spans['small'] = {1: (s, es)}
        checks['small_h1_dbc'] = es['tone_int_dbc']
        set_drive(mod, cfg, HARMONIC_DRIVE_VPP, f0)
    print('  %9s  bias %.3f V  H1 %7.2f dBc  H2 %s  H3 %7.2f dBc (SNR %2.0f dB)%s'
          % (rin._hz(f0), q, t['db1'], ('%7.2f dBc' % t['db2']) if t['snr2'] > 6 else ' in noise  ', t['db3'],
             t['snr3'], ('   ESA distortion check %+.2f dB' % checks['esa_distortion_check_dB']) if checks else ''))
    return t, spans, scan, q, checks


# =============================================================================
def save(base, label, det, cfg, R, gen, fit, tones, spans, scans, res, checks):
    kw = dict(compression='gzip', compression_opts=4, shuffle=True)
    ch = R.channels[0]
    cols = ['frequency_Hz', 'detector_error_dB', 'uncertainty_dB', 'use', 'raw_error_dB', 'c3_dB', 'beta',
            'bias_error_deg', 'unc_bias_dB', 'unc_generator_dB', 'unc_snr_dB', 'h1_dbc', 'h2_dbc', 'h3_dbc', 'h3_rel_dB',
            'h3_snr_dB', 'generator_h3_dBc', 'h1_expected_dbc', '3f_beyond_tones', 'gen_vpk_V', 'beta_per_V',
            'beta_from_generator', 'unc_scale_dB']
    with open(base + '_response.csv', 'w', newline='', encoding='utf-8') as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for r in res:
            w.writerow([('%.6g' % r[c]) if isinstance(r[c], float) else int(r[c]) if isinstance(r[c], (bool, np.bool_))
                        else r[c] for c in cols])
    with h5py.File(base + '_absolute.h5', 'w') as h:
        h.attrs.update({'format': 'absolute response test h5 v1', 'created': datetime.now().isoformat(), 'label': label,
                        'detector': det, 'detector_bandwidth_Hz': DETECTOR_BW['hz'] or 0.0,
                        'harmonic_drive_Vpp': HARMONIC_DRIVE_VPP, 'small_drive_Vpp': SMALL_DRIVE_VPP,
                        'detector_calibration': str(ch.cal['pd_text']), 'bias_tee_calibration': str(ch.cal['loss_text']),
                        'pd_output_ohm': ch.spec['pd_output_ohm'], 'visibility': fit['visibility'],
                        'settings_json': json.dumps({k: v for k, v in globals().items() if k.isupper()}, default=str)})
        for k, v in checks.items():
            h.attrs['check_' + k] = v
        g = h.create_group('response')
        for c in cols:
            g.create_dataset(c, data=np.array([float(r[c]) for r in res]))
        gg = h.create_group('generator')
        for k in ('v_pk_V', 'h2_dbc', 'h3_dbc'):
            gg.create_dataset(k, data=np.array([gen[f][k] for f in sorted(gen)]))
        gg.create_dataset('frequency_Hz', data=np.array(sorted(gen)))
        fg = h.create_group('bias_sweep')
        fg.create_dataset('bias_V', data=fit['bias_V'])
        fg.create_dataset('detector_V_net', data=fit['v_net_V'])
        for k in ('vpi', 'visibility', 'fit_rms_rel', 'v_quad_coarse', 'max_reached', 'mid_level_V'):
            fg.attrs[k] = fit[k]
        for t, sp, sc in zip(tones, spans, scans):
            tg = h.create_group('tones/%dHz' % int(round(t['f'])))
            tg.attrs['bias_V'] = t['bias_V']
            tg.create_dataset('quad_scan_bias_V', data=sc['bias_V'])
            tg.create_dataset('quad_scan_h2_W', data=sc['h2_W'])
            for name, hh in sp.items():
                for k, (s, e) in hh.items():
                    sg = tg.create_group('%s/H%d' % (name, k))
                    sg.create_dataset('f_Hz', data=s['f'], **kw)
                    sg.create_dataset('dBm', data=np.asarray(s['dbm'], float), **kw)
                    for a in ('tone_int_dbc', 'tone_peak_dbc', 'peak_dbm', 'snr_db', 'v_dc', 'attenuation_db'):
                        sg.attrs[a] = e[a]
        h.create_dataset('log/console_log', data='\n'.join(R.tee.lines), dtype=h5py.string_dtype('utf-8'))
    with open(base + '_log.txt', 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(R.tee.lines) + '\n')


def main():
    global LIVE
    cfg, det = build_cfg()
    label = bt.safe_name(bt.ask_label(cfg.SAVE_FOLDER, DEFAULT_SAVE_LABEL + '_' + det, title='Absolute response test')) \
        or 'unlabelled'
    folder = rin.prepare_label_folder(cfg, label)
    base = os.path.join(folder, pic.datetimestring())
    print('Absolute response of %s on the ESA chain, hard drive %g Vpp' % (det, HARMONIC_DRIVE_VPP))
    R = rin.RinSetup(cfg)
    mod = None
    try:
        ch = R.channels[0]
        tones, fmax = usable_tones(ch, cfg)
        gen = load_generator_check(GENERATOR_CHECK_FROM, tones) if REUSE_GENERATOR_CHECK else None   # fails here, before any prompt
        use_level_loss(ch)
        scaled = [f for f in tones if f < SCALE_BELOW_HZ]
        if scaled:
            print('ESA windows below %s (span / RBW / tone +- / noise from-to):' % rin._hz(SCALE_BELOW_HZ))
            for f in scaled:
                c = tone_cfg(cfg, f)
                print('  %9s  %7.1f Hz  %4g Hz  %5.1f Hz  %5.1f - %5.1f Hz  (%d points)'
                      % (rin._hz(f), c.TONE_SPAN_HZ, c.TONE_RBW_HZ, c.TONE_HALF_WIDTH_HZ, *c.ESA_NOISE_HZ, c.TONE_POINTS))
        R.prepare_dc_monitors()
        R.confirm_dc_block()
        bt.ask('BLOCK the laser (dark level of the detector).')
        R.dark_v = ch.dc.read()[0]
        bt.ask('UNBLOCK the laser.')
        mod = cmp.Modulator(cfg)                              # bias at V_QUAD, SDG off
        LIVE = LivePlot() if LIVE_PLOT else None
        set_light(R, cfg)
        if gen is None:
            gen = generator_check(R, cfg, mod, tones)
        fit = bias_sweep(R, cfg, mod)
        bt.sweep_done()                                       # prompts beep from here on
        q = fit['v_quad_coarse']
        print('\nTones at %g Vpp (H2 null before each):' % HARMONIC_DRIVE_VPP)
        set_drive(mod, cfg, HARMONIC_DRIVE_VPP, tones[0])
        mod.on()
        meas, spans, scans, checks = [], [], [], {}
        for i, f0 in enumerate(tones):
            t, sp, sc, q, ck = measure_tone(R, cfg, mod, f0, q, gen, i == 0)
            if i == 0:
                res_dc = (ch.dc.read()[0] - R.dark_v) / fit['mid_level_V'] - 1
                checks['dc_vs_sweep_mid'] = res_dc
                print('  DC level at quadrature vs the bias sweep mid level: %+.1f %% (worst case %.2f dB)'
                      % (100 * res_dc, abs(20 * math.log10(1 + abs(res_dc)))))
                if abs(res_dc) > DC_CHECK_WARN:
                    bt.warn('the DC level at quadrature differs by %+.1f %% from the bias sweep: laser power or '
                            'polarization changed - check and run again' % (100 * res_dc))
            checks.update(ck)
            meas.append(t)
            spans.append(sp)
            scans.append(sc)
            if LIVE:
                raw = analyse_all(meas, fit['visibility'], n_iter=1)
                LIVE.response_point([r['frequency_Hz'] for r in raw], [r['detector_error_dB'] for r in raw])
        res = analyse_all(meas, fit['visibility'])
        if BETA_FROM_GENERATOR and any(r['3f_beyond_tones'] for r in res) and not any(r['beta_from_generator'] for r in res):
            bt.warn('BETA_FROM_GENERATOR: fewer than 3 reference tones (3f measured, H3 SNR >= 20 dB) - beta came from H3')
        if 'small_h1_dbc' in checks:                          # linearity: small drive at the first tone
            r0 = res[0]
            beta_s = r0['beta'] * SMALL_DRIVE_VPP / HARMONIC_DRIVE_VPP
            exp_s, _ = expected_range(beta_s, fit['visibility'], math.radians(r0['bias_error_deg']))
            checks['small_drive_error_dB'] = checks['small_h1_dbc'] - exp_s
        if LIVE:
            LIVE.response_final(res)

        lines = ['%9s  %+6.2f +- %.2f dB  (raw %+6.2f, 3f corr %+.2f, gen H3 %6.1f dBc)%s'
                 % (rin._hz(r['frequency_Hz']), r['detector_error_dB'], r['uncertainty_dB'], r['raw_error_dB'],
                    r['detector_error_dB'] - r['raw_error_dB'], r['generator_h3_dBc'],
                    ('  <- not used (uncertainty)' if r['uncertainty_dB'] > MAX_USE_UNC_DB else '') +
                    ('  <- not used (DC level unsteady between the spans)' if r['dc_bad'] else '') +
                    ('  (beta from the SDG amplitude, +- %.2f dB)' % r['unc_scale_dB'] if r['beta_from_generator'] else
                     (('  (3f above the highest tone: held flat%s)' % ('; not used' if REQUIRE_3F_MEASURED else ''))
                      if r['3f_beyond_tones'] else '')))
                 for r in res]
        bt.banner('RESULT', 'absolute response of %s on the ESA chain (output R %g ohm)\n'
                  'visibility %.4f, ESA distortion check %+.2f dB, small drive vs hard drive %+.2f dB\n'
                  'detector error = reading too high by (dB):\n%s'
                  % (det, ch.spec['pd_output_ohm'], fit['visibility'], checks.get('esa_distortion_check_dB', np.nan),
                     checks.get('small_drive_error_dB', np.nan) - res[0]['detector_error_dB'], '\n'.join(lines)))
        if abs(checks.get('esa_distortion_check_dB', 0)) > 0.2:
            bt.warn('H3 changed with the ESA attenuation: the ESA adds distortion - raise HARMONIC_REF_LEVEL_DBM')
        if abs(checks.get('small_drive_error_dB', res[0]['detector_error_dB']) - res[0]['detector_error_dB']) > 0.3:
            bt.warn('hard and small drive disagree by more than 0.3 dB: not linear at the hard drive')
        save(base, label, det, cfg, R, gen, fit, meas, spans, scans, res, checks)
        bt.sweep_done(notify=True)                            # the tone sweep is over
        if LIVE:
            LIVE.save(base + '_plot.png')
        print('Saved: %s_*  (response.csv, absolute.h5, log%s)' % (base, ', plot' if LIVE else ''))
        print('\nTo use it, set in rin_measurement.py  DETECTORS[%r]:\n    response_cal=r%r,' % (det, base + '_response.csv'))
    finally:
        if mod:
            mod.close()
        R.close()


if __name__ == '__main__':
    main()
