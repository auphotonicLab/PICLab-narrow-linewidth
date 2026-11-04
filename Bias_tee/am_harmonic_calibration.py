#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Absolute AC/DC calibration of a detector on the ESA chain with the modulator's own harmonics
==========================================================================================
At quadrature the modulator gives  P(t) = P0 [1 + v sin(beta sin wt + d)]:
    fundamental  ~ 2 v cos(d) J1(beta)      2nd harmonic ~ 2 v sin(d) J2(beta)      3rd ~ 2 v cos(d) J3(beta)
H3 / H1 = J3(beta) / J1(beta) depends on beta only (not on the detector gain, V_pi or the drive voltage), so a hard
drive (beta ~ 0.5, H3 ~ -40 dB below H1) gives the TRUE modulation depth m = 2 v cos(d) J1(beta) / (1 + v sin(d) J0).
The detector's tone in dBc (ESA chain, all corrections) minus 20 log10(m / sqrt 2) = its absolute AC/DC error.
    v = visibility of the modulator (extinction ratio), from a bias sweep with the same detector (Keithley)
    d = bias error from quadrature. It shifts the DC level (1 + v sin d), so it must be small: the bias is set to the
        H2 null (quadrature) right before measuring; the remaining |d| comes from H2 (its sign is unknown, so the
        result is given as a range for +d and -d)

Steps (each asks before re-cabling):
    1. generator check   SDG -> EF500 -> ESA: drive amplitude and the SDG's own harmonics (must be < -60 dBc)
    2. bias sweep        modulator characterization, SDG off: bias stepped, detector DC level -> visibility,
                         V_pi (DC), coarse quadrature (the light is set first with the bias at V_QUAD)
    3. harmonics         hard drive: bias set to the H2 null, then H1, H2, H3; again with 10 dB more ESA attenuation
                         (ESA distortion check)
    4. small drive       H2 null again, then the normal AM drive: the same detector error must come out (linearity)
Settings: this block; everything else (detectors, ESA, modulator, Keithley) from am_response_test.py / rin_measurement.py.
Run with  py -3 am_harmonic_calibration.py . Saved in AM_response/<label>/: _harmonic.h5, _summary.csv, _log.txt
"""

import os
import csv
import json
import math
import time
from datetime import datetime

import numpy as np
import h5py
import matplotlib.pyplot as plt

import am_response_test as am
import rin_measurement as rm
import rin_utils as rin

bt, pic = rin.bt, am.pic

# =============================================================================
# Settings
# =============================================================================
TONE_HZ = 10.2e3                   # low: every detector is flat between f and 3f here
HARMONIC_DRIVE_VPP = 1.2           # SDG amplitude for the hard drive (beta ~ 0.5 for a ~ -45 dBc tone at 20 mVpp)
SMALL_DRIVE_VPP = am.DRIVE_VPP     # the normal AM drive, for the linearity check
MODULATOR_MAX_DRIVE_VPP = 2.0      # refuse more than this (+10 dBm into 50 ohm) - CHECK THE MODULATOR DATA SHEET
GENERATOR_CHECK = True             # step 1
GENERATOR_MAX_H3_DBC = -60.0       # the SDG's own 3rd harmonic must be below this
MAX_BIAS_V = 12.0                  # bias limit for this script (replaces MAX_DC_VOLT); modulator data sheet: 20 V
BIAS_SWEEP_V = (0.0, 10.0, 0.05)   # step 2: start, stop, step [V]; must reach a maximum AND a minimum. None = skip
QUADRATURE = 'lowest'              # 'lowest': the quadrature at the lowest bias (least DC drift); 'nearest': nearest V_QUAD
EXTINCTION_RATIO_DB = None         # only without the bias sweep: Pmax / Pmin of the modulator (None = ideal)
BIAS_SETTLE_S = 0.1                # per sweep point
BIAS_START_SETTLE_S = 3.0          # at the first sweep point (the jump from the quadrature bias)
QUAD_SCAN_HALF_V = 0.3             # H2-null scan: +- this around the coarse quadrature
QUAD_SCAN_POINTS = 7
QUAD_SETTLE_S = 0.5
POST_SWEEP_SETTLE_S = 15.0         # after the jump from the end of the sweep to the quadrature (lithium niobate drift)
DC_CHECK_WARN = 0.05               # warn if the DC level at quadrature differs more than this from the sweep mid level
HARMONIC_REF_LEVEL_DBM = 10.0      # ESA reference level for the hard drive (the tone is strong)
ATTEN_CHECK_DB = 10.0              # second pass with the reference level this much higher (auto attenuation follows)
MAX_DETECTOR_FRACTION = 0.5        # light peaks (bias sweep maximum) must stay below this fraction of the linear range
LIVE_PLOT = True                   # bias sweep and H2 search drawn while they run (saved as _plot.png)
LIVE_PLOT_INTERVAL_S = 2.0         # seconds between redraws
SAVE_FOLDER = am.SAVE_FOLDER
DEFAULT_SAVE_LABEL = 'harmonic_calibration'


# =============================================================================
# Bessel functions and the harmonic model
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


def fit_bias_sweep(vb, p):
    """P(V) = A + C sin(pi V / Vpi) + D cos(pi V / Vpi), least squares over Vpi -> dict(vpi, visibility, v_quad list)."""
    best = None
    for vpi in np.arange(0.5, 15.0, 0.005):
        x = np.pi * vb / vpi
        M = np.column_stack([np.ones_like(vb), np.sin(x), np.cos(x)])
        coef, res, *_ = np.linalg.lstsq(M, p, rcond=None)
        r = float(np.sum((M @ coef - p) ** 2))
        if best is None or r < best[0]:
            best = (r, vpi, coef)
    r, vpi, (a, c, dd) = best
    b, phi = math.hypot(c, dd), math.atan2(dd, c)          # P = A + B sin(pi V / Vpi + phi)
    quads = [vpi * (k * math.pi - phi) / math.pi for k in range(-10, 11)]   # sin argument = k pi: on a slope
    quads = [q for q in quads if vb.min() <= q <= vb.max()]
    rms = math.sqrt(r / len(p)) / a
    return {'vpi': vpi, 'visibility': b / a, 'a': a, 'b': b, 'phi': phi, 'v_quad': quads, 'fit_rms_rel': rms,
            'covers_period': (vb.max() - vb.min()) >= 1.2 * vpi}


# =============================================================================
# Live plot
# =============================================================================
class LivePlot:
    """Left: detector DC level vs bias (sweep). Right: H2 vs bias (quadrature searches). Redrawn every
    LIVE_PLOT_INTERVAL_S seconds."""

    def __init__(self):
        plt.ion()
        self.fig, (self.a1, self.a2) = plt.subplots(1, 2, figsize=(11, 4))
        self.sweep, = self.a1.plot([], [], '.-', ms=3)
        self.a1.set_xlabel('bias [V]'); self.a1.set_ylabel('detector V - dark [V]'); self.a1.set_title('bias sweep')
        self.a2.set_xlabel('bias [V]'); self.a2.set_ylabel('H2 [dBm]'); self.a2.set_title('quadrature (H2 null)')
        for a in (self.a1, self.a2):
            a.grid(alpha=0.3)
        self.last = 0.0
        plt.show(block=False)
        plt.pause(0.1)

    def _draw(self, force):
        if force or time.time() - self.last >= LIVE_PLOT_INTERVAL_S:
            self.last = time.time()
            for a in (self.a1, self.a2):
                a.relim(); a.autoscale_view()
            self.fig.canvas.draw_idle()
            plt.pause(0.001)

    def sweep_point(self, vb, vd, force=False):
        self.sweep.set_data(vb, vd)
        self._draw(force)

    def sweep_result(self, fit, vb_max, vb_min):
        self.a1.axhline(fit['mid_level_V'], color='0.5', ls=':', lw=1)
        self.a1.plot([vb_max, vb_min], [np.max(fit['v_net_V']), max(np.min(fit['v_net_V']), 0)], 'kv', ms=6)
        self.a1.axvline(fit['v_quad_coarse'], color='tab:orange', ls='--', lw=1, label='coarse quadrature')
        self.a1.legend(fontsize=8)
        self._draw(True)

    def scan(self, bs, p2_w, bq, name):
        line, = self.a2.plot(bs, 10 * np.log10(np.maximum(p2_w, 1e-20) * 1e3), 'o-', ms=4, label=name)
        self.a2.axvline(bq, color=line.get_color(), ls='--', lw=1)
        self.a2.legend(fontsize=8)
        self._draw(True)

    def save(self, path):
        self.fig.tight_layout()
        self.fig.savefig(path, dpi=120)


LIVE = None


# =============================================================================
# Instruments
# =============================================================================
def build_cfg():
    det = rm.choose_detector(rm.DETECTORS)
    if det is None:
        raise SystemExit('A detector from DETECTORS is needed for this calibration.')
    am.ESA_DETECTOR = det
    am.TONES_HZ = [TONE_HZ]
    am.COMPARE_HIGHFINESSE = False
    am.FULL_SPAN_RIN = False
    am.SCOPE_ENABLE = False
    am.SAVE_FOLDER = SAVE_FOLDER
    am.SCREENSHOT_TONES_HZ = []
    cfg = am.build_cfg()
    d = cfg.DETECTORS[det]
    cfg.CHANNELS[0].update(pd_cal=d['cal_HiZ'], bias_tee_cal=rm.BIAS_TEE_CAL)     # the files shown in the chooser
    if HARMONIC_DRIVE_VPP > MODULATOR_MAX_DRIVE_VPP:
        raise ValueError('HARMONIC_DRIVE_VPP %g V > MODULATOR_MAX_DRIVE_VPP %g V' % (HARMONIC_DRIVE_VPP, MODULATOR_MAX_DRIVE_VPP))
    cfg.MAX_DC_VOLT = MAX_BIAS_V                                    # passed to the bias supply as its hard limit
    if BIAS_SWEEP_V and BIAS_SWEEP_V[1] > MAX_BIAS_V:
        raise ValueError('BIAS_SWEEP_V goes above MAX_BIAS_V = %g V' % MAX_BIAS_V)
    return cfg, det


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
    """Narrow ESA span around f0 (as the AM test) -> segment dict."""
    ch = R.channels[0]
    rb = ch.esa.configure(f0 - cfg.TONE_SPAN_HZ / 2, f0 + cfg.TONE_SPAN_HZ / 2, cfg.TONE_RBW_HZ,
                          10 * cfg.TONE_RBW_HZ, cfg.TONE_POINTS, cfg.TONE_AVERAGES)
    s = dict(rb)
    s['v_dc'] = ch.dc.read()[0] if read_dc else np.nan
    s['dbm'] = ch.esa.acquire()
    s['overload'] = ch.esa.overload()
    s['f'] = np.linspace(s['start_hz'], s['stop_hz'], len(s['dbm']))
    s['attenuation_db'] = float(ch.esa.instr.query('INP:ATT?'))
    return s


def tone_power_w(cfg, s, f0):
    """Integrated tone power at the ESA input (W), noise next to it subtracted."""
    f, p = s['f'], 1e-3 * 10 ** (np.asarray(s['dbm'], float) / 10)
    d = np.abs(f - f0)
    near, side = d <= cfg.TONE_HALF_WIDTH_HZ, (d >= cfg.ESA_NOISE_HZ[0]) & (d <= cfg.ESA_NOISE_HZ[1])
    noise = float(np.mean(p[side]))
    return float(np.sum(p[near] - noise) * np.median(np.diff(f)) / (1.065 * s['rbw_hz'])), float(p[near].max() / noise)


# =============================================================================
# Steps
# =============================================================================
def generator_check(R, cfg, mod):
    rewire(R, 'CONNECT the SDG output to the EF500 at the ESA input.\n'
              'Unplug the SDG cable at the modulator and plug that same cable into the EF500 (adapters as needed).\n'
              'The bias tee AC output comes off the EF500 for this step.')
    am.set_ref_level(R, HARMONIC_REF_LEVEL_DBM)
    set_drive(mod, cfg, HARMONIC_DRIVE_VPP, TONE_HZ)
    mod.on()
    out = {}
    for k in (1, 2, 3):
        s = esa_span(R, cfg, k * TONE_HZ, read_dc=False)
        out[k] = (s, tone_power_w(cfg, s, k * TONE_HZ)[0])
    mod.afg.output_status(channel=cfg.AFG_CH, status='OFF')
    p1 = out[1][1]
    res = {'v_pk_V': math.sqrt(2 * p1 * 50.0), 'h2_dbc': 10 * math.log10(max(out[2][1], 1e-30) / p1),
           'h3_dbc': 10 * math.log10(max(out[3][1], 1e-30) / p1), 'spans': {k: v[0] for k, v in out.items()}}
    ok = res['h3_dbc'] < GENERATOR_MAX_H3_DBC
    print('Generator at %g Vpp: %.3f V pk into the ESA (%.1f dBm), H2 %.1f dBc, H3 %.1f dBc -> %s'
          % (HARMONIC_DRIVE_VPP, res['v_pk_V'], 10 * math.log10(p1 * 1e3), res['h2_dbc'], res['h3_dbc'],
             'OK' if ok else 'TOO HIGH'))
    if not ok:
        bt.warn('the SDG 3rd harmonic (%.1f dBc) is above %g dBc: it would falsify beta. Lower HARMONIC_DRIVE_VPP or '
                'use a low-pass filter after the SDG.' % (res['h3_dbc'], GENERATOR_MAX_H3_DBC))
    rewire(R, 'RECONNECT for the optical measurement:\n'
              'the SDG cable back to the modulator RF input, the bias tee AC output back to the EF500 at the ESA.')
    return res


def set_light(R, cfg):
    """The bias is at V_QUAD (about half of the modulator maximum): light so the detector reads <= 1/4 of its
    linear range there, so the maximum of the bias sweep stays below half of it."""
    ch = R.channels[0]
    target = 0.25 * float(ch.cal.get('v_linear_max', np.inf))
    while True:
        v = ch.dc.read()[0] - R.dark_v
        if v <= 1.1 * target:
            print('Light: detector at %.3f V with the bias at %.2f V (target <= %.2f V) - OK' % (v, cfg.V_QUAD, target))
            return v
        bt.ask('LOWER the light until the detector reads at most %.2f V (now %.3f V; watch the Keithley display).\n'
               'The modulator bias is at %.2f V (about quadrature); at the modulator maximum the light doubles.'
               % (target, v, cfg.V_QUAD))


def bias_sweep(R, cfg, mod):
    """Modulator characterization with the detector's DC level (SDG off): P(V) fitted -> V_pi, visibility,
    quadrature. Restarts after 'lower the light' if the detector gets above MAX_DETECTOR_FRACTION of its range."""
    ch = R.channels[0]
    vlin = float(ch.cal.get('v_linear_max', np.inf))
    vb = np.arange(BIAS_SWEEP_V[0], BIAS_SWEEP_V[1] + 1e-9, BIAS_SWEEP_V[2])
    while True:
        vd = []
        print('Bias sweep %.2f - %.2f V (%d points, SDG off) ...' % (vb[0], vb[-1], len(vb)))
        for i, v in enumerate(vb):
            mod.dc.setParameters(channel=cfg.DC_CHANNEL, voltage=float(v), current=cfg.DC_CURRENT)
            time.sleep(BIAS_START_SETTLE_S if i == 0 else BIAS_SETTLE_S)
            vd.append(ch.dc.read()[0])
            if LIVE:
                LIVE.sweep_point(vb[:len(vd)], np.array(vd) - R.dark_v)
            if vd[-1] > MAX_DETECTOR_FRACTION * vlin:
                break
        if len(vd) == len(vb):
            break
        mod.dc.setParameters(channel=cfg.DC_CHANNEL, voltage=cfg.V_QUAD, current=cfg.DC_CURRENT)
        bt.ask('LOWER the light: the detector reached %.2f V at %.2f V bias (limit %.2f V = %.0f %% of its linear range).\n'
               'Lower it by about %.0f %%; the sweep then starts again.'
               % (vd[-1], vb[len(vd) - 1], MAX_DETECTOR_FRACTION * vlin, 100 * MAX_DETECTOR_FRACTION,
                  100 * (1 - 0.8 * MAX_DETECTOR_FRACTION * vlin / vd[-1])))
    vd = np.array(vd) - float(R.dark_v)
    fit = fit_bias_sweep(vb, vd)                           # only for V_pi (DC drift bends the curve)
    fit.update(bias_V=vb, v_net_V=vd)
    sm = np.convolve(vd, np.ones(3) / 3, mode='same')[1:-1]   # extremes from the data, 3-point smoothed
    imax, imin = int(np.argmax(sm)) + 1, int(np.argmin(sm)) + 1
    vmax, vmin = float(sm[imax - 1]), max(float(sm[imin - 1]), 0.0)
    fit['visibility'] = (vmax - vmin) / (vmax + vmin)
    fit['max_reached'] = 2 < imax < len(vd) - 3
    if not fit['max_reached']:
        bt.warn('the maximum of the modulator is at the end of the sweep (%.2f V) - visibility %.4f is a lower bound; '
                'extend BIAS_SWEEP_V if the modulator allows' % (vb[imax], fit['visibility']))
    half = 0.5 * (vmax + vmin)                             # coarse quadrature: the curve crosses the mid level
    cross = [vb[i] + (half - vd[i]) * (vb[i + 1] - vb[i]) / (vd[i + 1] - vd[i])
             for i in range(len(vd) - 1) if (vd[i] - half) * (vd[i + 1] - half) < 0]
    if not cross:
        q = cfg.V_QUAD
    elif QUADRATURE == 'lowest':
        q = min(cross)
    else:
        q = min(cross, key=lambda x: abs(x - cfg.V_QUAD))
    fit['v_quad_coarse'] = q
    fit['mid_level_V'] = half
    mod.dc.setParameters(channel=cfg.DC_CHANNEL, voltage=q, current=cfg.DC_CURRENT)
    print('Settling %g s at the coarse quadrature after the sweep ...' % POST_SWEEP_SETTLE_S)
    time.sleep(POST_SWEEP_SETTLE_S)
    if LIVE:
        LIVE.sweep_point(vb, vd, force=True)
        LIVE.sweep_result(fit, vb[imax], vb[imin])
    er = vmax / vmin if vmin > 0 else np.inf
    print('Modulator: max %.3f V at %.2f V, min %.4f V at %.2f V -> visibility %.4f (extinction %s), V_pi (DC) about '
          '%.2f V, coarse quadrature %.3f V' % (vmax, vb[imax], vmin, vb[imin], fit['visibility'],
                                                  '%.1f dB' % (10 * math.log10(er)) if np.isfinite(er) else '> 40 dB',
                                                  abs(vb[imax] - vb[imin]), q))
    return fit


def lock_quadrature(R, cfg, mod, b0, name='H2 search'):
    """Hard drive on: H2 power vs bias around b0, parabola -> the bias of the H2 null (exact quadrature)."""
    for _ in range(3):
        bs = b0 + np.linspace(-QUAD_SCAN_HALF_V, QUAD_SCAN_HALF_V, QUAD_SCAN_POINTS)
        bs = bs[(bs >= 0) & (bs <= MAX_BIAS_V)]
        p2 = []
        for b in bs:
            mod.dc.setParameters(channel=cfg.DC_CHANNEL, voltage=float(b), current=cfg.DC_CURRENT)
            time.sleep(QUAD_SETTLE_S)
            p2.append(tone_power_w(cfg, esa_span(R, cfg, 2 * TONE_HZ, read_dc=False), 2 * TONE_HZ)[0])
        a, b1, _ = np.polyfit(bs, p2, 2)
        bq = -b1 / (2 * a) if a > 0 else float(bs[int(np.argmin(p2))])
        if bs[0] < bq < bs[-1]:
            break
        b0 = float(np.clip(bq, bs[0] - QUAD_SCAN_HALF_V, bs[-1] + QUAD_SCAN_HALF_V))
    mod.dc.setParameters(channel=cfg.DC_CHANNEL, voltage=float(bq), current=cfg.DC_CURRENT)
    time.sleep(QUAD_SETTLE_S)
    if LIVE:
        LIVE.scan(bs, np.asarray(p2), bq, name)
    print('  quadrature (H2 null): bias %.3f V' % bq)
    return float(bq), {'bias_V': np.asarray(bs), 'h2_W': np.asarray(p2)}


def harmonics(R, cfg, mod, ref_dbm):
    """H1, H2, H3 in dBc on the ESA chain (all corrections) at one reference level."""
    ch = R.channels[0]
    am.set_ref_level(R, ref_dbm)
    out = {}
    for k in (1, 2, 3):
        s = esa_span(R, cfg, k * TONE_HZ)
        e = am.analyse_esa(cfg, ch, s, k * TONE_HZ, None)
        e['attenuation_db'] = s['attenuation_db']
        out[k] = (s, e)
        if e['overload'] > 0 or e['peak_dbm'] > ref_dbm - 3:
            bt.warn('ESA overload / tone within 3 dB of the reference level at %s: raise HARMONIC_REF_LEVEL_DBM or '
                    'lower the light' % rin._hz(k * TONE_HZ))
    h2 = out[2][1]
    print('  ref %+g dBm, att %g dB:  H1 %.2f dBc (%.1f dBm)   H2 %s   H3 %.2f dBc (SNR %.0f dB)'
          % (ref_dbm, out[1][1]['attenuation_db'], out[1][1]['tone_int_dbc'], out[1][1]['peak_dbm'],
             '%.2f dBc' % h2['tone_int_dbc'] if np.isfinite(h2['tone_int_dbc']) and h2['snr_db'] > 6 else 'below noise',
             out[3][1]['tone_int_dbc'], out[3][1]['snr_db']))
    return out


def bias_error(db1, db2, snr2, beta):
    """|d| from H2 / H1 (0 when H2 is in the noise)."""
    if not (np.isfinite(db2) and snr2 > 6):
        return 0.0
    return math.atan(10 ** ((db2 - db1) / 20) * jn(1, beta) / jn(2, beta))


def expected_range(beta, visibility, d):
    """H1 in dBc for +|d| and -|d| -> (central, half range)."""
    e = [20 * math.log10(modulation_depth(beta, visibility, s * d) / math.sqrt(2)) for s in (1, -1)]
    return 0.5 * (e[0] + e[1]), 0.5 * abs(e[0] - e[1])


def analyse(h, visibility):
    """Harmonics (dict k -> (span, esa result)) -> beta, |bias error|, true m and the detector error (+- range)."""
    db = {k: h[k][1]['tone_int_dbc'] for k in (1, 2, 3)}
    beta = beta_from_ratio(10 ** ((db[3] - db[1]) / 20))
    d = bias_error(db[1], db[2], h[2][1]['snr_db'], beta)
    expected, unc = expected_range(beta, visibility, d)
    return {'h1_dbc': db[1], 'h2_dbc': db[2], 'h3_dbc': db[3], 'beta': beta, 'bias_error_deg': math.degrees(d),
            'm_true': math.sqrt(2) * 10 ** (expected / 20), 'h1_expected_dbc': expected,
            'detector_error_dB': db[1] - expected, 'detector_error_unc_dB': unc}


# =============================================================================
def save(base, label, det, cfg, R, gen, fit, passes, res, small, log_idx, scans=None):
    scans = scans or {}
    kw = dict(compression='gzip', compression_opts=4, shuffle=True)
    ch = R.channels[0]
    with h5py.File(base + '_harmonic.h5', 'w') as h:
        h.attrs.update({'format': 'am harmonic calibration h5 v1', 'created': datetime.now().isoformat(), 'label': label,
                        'detector': det, 'tone_Hz': TONE_HZ, 'harmonic_drive_Vpp': HARMONIC_DRIVE_VPP,
                        'small_drive_Vpp': SMALL_DRIVE_VPP, 'detector_calibration': str(ch.cal['pd_text']),
                        'bias_tee_calibration': str(ch.cal['loss_text']), 'pd_output_ohm': ch.spec['pd_output_ohm'],
                        'settings_json': json.dumps({k: v for k, v in globals().items() if k.isupper()}, default=str)})
        g = h.create_group('results')
        for k, v in res.items():
            g.attrs[k] = v
        if gen:
            gg = h.create_group('generator')
            for k in ('v_pk_V', 'h2_dbc', 'h3_dbc'):
                gg.attrs[k] = gen[k]
            for k, s in gen['spans'].items():
                gg.create_dataset('H%d_dBm' % k, data=np.asarray(s['dbm'], float), **kw)
                gg.create_dataset('H%d_f_Hz' % k, data=s['f'], **kw)
        if fit:
            fg = h.create_group('bias_sweep')
            fg.create_dataset('bias_V', data=fit['bias_V'])
            fg.create_dataset('detector_V_net', data=fit['v_net_V'])
            for k in ('vpi', 'visibility', 'fit_rms_rel', 'v_quad_coarse', 'max_reached'):
                fg.attrs[k] = fit[k]
        for name, sc in scans.items():
            qg = h.create_group('quadrature_scans/' + name)
            qg.create_dataset('bias_V', data=sc['bias_V'])
            qg.create_dataset('h2_W', data=sc['h2_W'])
        for name, hh in list(passes.items()) + ([('small_drive', small)] if small else []):
            pg = h.create_group('spans/' + name)
            for k, (s, e) in hh.items():
                sg = pg.create_group('H%d' % k)
                sg.create_dataset('f_Hz', data=s['f'], **kw)
                sg.create_dataset('dBm', data=np.asarray(s['dbm'], float), **kw)
                for a in ('tone_int_dbc', 'tone_peak_dbc', 'peak_dbm', 'snr_db', 'v_dc', 'attenuation_db'):
                    sg.attrs[a] = e[a]
        h.create_dataset('log/console_log', data='\n'.join(R.tee.lines[log_idx:]), dtype=h5py.string_dtype('utf-8'))
    with open(base + '_summary.csv', 'w', newline='', encoding='utf-8') as fh:
        w = csv.writer(fh)
        w.writerow(['quantity', 'value'])
        for k, v in res.items():
            w.writerow([k, '%.6g' % v if isinstance(v, float) else v])
    with open(base + '_log.txt', 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(R.tee.lines[log_idx:]) + '\n')


def main():
    cfg, det = build_cfg()
    label = bt.safe_name(bt.ask_label(cfg.SAVE_FOLDER, DEFAULT_SAVE_LABEL + '_' + det, title='AM harmonic calibration')) \
        or 'unlabelled'
    folder = rin.prepare_label_folder(cfg, label)
    base = os.path.join(folder, pic.datetimestring())
    print('Harmonic calibration of %s at %s, drive %g Vpp (small drive %g Vpp)'
          % (det, rin._hz(TONE_HZ), HARMONIC_DRIVE_VPP, SMALL_DRIVE_VPP))
    R = rin.RinSetup(cfg)
    global LIVE
    mod = None
    gen = fit = small = None
    passes, scans = {}, {}
    try:
        ch = R.channels[0]
        R.prepare_dc_monitors()
        R.confirm_dc_block()
        bt.ask('BLOCK the laser (dark level of the detector).')
        R.dark_v = ch.dc.read()[0]
        bt.ask('UNBLOCK the laser.')
        mod = am.Modulator(cfg)                               # bias at V_QUAD, SDG off
        LIVE = LivePlot() if LIVE_PLOT else None
        if BIAS_SWEEP_V:
            set_light(R, cfg)
        if GENERATOR_CHECK:
            gen = generator_check(R, cfg, mod)
        q = cfg.V_QUAD
        if BIAS_SWEEP_V:
            fit = bias_sweep(R, cfg, mod)
            visibility, q = fit['visibility'], fit['v_quad_coarse']
        else:
            er = 10 ** (EXTINCTION_RATIO_DB / 10) if EXTINCTION_RATIO_DB else np.inf
            visibility = (er - 1) / (er + 1) if np.isfinite(er) else 1.0
            print('Visibility %.4f (EXTINCTION_RATIO_DB = %s)' % (visibility, EXTINCTION_RATIO_DB))
        print('\nHarmonics at %g Vpp:' % HARMONIC_DRIVE_VPP)
        set_drive(mod, cfg, HARMONIC_DRIVE_VPP, TONE_HZ)
        mod.on()
        am.set_ref_level(R, HARMONIC_REF_LEVEL_DBM)
        q, scans['before_harmonics'] = lock_quadrature(R, cfg, mod, q, 'before harmonics')
        if fit:
            res_dc = (ch.dc.read()[0] - R.dark_v) / fit['mid_level_V'] - 1     # at quadrature DC = mid level
            res_dc_note = ('worst case (all of it unmodulated light from a polarization change): %.2f dB'
                           % abs(20 * math.log10(1 + abs(res_dc))))
            print('  DC level at quadrature vs the bias sweep mid level: %+.1f %%  (%s)' % (100 * res_dc, res_dc_note))
            if abs(res_dc) > DC_CHECK_WARN:
                bt.warn('the DC level at quadrature differs by %+.1f %% from the bias sweep: laser power or polarization '
                        'into the modulator changed since the sweep - check the polarization and run again' % (100 * res_dc))
        for ref in (HARMONIC_REF_LEVEL_DBM, HARMONIC_REF_LEVEL_DBM + ATTEN_CHECK_DB):
            passes['ref_%+gdBm' % ref] = harmonics(R, cfg, mod, ref)
        results = [analyse(h, visibility) for h in passes.values()]
        res = dict(results[0])
        res['esa_distortion_check_dB'] = results[1]['h3_dbc'] - results[0]['h3_dbc'] - \
            (results[1]['h1_dbc'] - results[0]['h1_dbc'])
        res['visibility'] = visibility
        if gen:
            res['vpi_rf_V'] = math.pi * gen['v_pk_V'] / res['beta']
        print('\nSmall drive %g Vpp:' % SMALL_DRIVE_VPP)
        am.set_ref_level(R, HARMONIC_REF_LEVEL_DBM)
        q, scans['before_small_drive'] = lock_quadrature(R, cfg, mod, q, 'before small drive')
        h_lock = harmonics(R, cfg, mod, HARMONIC_REF_LEVEL_DBM)            # |d| right before the small drive
        d_s = bias_error(h_lock[1][1]['tone_int_dbc'], h_lock[2][1]['tone_int_dbc'], h_lock[2][1]['snr_db'], res['beta'])
        set_drive(mod, cfg, SMALL_DRIVE_VPP, TONE_HZ)
        am.set_ref_level(R, cfg.ESA_REF_LEVEL_DBM)
        s = esa_span(R, cfg, TONE_HZ)
        e = am.analyse_esa(cfg, ch, s, TONE_HZ, None)
        e['attenuation_db'] = s['attenuation_db']
        small = {1: (s, e)}
        exp_s, unc_s = expected_range(res['beta'] * SMALL_DRIVE_VPP / HARMONIC_DRIVE_VPP, visibility, d_s)
        res['small_h1_dbc'], res['small_expected_dbc'] = e['tone_int_dbc'], exp_s
        res['small_detector_error_dB'], res['small_detector_error_unc_dB'] = e['tone_int_dbc'] - exp_s, unc_s
        res['small_bias_error_deg'] = math.degrees(d_s)

        bt.banner('RESULT', 'detector %s on the ESA chain (output R %g ohm, %s)\n'
                  'beta %.4f rad, |bias error| %.2f deg (small drive %.2f deg), visibility %.4f%s\n'
                  'true modulation depth %.3f %% -> H1 expected %.2f dBc, measured %.2f dBc\n'
                  'DETECTOR AC/DC ERROR: %+.2f +- %.2f dB  (small drive: %+.2f +- %.2f dB)\n'
                  'ESA distortion check (H3 - H1 change with +%g dB attenuation): %+.2f dB (should be ~0)'
                  % (det, ch.spec['pd_output_ohm'], os.path.basename(str(ch.spec['pd_cal'])), res['beta'],
                     res['bias_error_deg'], res['small_bias_error_deg'], visibility,
                     ('\nRF V_pi %.3f V (generator %.3f V pk)' % (res['vpi_rf_V'], gen['v_pk_V'])) if gen else '',
                     100 * res['m_true'], res['h1_expected_dbc'], res['h1_dbc'], res['detector_error_dB'],
                     res['detector_error_unc_dB'], res['small_detector_error_dB'], res['small_detector_error_unc_dB'],
                     ATTEN_CHECK_DB, res['esa_distortion_check_dB']))
        if max(res['bias_error_deg'], res['small_bias_error_deg']) > 2.0:
            bt.warn('the bias drifted more than 2 deg from quadrature between the H2 null and the measurement - the '
                    '+- range is large; run again (let the modulator bias settle longer first)')
        if abs(res['esa_distortion_check_dB']) > 0.2:
            bt.warn('H3 changed with the ESA attenuation: the ESA adds distortion - raise HARMONIC_REF_LEVEL_DBM')
        if abs(res['detector_error_dB'] - res['small_detector_error_dB']) > 0.3:
            bt.warn('hard and small drive disagree by more than 0.3 dB: detector or ESA not linear at the hard drive, '
                    'or the SDG amplitude is not proportional')
        save(base, label, det, cfg, R, gen, fit, passes, res, small, 0, scans)
        if LIVE:
            LIVE.save(base + '_plot.png')
        print('Saved: %s_*  (harmonic.h5, summary.csv, log%s)' % (base, ', plot' if LIVE else ''))
    finally:
        if mod:
            mod.close()
        R.close()


if __name__ == '__main__':
    main()
