#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ESA comparison: the same signal from the SDG on both ESAs at once -> how much ESA_B (FSV30) reads differently from ESA_A
(FSW50), in dB, against frequency. Made for the parallel RIN runs, where the ratio of two chains contains this difference
(the FSV read 1.3 - 2.9 dB low at 500 - 700 Hz in the single-chain tests of 2026-11-11).

Wiring, AFG_CHANNELS = [1] (one SDG channel, both ESAs see the very same voltage; a generator error cancels):
    SDG CH1 -> BNC T -> cable 1 -> EF500 -> ESA_A
                     -> cable 2 -> EF500 -> ESA_B
    Short, equal cables. Below 10 MHz a cable is far shorter than the wavelength (~20 m), so a plain T is fine.
    Both ESAs hang on one node, so their input impedances do not show up.
AFG_CHANNELS = [1, 2] (each ESA from its own 50 ohm source, as from a 50 ohm detector in a RIN chain; 2026-11-15: real
detector signals gave a flat 0.35 - 0.55 dB more FSV - FSW than the T, likely the ESA input impedance):
    SDG CH1 -> cable 1 -> EF500 -> ESA_A,   SDG CH2 -> cable 2 -> EF500 -> ESA_B
    Two channels = two independent noise signals of the same settings; their level difference (and that of the cables)
    cancels in the swap pass, which here exchanges channel + cable + EF500 together.
The ESAs are DC-coupled (as in the RIN runs) only after the EF500 at each input is confirmed with 'yes'.

Two passes (SWAP_PASS): normal, then path 1 and path 2 exchanged between the ESAs (path = cable + its EF500, with two
channels also the SDG channel).
    normal  = ESA difference + path difference,   swapped = ESA difference - path difference
    -> ESA difference = mean of the two, path difference = half their difference.

Two measurements per pass:
    TONES  sine at TONE_FREQS_HZ, peak of an RMS / power-averaged trace (span TONE_SPAN_RBW x RBW): amplitude response.
    NOISE  SDG Gaussian noise, swept with NOISE_SEGMENTS exactly like a RIN run (RMS detector, power average, PSD =
           P / (NOISE_BW_FACTOR x RBW read back)), minus a background taken with the SDG output off: the quantity a RIN
           run uses, including any difference of the RBW filters. Not tested on the SDG: the script reads the noise
           settings back and stops if the SDG did not take them.

Run with  py -3 esa_comparison.py . Saves SAVE_FOLDER/<label>/<timestamp>_esa_comparison.h5 (+ .pdf/.png, _tones.csv,
_log.txt). ESA settings not set here (reference level, attenuation, sweep type, timeout, addresses) come from
rin_measurement.py, so the ESAs are set up as in a RIN run.

Do NOT run it while another script uses the FSW50, the FSV30 or the SDG (RIN scripts, bias_tee_characterization.py,
absolute_response_test.py): a second connection to the SDG mixes up the replies (CLAUDE.md rule 5).
"""

import json
import os
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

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

# --- the two ESAs (keys of rin_measurement.ESA_ADDRESSES); result = ESA_B - ESA_A in dB ---
ESA_A = 'FSW50'
ESA_B = 'FSV30'

# --- generator. AFG_LOAD = 50: the SDG shows the voltage over 50 ohm. One channel into the T (two 50 ohm inputs = 25 ohm):
# each ESA gets 2/3 of the shown voltage; two channels: each ESA gets the shown voltage (setting / expected level only) ---
AFG_IP = '192.168.1.101'
AFG_CHANNELS = [1, 2]               # [1] = one channel into a BNC T; [1, 2] = CH1 -> path 1 -> ESA_A, CH2 -> path 2 -> ESA_B
AFG_LOAD = 50
SETTLE_S = 0.3

# --- what to measure ---
SWAP_PASS = True                    # second pass with the two cable + EF500 paths exchanged between the ESAs
DO_TONES = True
DO_NOISE = True

# --- tones: power at each ESA input; well below the reference level (RIN: -10 dBm) ---
TONE_LEVEL_DBM = -30
_log_freqs = lambda a, b, n: [float('%.3g' % x) for x in np.logspace(a, b, n)]   # n log-spaced, 3 significant digits
TONE_FREQS_HZ = ([200, 300, 400, 500, 600, 700, 800]
                 + _log_freqs(3, 5, 21)[:-1]                   # 1 - 100 kHz: 10 per decade
                 + _log_freqs(5, 7, 41))                       # 100 kHz - 10 MHz: 20 per decade (68 tones in all)
TONE_RBW_HZ = [(1e5, 10), (np.inf, 100)]       # (below this frequency, RBW): as the RIN segments
TONE_SPAN_RBW = 20                  # span = this x RBW (at most 0.8 x the tone frequency: stays away from 0 Hz)
TONE_POINTS = 401                   # point spacing RBW / 20: the trace peak is within 0.01 dB of the tone
TONE_AVERAGES = 3

# --- noise: total power at each ESA input over NOISE_BANDWIDTH_HZ (PSD = total - 10 log10(bandwidth)) ---
NOISE_TOTAL_DBM = -30               # Gaussian crest: keep >= 15 dB below the reference level (-25 = the most at -10 dBm).
                                    # Level test 2026-11-15: -30 (3 runs), -25, then -35 (500 Hz - 1 kHz only ~9 dB above
                                    # the ESA background there)
NOISE_BANDWIDTH_HZ = 20e6           # SDG noise bandwidth (BANDSTATE ON); None = the SDG's own setting
# The noise sweeps repeat the ESA settings of a real RIN run, read from its h5 (config_json): ESA_SEGMENTS (start, stop, RBW,
# VBW, points per sweep), ESA_AVERAGES, SYNC_BLOCK_AVERAGES (lockstep blocks), ESA_REF_LEVEL_DBM, ESA_ATTEN_DB, ESA_SWEEP_TYPE.
# None = the settings below and in rin_measurement.py instead.
RIN_REFERENCE_H5 = (r'C:\Users\Group Login\Documents\Jeppe_Surrow\Measurements\RIN\Parallel'
                    r'\Amplified_pump_RIN_1_99_residual_VIGO_LA1509-B_mid-ir_window_ESA_FSW50_Keithley_2450_THG_PDA10A2_LA1509-B'
                    r'_ESA_FSV30_Keithley_2401_58.7deg_2095.6579nm\2026-11-13_17-02-01_rin_data.h5')
RIN_REFERENCE_KEYS = {'ESA_SEGMENTS': 'NOISE_SEGMENTS', 'ESA_AVERAGES': 'NOISE_AVERAGES', 'SYNC_BLOCK_AVERAGES': 'SYNC_BLOCK_AVERAGES',
                      'ESA_REF_LEVEL_DBM': 'ESA_REF_LEVEL_DBM', 'ESA_ATTEN_DB': 'ESA_ATTEN_DB', 'ESA_SWEEP_TYPE': 'ESA_SWEEP_TYPE'}
# used only with RIN_REFERENCE_H5 = None:
NOISE_SEGMENTS = [(500, 1e5, 10, 100, 9951),    # (start, stop, RBW, VBW, points; FSW / FSV take >= 101 points), as the
                  (1e5, 1e7, 100, 1e3, 99001)]  # RIN runs; split into sweeps of at most the FSV's 32001 points
NOISE_AVERAGES = base.ESA_AVERAGES  # as the RIN runs (rin_measurement.py, 20)
SYNC_BLOCK_AVERAGES = 2             # lockstep blocks of this many averages, as rin_measurement_parallel.py (0 = one sweep)
NOISE_BW_FACTOR = 1.065             # as CHANNELS noise_bw_factor in rin_measurement.py (Gaussian RBW filter)
MIN_ABOVE_BACKGROUND_DB = 10        # noise bins closer to the background on either ESA are left out
BINS_PER_DECADE = 20

# --- saving ---
SAVE_FOLDER = r'C:\Users\Group Login\Documents\Jeppe_Surrow\Characterization\ESA_comparison'
DEFAULT_SAVE_LABEL = 'FSV30_vs_FSW50'
SHOW_PLOTS = True


# =============================================================================
def build_cfg():
    g = {k: v for k, v in vars(base).items() if k.isupper()}           # ESA_REF_LEVEL_DBM, ESA_ATTEN_DB, ESA_SWEEP_TYPE, ...
    g.update({k: v for k, v in globals().items() if k.isupper()})       # the settings of this file win
    if g['RIN_REFERENCE_H5']:                                           # ... except what the reference RIN run used
        with h5py.File(g['RIN_REFERENCE_H5'], 'r') as hf:
            ref = json.loads(hf['config'].attrs['config_json'])
        missing = [k for k in g['RIN_REFERENCE_KEYS'] if k not in ref]
        if missing:
            raise ValueError('RIN_REFERENCE_H5 has no %s in its config' % ', '.join(missing))
        print('ESA settings of the noise sweeps from the RIN run %s:' % os.path.basename(g['RIN_REFERENCE_H5']))
        for k, mine in g['RIN_REFERENCE_KEYS'].items():
            g[mine] = [tuple(s) for s in ref[k]] if k == 'ESA_SEGMENTS' else ref[k]
            print('   %-20s = %s' % (mine, g[mine]))
    blk, navg = int(g['SYNC_BLOCK_AVERAGES'] or 0), int(g['NOISE_AVERAGES'])
    if blk < 0 or (blk and navg % blk):
        raise ValueError('SYNC_BLOCK_AVERAGES (%r) must be 0 or divide NOISE_AVERAGES (%d)' % (g['SYNC_BLOCK_AVERAGES'], navg))
    for k in ('ESA_A', 'ESA_B'):
        if g[k] not in rin.ESA_CLASSES or not g['ESA_ADDRESSES'].get(g[k]):
            raise ValueError('%s = %r: not an ESA with an address in rin_measurement.ESA_ADDRESSES' % (k, g[k]))
    if g['ESA_A'] == g['ESA_B']:
        raise ValueError('ESA_A and ESA_B must be two different ESAs')
    if g['TONE_LEVEL_DBM'] > g['ESA_REF_LEVEL_DBM'] - 10 or g['NOISE_TOTAL_DBM'] > g['ESA_REF_LEVEL_DBM'] - 15:
        raise ValueError('TONE_LEVEL_DBM / NOISE_TOTAL_DBM too close to the ESA reference level (%g dBm)' % g['ESA_REF_LEVEL_DBM'])
    return bt.config_from_globals(g)


def node_vpp(p_dbm):
    """Peak-to-peak voltage of a sine of p_dbm into 50 ohm."""
    return 2 * np.sqrt(2) * np.sqrt(50.0 * 1e-3 * 10 ** (p_dbm / 10))


def sdg_setting(v_node, cfg):
    """SDG amplitude to set (shown over 50 ohm with AFG_LOAD = 50) for v_node at each ESA input: through the T (two 50 ohm
    inputs = 25 ohm) 1.5 x, with one channel per ESA 1 x."""
    return 1.5 * v_node if (cfg.AFG_LOAD == 50 and len(cfg.AFG_CHANNELS) == 1) else 1.0 * v_node


def rbw_for(f):
    return next(r for lim, r in TONE_RBW_HZ if f < lim)


# =============================================================================
# Instruments
# =============================================================================
class Sdg:
    """The SDG6022X channel(s) of AFG_CHANNELS, all set alike; outputs OFF unless measuring."""

    def __init__(self, cfg):
        self.cfg, self.chs = cfg, ['C%d' % c for c in cfg.AFG_CHANNELS]
        if not 1 <= len(self.chs) <= 2 or len(set(self.chs)) != len(self.chs) or not set(cfg.AFG_CHANNELS) <= {1, 2}:
            raise ValueError('AFG_CHANNELS must be [1], [2], [1, 2] or [2, 1], got %r' % (cfg.AFG_CHANNELS,))
        vpp = sdg_setting(node_vpp(cfg.TONE_LEVEL_DBM), cfg)
        with bt.quiet():
            self.afg = pic.AFG_Siglent(IP_address=cfg.AFG_IP, channel=cfg.AFG_CHANNELS[0], frequency=cfg.TONE_FREQS_HZ[0],
                                       vpp=vpp, offset=0, load=cfg.AFG_LOAD)   # small sine: harmless whatever is connected
        self.off()
        self.idn = self.afg.instr.query('*IDN?').strip()
        self.readbacks = []

    def off(self):
        for c in self.cfg.AFG_CHANNELS:
            self.afg.output_status(channel=c, status='OFF')

    def on(self):
        for c in self.cfg.AFG_CHANNELS:
            self.afg.output_status(channel=c, status='ON')
        time.sleep(self.cfg.SETTLE_S)

    def readback(self, ch):
        reply = self.afg.instr.query('%s:BSWV?' % ch).strip()
        fields = reply.split(' ', 1)[-1].split(',')
        kv = dict(zip(fields[0::2], fields[1::2]))
        num = lambda s: float(''.join(c for c in s if c in '+-.0123456789eE') or 'nan')
        return reply, kv, num

    def sine(self, f, vpp):
        w = self.afg.instr.write
        for ch in self.chs:
            w('%s:OUTP LOAD,%s' % (ch, self.cfg.AFG_LOAD))                 # load first (see Lab_control.AFG_Siglent)
            w('%s:BSWV WVTP,SINE' % ch)
            w('%s:BSWV FRQ,%.6f' % (ch, f))
            w('%s:BSWV AMP,%g' % (ch, vpp))
            w('%s:BSWV OFST,+0' % ch)                                       # sign required (Lab_control.AFG_Siglent)
        time.sleep(self.cfg.SETTLE_S)
        replies = []
        for ch in self.chs:
            reply, kv, num = self.readback(ch)
            if (kv.get('WVTP') != 'SINE' or not np.isclose(num(kv.get('FRQ', 'nan')), f, rtol=1e-6)
                    or not np.isclose(num(kv.get('AMP', 'nan')), vpp, rtol=0.02) or abs(num(kv.get('OFST', 'nan'))) > 1e-3):
                raise RuntimeError('SDG read-back is not a %g Vpp sine at %s with 0 V offset: %s' % (vpp, rin._hz(f), reply))
            replies.append(reply)
        return ' | '.join(replies)

    def noise(self, stdev, bandwidth):
        w = self.afg.instr.write
        for ch in self.chs:
            w('%s:OUTP LOAD,%s' % (ch, self.cfg.AFG_LOAD))
            w('%s:BSWV WVTP,NOISE' % ch)
            w('%s:BSWV STDEV,%g' % (ch, stdev))
            w('%s:BSWV MEAN,+0' % ch)
            if bandwidth:                                # SDG6000X manual: noise bandwidth 1 mHz - 500 MHz
                w('%s:BSWV BANDSTATE,ON' % ch)
                w('%s:BSWV BANDWIDTH,%g' % (ch, bandwidth))
        time.sleep(self.cfg.SETTLE_S)
        return ' | '.join(self._check_noise(ch, stdev, bandwidth) for ch in self.chs)

    def _check_noise(self, ch, stdev, bandwidth):
        reply, kv, num = self.readback(ch)
        print('SDG noise read-back: %s' % reply)
        if kv.get('WVTP') != 'NOISE':
            raise RuntimeError('SDG did not switch to noise: %s' % reply)
        # The programming guide names the level STDEV in the parameter table but <variance> in the reply format: a level
        # that reads back wrong stops the run; one that is not in the reply only warns (the ESA difference does not need
        # the exact level - one channel reaches both ESAs, two channels are evened out by the swap pass; the background check guards the level)
        sd = kv.get('STDEV')
        if sd is None:
            bt.warn('SDG reply has no STDEV (%s) - cannot check the noise level, going on' % reply)
        elif not np.isclose(num(sd), stdev, rtol=0.02):
            raise RuntimeError('SDG noise STDEV reads %s, wanted %g V: %s' % (sd, stdev, reply))
        if 'MEAN' in kv and abs(num(kv['MEAN'])) > 1e-3:
            raise RuntimeError('SDG noise MEAN reads %s, wanted 0 V (DC into the EF500s): %s' % (kv['MEAN'], reply))
        if bandwidth and not np.isclose(num(kv.get('BANDWIDTH', 'nan')), bandwidth, rtol=0.02):
            bt.warn('SDG noise bandwidth reads %s, wanted %s - the noise PSD differs from the plan, the ESA difference '
                    'does not' % (kv.get('BANDWIDTH', 'not reported'), rin._hz(bandwidth)))
        return reply

    def close(self):
        for fn in (self.off, self.afg.CloseConnection):
            try:
                fn()
            except Exception as e:
                print('cleanup warning (SDG):', e)


class Esas:
    """ESA_A and ESA_B (rin_utils ESA classes: no reset). AC-coupled until the EF500s are confirmed."""

    def __init__(self, cfg):
        self.cfg, self.dc = cfg, False
        self.esa, self.coupling_at_start, self.state_at_start = {}, {}, {}
        for name in (cfg.ESA_A, cfg.ESA_B):
            e = rin.ESA_CLASSES[name](cfg.ESA_ADDRESSES[name], cfg.ESA_TIMEOUT_MS)
            self.esa[name] = e
            self.state_at_start[name] = e.snapshot()
            self.coupling_at_start[name] = e.get_coupling() if e.has_coupling else None
            if e.has_coupling:
                e.set_coupling('AC')
            print('ESA %s: %s (input found %s-coupled, AC until the EF500 is confirmed)' % (name, e.idn, self.coupling_at_start[name]))
        self.max_points = min(e.max_points for e in self.esa.values())

    def names(self):
        return list(self.esa)

    def dc_couple(self, msg):
        rin.confirm(msg + '\nBoth ESA inputs are switched to DC coupling (as in a RIN run).')
        for name, e in self.esa.items():
            if e.has_coupling:
                e.set_coupling('DC')
            e.setup(self.cfg)
            for err in e.errors():
                bt.warn('ESA %s reports: %s' % (name, err))
        self.dc = True

    def ac_couple(self):
        for e in self.esa.values():
            if e.has_coupling:
                e.set_coupling('AC')
        self.dc = False

    def sweep(self, f0, f1, rbw, vbw, npts, navg, block=0):
        """Same span on both, then both sweep at once -> {name: segment dict with 'f', 'dbm'}.
        block = k > 0: LOCKSTEP as rin_utils.RinSetup.measure - navg / k blocks of k averages (one INIT each), both ESAs start
        a block together, the next block waits for the slower one; the blocks are power-averaged here (= the mean of all
        navg sweeps). block = 0: one INIT of navg averages per ESA."""
        if not self.dc:
            raise RuntimeError('EF500 DC blocks not confirmed - refusing to measure')
        n_blocks = navg // block if block else 1
        out = {}
        for name, e in self.esa.items():
            out[name] = e.configure(f0, f1, rbw, vbw, npts, block or navg)
            out[name].update(averages=navg, sync_block_averages=block, sync_blocks=n_blocks)
            for err in e.errors():
                bt.warn('ESA %s reports: %s' % (name, err))
        parts = {name: [] for name in self.esa}
        with ThreadPoolExecutor(max_workers=len(self.esa)) as pool:
            for _ in range(n_blocks):
                futures = {name: pool.submit(e.acquire) for name, e in self.esa.items()}   # both start the block together
                for name, fut in futures.items():                                          # next block waits for the slower
                    tr = fut.result()
                    if len(tr) != npts:                  # a rejected SWE:POIN keeps the previous count: stop, do not mix grids
                        raise RuntimeError('ESA %s returned %d points, %d were set at %s - %s (rejected setting?)'
                                           % (name, len(tr), npts, rin._hz(f0), rin._hz(f1)))
                    parts[name].append(tr)
        for name, e in self.esa.items():
            s = out[name]
            p = np.asarray(parts[name], float)
            s['dbm'] = 10 * np.log10(np.mean(10 ** (p / 10.0), axis=0)) if len(p) > 1 else p[0]
            s['f'] = np.linspace(s['start_hz'], s['stop_hz'], len(s['dbm']))
            s['overload'] = e.overload()
            s['attenuation_db'] = float(e.instr.query('INP:ATT?'))
            if s['overload']:
                bt.warn('ESA %s overload (STAT:QUES:POW %s) at %s - %s: lower the level' % (name, s['overload'], rin._hz(f0), rin._hz(f1)))
        a, b = (out[n] for n in self.esa)
        if len(a['f']) != len(b['f']) or not np.allclose(a['f'], b['f'], rtol=1e-9, atol=0.05 * rbw):
            raise RuntimeError('the two ESAs swept different frequency grids at %s - %s' % (rin._hz(f0), rin._hz(f1)))
        return out

    def close(self):
        if self.cfg.ESA_AC_COUPLED_AT_EXIT:
            try:
                self.ac_couple()
            except Exception as e:
                print('cleanup warning (ESA):', e)


# =============================================================================
# Measurements
# =============================================================================
def measure_tones(cfg, sdg, esas):
    vpp = sdg_setting(node_vpp(cfg.TONE_LEVEL_DBM), cfg)
    names = esas.names()
    res = {'frequency_Hz': np.array(cfg.TONE_FREQS_HZ, float), 'sdg_vpp_set': vpp, 'sdg_readback': []}
    for n in names:
        for k in ('dBm', 'peak_Hz', 'rbw_Hz', 'attenuation_dB'):
            res['%s_%s' % (n, k)] = np.full(len(cfg.TONE_FREQS_HZ), np.nan)
    res['expected_dBm'] = 10 * np.log10((vpp / sdg_setting(1.0, cfg) / (2 * np.sqrt(2))) ** 2 / 50.0 / 1e-3)
    print('\nTONES: %.1f dBm expected at each ESA (SDG %g Vpp shown over 50 ohm, AFG_LOAD %s; %s, '
          'EF500 and cable loss not included)' % (res['expected_dBm'], vpp, cfg.AFG_LOAD,
                                                  'T into two 50 ohm inputs' if len(cfg.AFG_CHANNELS) == 1 else 'one channel per ESA'))
    print('   %9s  %10s  %10s  %8s' % ('f', names[0], names[1], '%s-%s' % (names[1], names[0])))
    sdg.sine(cfg.TONE_FREQS_HZ[0], vpp)
    sdg.on()
    try:
        for i, f in enumerate(cfg.TONE_FREQS_HZ):
            res['sdg_readback'].append(sdg.sine(f, vpp))
            rbw = rbw_for(f)
            span = min(cfg.TONE_SPAN_RBW * rbw, 0.8 * f)
            seg = esas.sweep(f - span / 2, f + span / 2, rbw, 10 * rbw, cfg.TONE_POINTS, cfg.TONE_AVERAGES)
            for n in names:
                s = seg[n]
                j = int(np.argmax(s['dbm']))
                res['%s_dBm' % n][i], res['%s_peak_Hz' % n][i] = s['dbm'][j], s['f'][j]
                res['%s_rbw_Hz' % n][i], res['%s_attenuation_dB' % n][i] = s['rbw_hz'], s['attenuation_db']
                if abs(s['f'][j] - f) > 2 * s['rbw_hz']:
                    bt.warn('ESA %s: highest point at %s, tone at %s - no tone found?' % (n, rin._hz(s['f'][j]), rin._hz(f)))
            a, b = res['%s_dBm' % names[0]][i], res['%s_dBm' % names[1]][i]
            print('   %9s  %7.2f dBm  %7.2f dBm  %+6.2f dB' % (rin._hz(f), a, b, b - a))
    finally:
        sdg.off()
    return res


def measure_noise(cfg, sdg, esas, on):
    """One pass over NOISE_SEGMENTS; on = SDG noise on, else output off (background).
    -> {name: (f, psd W/Hz, rbw, raw trace dBm as the ESA returned it)}."""
    names = esas.names()
    segs = rin.split_segments(cfg.NOISE_SEGMENTS, esas.max_points)
    f = {n: [] for n in names}
    psd = {n: [] for n in names}
    rbw = {n: [] for n in names}
    dbm = {n: [] for n in names}
    for f0, f1, r, v, npts in segs:
        seg = esas.sweep(f0, f1, r, v, npts, cfg.NOISE_AVERAGES, int(cfg.SYNC_BLOCK_AVERAGES or 0))
        for n in names:
            s = seg[n]
            f[n].append(s['f'])
            dbm[n].append(s['dbm'])
            psd[n].append(rin._dbm_to_w(s['dbm']) / (cfg.NOISE_BW_FACTOR * s['rbw_hz']))
            rbw[n].append(np.full(len(s['f']), s['rbw_hz']))
        print('   %s %s - %s done' % ('noise' if on else 'background', rin._hz(f0), rin._hz(f1)))
    return {n: (np.concatenate(f[n]), np.concatenate(psd[n]), np.concatenate(rbw[n]), np.concatenate(dbm[n])) for n in names}


def noise_pass(cfg, sdg, esas):
    stdev = sdg_setting(np.sqrt(50.0 * 1e-3 * 10 ** (cfg.NOISE_TOTAL_DBM / 10)), cfg)
    est = noise_time_estimate(cfg, esas)
    print('\nNOISE: %g dBm total at each ESA over %s (SDG STDEV %.4g V shown over 50 ohm); background first (SDG off)%s'
          % (cfg.NOISE_TOTAL_DBM, rin._hz(cfg.NOISE_BANDWIDTH_HZ) if cfg.NOISE_BANDWIDTH_HZ else 'the SDG bandwidth', stdev, est))
    sdg.off()
    bg = measure_noise(cfg, sdg, esas, on=False)
    readback = sdg.noise(stdev, cfg.NOISE_BANDWIDTH_HZ)
    sdg.on()
    try:
        sig = measure_noise(cfg, sdg, esas, on=True)
    finally:
        sdg.off()
    return {'signal': sig, 'background': bg, 'sdg_stdev_set': stdev, 'sdg_readback': readback}


def noise_time_estimate(cfg, esas):
    """The sweep plan (the sweep times are only known once the ESAs are configured)."""
    segs = rin.split_segments(cfg.NOISE_SEGMENTS, esas.max_points)
    blk = int(cfg.SYNC_BLOCK_AVERAGES or 0)
    return ' - %d sweeps of %d averages%s' % (len(segs), cfg.NOISE_AVERAGES,
                                             (' (lockstep, blocks of %d)' % blk) if blk else ' (one INIT each)')


def noise_difference(cfg, p, names):
    """Background-subtracted PSD of both ESAs, log-binned (linear means), -> (f_bin, B - A dB, usable mask)."""
    a, b = names
    f = p['signal'][a][0]
    net, ok = {}, np.ones(len(f), bool)
    for n in names:
        s, g = p['signal'][n][1], p['background'][n][1]
        net[n] = s - g
        ok &= s > g * 10 ** (cfg.MIN_ABOVE_BACKGROUND_DB / 10)
    fb, pa = rin.log_bin(f, np.where(ok, net[a], np.nan), cfg.BINS_PER_DECADE)
    _, pb = rin.log_bin(f, np.where(ok, net[b], np.nan), cfg.BINS_PER_DECADE)
    with np.errstate(divide='ignore', invalid='ignore'):
        d = 10 * np.log10(pb / pa)
    return fb, d


# =============================================================================
# Results
# =============================================================================
def combine(d_normal, d_swapped):
    """-> (ESA difference, path difference) in dB; without a swapped pass the ESA difference is the normal one."""
    if d_swapped is None:
        return d_normal, None
    return 0.5 * (d_normal + d_swapped), 0.5 * (d_normal - d_swapped)


def summarise(cfg, data, names):
    a, b = names
    out = {}
    if 'tones' in data['normal']:
        dn = data['normal']['tones']['%s_dBm' % b] - data['normal']['tones']['%s_dBm' % a]
        ds = (data['swapped']['tones']['%s_dBm' % b] - data['swapped']['tones']['%s_dBm' % a]) if 'swapped' in data and 'tones' in data['swapped'] else None
        out['tones'] = dict(frequency_Hz=data['normal']['tones']['frequency_Hz'], normal_dB=dn, swapped_dB=ds)
        out['tones']['esa_dB'], out['tones']['path_dB'] = combine(dn, ds)
    if 'noise' in data['normal']:
        fb, dn = noise_difference(cfg, data['normal']['noise'], names)
        ds = noise_difference(cfg, data['swapped']['noise'], names)[1] if 'swapped' in data and 'noise' in data['swapped'] else None
        out['noise'] = dict(frequency_Hz=fb, normal_dB=dn, swapped_dB=ds)
        out['noise']['esa_dB'], out['noise']['path_dB'] = combine(dn, ds)
    return out


def print_summary(cfg, res, names):
    a, b = names
    print('\n' + '=' * 78 + '\n%s - %s (dB)%s' % (b, a, ', mean of normal and swapped pass = ESA alone' if cfg.SWAP_PASS else ''))
    if 'tones' in res:
        t = res['tones']
        print('Tones:')
        for i, f in enumerate(t['frequency_Hz']):
            print('   %9s  ESA %+6.2f dB%s' % (rin._hz(f), t['esa_dB'][i],
                                              ('   (paths %+.2f dB)' % t['path_dB'][i]) if t['path_dB'] is not None else ''))
    if 'noise' in res:
        n = res['noise']
        print('Noise (median per decade, bins above the background):')
        for lo in 10.0 ** np.arange(2, 7):
            sel = (n['frequency_Hz'] >= lo) & (n['frequency_Hz'] < 10 * lo) & np.isfinite(n['esa_dB'])
            if sel.any():
                print('   %9s - %-9s  ESA %+6.2f dB%s' % (rin._hz(lo), rin._hz(10 * lo), np.median(n['esa_dB'][sel]),
                      ('   (paths %+.2f dB)' % np.nanmedian(n['path_dB'][sel])) if n['path_dB'] is not None else ''))
    print('=' * 78)


def make_plot(cfg, res, names, stamp, base_path):
    a, b = names
    panels = [k for k in ('tones', 'noise') if k in res]
    if not panels:
        return
    with plt.rc_context({'pdf.fonttype': 42, 'font.family': 'sans-serif', 'font.size': 9}):
        fig, axs = plt.subplots(len(panels), 1, figsize=(7.2, 3.0 * len(panels) + 0.6), sharex=True, squeeze=False)
        fig.patch.set_facecolor(bt.SURFACE)
        for ax, k in zip(axs[:, 0], panels):
            r = res[k]
            mk = dict(marker='o', ms=4, lw=1.0) if k == 'tones' else dict(lw=1.0)
            ax.semilogx(r['frequency_Hz'], r['normal_dB'], color=bt.CATEGORICAL[0], label='normal pass', **mk)
            if r['swapped_dB'] is not None:
                ax.semilogx(r['frequency_Hz'], r['swapped_dB'], color=bt.CATEGORICAL[1], label='swapped pass', **mk)
                ax.semilogx(r['frequency_Hz'], r['esa_dB'], color=bt.INK, lw=1.8, label='mean = ESA alone')
            ax.axhline(0, color=bt.INK2, lw=0.8, ls='--')
            ax.set_ylabel('%s - %s (dB)\n%s' % (b, a, 'tone peak' if k == 'tones' else 'noise PSD, background removed'))
            ax.legend(frameon=False, fontsize=8)
            bt._style_axes(ax)
        axs[0, 0].set_title('ESA comparison %s: same SDG signal on both (T, EF500 at each input)' % stamp, loc='left',
                            fontsize=9.5, color=bt.INK)
        axs[-1, 0].set_xlabel('Frequency (Hz)')
        fig.tight_layout()
        for ext in ('pdf', 'png'):
            fig.savefig(base_path + '_esa_comparison.' + ext, dpi=150, facecolor=fig.get_facecolor())
        print('Plot: %s_esa_comparison.pdf / .png' % base_path)
        if cfg.SHOW_PLOTS:
            plt.show()
        plt.close(fig)


def _gz(group, name, data):
    group.create_dataset(name, data=np.asarray(data, float), compression='gzip', compression_opts=4, shuffle=True)


def save(cfg, data, res, names, sdg, esas, label, stamp, base_path, tee):
    with h5py.File(base_path + '_esa_comparison.h5', 'w') as hf:
        hf.attrs.update(created=datetime.now().isoformat(timespec='seconds'), label=label, esa_a=names[0], esa_b=names[1],
                        difference='ESA_B - ESA_A in dB (%s - %s)' % (names[1], names[0]), sdg_idn=sdg.idn,
                        passes=json.dumps(list(data)),
                        method='normal: ESA + path difference; swapped: ESA - path difference; esa_dB = mean, path_dB = half the '
                               'difference. Noise PSD = P_trace / (NOISE_BW_FACTOR x RBW read back) minus the SDG-off background.')
        cg = hf.create_group('config')
        for k, v in vars(cfg).items():
            cg.attrs[k] = bt._attr(v)
        cg.attrs['config_json'] = json.dumps(vars(cfg), default=str, indent=1, sort_keys=True)
        eg = hf.create_group('esa')
        for n, e in esas.esa.items():
            g = eg.create_group(n)
            g.attrs.update(idn=e.idn, coupling_at_start=str(esas.coupling_at_start[n]),
                           state_at_start=json.dumps(esas.state_at_start[n]), settings_at_end=json.dumps(e.snapshot()))
        for pname, p in data.items():
            pg = hf.create_group('pass_' + pname)
            if 'tones' in p:
                tg = pg.create_group('tones')
                for k, v in p['tones'].items():
                    if k == 'sdg_readback':
                        tg.attrs['sdg_readback'] = json.dumps(v)
                    elif np.ndim(v):
                        _gz(tg, k, v)
                    else:
                        tg.attrs[k] = v
            if 'noise' in p:
                ng = pg.create_group('noise')
                ng.attrs.update(sdg_stdev_set_V=p['noise']['sdg_stdev_set'], sdg_readback=p['noise']['sdg_readback'],
                                unit='W/Hz at the ESA input (single-sided)')
                _gz(ng, 'frequency_Hz', p['noise']['signal'][names[0]][0])
                for n in names:
                    _gz(ng, '%s_dBm' % n, p['noise']['signal'][n][3])                 # raw traces, as the ESA returned them
                    _gz(ng, '%s_background_dBm' % n, p['noise']['background'][n][3])
                    _gz(ng, '%s_psd' % n, p['noise']['signal'][n][1])                 # = 10^(dBm/10) mW / (NOISE_BW_FACTOR x RBW)
                    _gz(ng, '%s_background_psd' % n, p['noise']['background'][n][1])
                    _gz(ng, '%s_rbw_Hz' % n, p['noise']['signal'][n][2])
        rg = hf.create_group('result')
        for k, r in res.items():
            g = rg.create_group(k)
            for kk, v in r.items():
                if v is not None:
                    _gz(g, kk, v)
        bt._write_provenance(hf)                         # environment + 'script' group (bias tee files, Lab_control.py)
        rin.write_sources(hf['script'], [os.path.abspath(__file__), os.path.join(bt._here, 'rin_utils.py'),
                                         os.path.join(bt._here, 'rin_measurement.py')])
        lg = hf.create_group('log')
        lg.create_dataset('console_log', data='\n'.join(tee.lines), dtype=h5py.string_dtype('utf-8'))
        lg.create_dataset('prompts', data=['[%s] %s' % pr for pr in bt.PROMPT_LOG], dtype=h5py.string_dtype('utf-8'))
    if 'tones' in res:
        t = res['tones']
        with open(base_path + '_tones.csv', 'w', encoding='utf-8') as fh:
            fh.write('frequency_Hz,%s_dBm_normal,%s_dBm_normal,normal_dB,swapped_dB,esa_dB,path_dB\n' % tuple(names))
            for i, f in enumerate(t['frequency_Hz']):
                row = [f, data['normal']['tones']['%s_dBm' % names[0]][i], data['normal']['tones']['%s_dBm' % names[1]][i],
                       t['normal_dB'][i], t['swapped_dB'][i] if t['swapped_dB'] is not None else np.nan, t['esa_dB'][i],
                       t['path_dB'][i] if t['path_dB'] is not None else np.nan]
                fh.write(','.join('%.6g' % x for x in row) + '\n')
    with open(base_path + '_log.txt', 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(tee.lines))
    print('Saved: %s_esa_comparison.h5%s / _log.txt' % (base_path, ' / _tones.csv' if 'tones' in res else ''))


def run_pass(cfg, sdg, esas, p):
    """Fills p as it goes, so a pass stopped half-way keeps what it measured."""
    if cfg.DO_TONES:
        p['tones'] = measure_tones(cfg, sdg, esas)
    if cfg.DO_NOISE:
        p['noise'] = noise_pass(cfg, sdg, esas)


# =============================================================================
def main():
    cfg = build_cfg()
    tee = bt.Tee()
    sdg = esas = None
    data, names = {}, [cfg.ESA_A, cfg.ESA_B]
    stamp = datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
    try:
        print('ESA comparison: %s (A) and %s (B), result B - A.  SDG CH%s, reference level %g dBm, attenuation %s'
              % (cfg.ESA_A, cfg.ESA_B, '+'.join(map(str, cfg.AFG_CHANNELS)), cfg.ESA_REF_LEVEL_DBM, 'auto' if cfg.ESA_ATTEN_DB is None else cfg.ESA_ATTEN_DB))
        label = bt.safe_name(bt.ask_label(cfg.SAVE_FOLDER, cfg.DEFAULT_SAVE_LABEL, title='ESA comparison')) or 'unlabelled'
        folder = os.path.join(cfg.SAVE_FOLDER, label)
        os.makedirs(folder, exist_ok=True)
        base_path = os.path.join(folder, stamp)
        bt.ask('Nothing else may use the %s, the %s or the SDG now (RIN scripts, bias_tee_characterization.py, '
               'absolute_response_test.py): stop them first.' % (cfg.ESA_A, cfg.ESA_B))
        sdg = Sdg(cfg)                                   # output OFF from here
        esas = Esas(cfg)                                 # AC-coupled from here
        if len(cfg.AFG_CHANNELS) == 1:
            bt.ask('WIRE (SDG output is OFF):\n'
                   '  SDG CH%d -> BNC T -> cable 1 -> EF500 -> %s input\n'
                   '                    -> cable 2 -> EF500 -> %s input\n'
                   'Two short cables of the same type and length.' % (cfg.AFG_CHANNELS[0], cfg.ESA_A, cfg.ESA_B))
        else:
            bt.ask('WIRE (SDG outputs are OFF), no T:\n'
                   '  SDG CH%d -> cable 1 -> EF500 -> %s input\n'
                   '  SDG CH%d -> cable 2 -> EF500 -> %s input\n'
                   'Two short cables of the same type and length.' % (cfg.AFG_CHANNELS[0], cfg.ESA_A, cfg.AFG_CHANNELS[1], cfg.ESA_B))
        esas.dc_couple('is an EF500 DC block directly at the input of BOTH ESAs (%s and %s)?' % (cfg.ESA_A, cfg.ESA_B))
        print('\n----- normal pass -----')
        data['normal'] = {}
        run_pass(cfg, sdg, esas, data['normal'])
        if cfg.SWAP_PASS:
            esas.ac_couple()
            if len(cfg.AFG_CHANNELS) == 1:
                bt.ask('SWAP THE PATHS (SDG output is OFF, ESAs AC-coupled):\n'
                       '  take cable 1 + its EF500 to %s, and cable 2 + its EF500 to %s.\n'
                       'Keep each EF500 on its own cable; the T stays on the SDG.' % (cfg.ESA_B, cfg.ESA_A))
            else:
                bt.ask('SWAP THE PATHS (SDG outputs are OFF, ESAs AC-coupled):\n'
                       '  take cable 1 + its EF500 (still on SDG CH%d) to %s, and cable 2 + its EF500 (still on SDG CH%d) to %s.\n'
                       'Keep each cable on its SDG channel and each EF500 on its cable.'
                       % (cfg.AFG_CHANNELS[0], cfg.ESA_B, cfg.AFG_CHANNELS[1], cfg.ESA_A))
            esas.dc_couple('is an EF500 DC block directly at the input of BOTH ESAs again?')
            print('\n----- swapped pass -----')
            data['swapped'] = {}
            run_pass(cfg, sdg, esas, data['swapped'])
    except rin.NotConfirmed as e:
        print('\n%s' % e)
    except KeyboardInterrupt:
        print('\nStopped (Ctrl+C).')
    except Exception:
        traceback.print_exc()
        bt.warn('stopped by the error above - what was measured so far is saved')
    finally:
        for x in (sdg, esas):
            if x is not None:
                x.close()
    if data.get('normal'):
        try:
            res = summarise(cfg, data, names)
            print_summary(cfg, res, names)
        except Exception:                                # the raw data are saved whatever the analysis does
            traceback.print_exc()
            bt.warn('analysis failed (error above) - saving the raw data without the result group')
            res = {}
        save(cfg, data, res, names, sdg, esas, label, stamp, base_path, tee)
        try:
            make_plot(cfg, res, names, stamp, base_path)
        except Exception as e:
            bt.warn('plot failed (%s) - the data are saved' % e)
    tee.close()


if __name__ == '__main__':
    main()
