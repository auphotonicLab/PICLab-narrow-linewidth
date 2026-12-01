#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Shared helpers for rin_measurement.py (same split as bias_tee_characterization.py / bias_tee_utils.py).

rin_measurement.py holds the settings and runs the session; everything that talks to the instruments,
converts the readings to optical power / RIN and saves them lives here.

Contents
--------
EsaFSW / EsaSSA       one averaged noise sweep (RMS detector, power average) of an ESA
DcMonitor             Keithley 2450 (LAN) or 2401 (RS-232) as 0 A / high-Z voltmeter - only reset when it is NOT
                      already in that state
RinSetup              the channels (PD + bias tee + ESA + Keithley), the safety prompts and one measurement
compute_rin           ESA trace + Keithley voltage -> optical power, optical noise PSD, RIN
run_measurement       one laser measurement, saved as h5 / csv / pdf / svg / log
load_background       laser-blocked traces of an earlier *_rin_data.h5 (so the laser need not be blocked every time)

Signal chain of one channel
    PD (50 ohm series output) -> bias tee -+- AC out -> DC block -> ESA (50 ohm, DC-coupled)
                                           +- DC out -> Keithley 2450 (0 A source, > 10 Gohm)
    DC: no current flows, the Keithley reads the OPEN-CIRCUIT (Hi-Z) PD voltage     V_dc = G R P_avg
    AC: the PD output resistor and the ESA input form a divider                      v_esa = v_oc r_in / (r_in + r_out)
    (G = transimpedance gain into Hi-Z [V/A], R = responsivity [A/W]; see compute_rin for the formulas.)
"""

import os
import csv
import math
import glob
import json
import time
import sys
import shutil
import hashlib
from datetime import datetime
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import matplotlib.pyplot as plt
import h5py

import bias_tee_utils as bt

pic = bt.pic
config_from_globals = bt.config_from_globals

Q_E = 1.602176634e-19             # elementary charge (C)
_trapz = getattr(np, 'trapezoid', None) or np.trapz

CHANNEL_DEFAULTS = dict(name='PD1', esa='FSW50', esa_ip='', keithley='2450', keithley_ip='', keithley_port='',
                        keithley_baud=None, pd_model='', wavelength_nm=None,     # '' / None: from ESA_ADDRESSES / KEITHLEY_ADDRESSES
                        responsivity_A_W=None, transimpedance_V_A=None, pd_output_ohm=50.0, pd_max_hiz_V=10.0,
                        dark_offset_V=0.0, ac_path_loss_db=0.0, noise_bw_factor=1.065, pd_cal='ask', bias_tee_cal='ask',
                        pd_cal_preselect='', bias_tee_cal_preselect='', response_cal='',
                        response_cal_nm=1550.0,        # wavelength the response_cal / pd_cal were measured at
                        responsivity_ratio=None)       # R(wavelength_nm) / R(wavelength of pd_cal) when they differ (None = unknown)


class NotConfirmed(Exception):
    """A safety question was not answered with the confirmation word."""


# =============================================================================
# Config / prompts
# =============================================================================

def _protected_by_series_r(cfg, spec):
    """True if the declared series resistor keeps a shorted DC port below half the inductor rating."""
    r = float(cfg.DC_PORT_SERIES_R_OHM)
    return r > 0 and spec['pd_max_hiz_V'] / (r + spec['pd_output_ohm']) < 0.5 * cfg.INDUCTOR_MAX_A


def validate_config(cfg):
    if not cfg.CHANNELS:
        raise ValueError('CHANNELS is empty')
    if len(cfg.CHANNELS) > len(bt.CATEGORICAL):
        raise ValueError('At most %d channels (one plot colour each)' % len(bt.CATEGORICAL))
    chans = []
    for spec in cfg.CHANNELS:
        unknown = set(spec) - set(CHANNEL_DEFAULTS)
        if unknown:
            raise ValueError('Unknown channel setting(s) %s; allowed: %s' % (sorted(unknown), sorted(CHANNEL_DEFAULTS)))
        full = dict(CHANNEL_DEFAULTS, **spec)
        if full['esa'] not in ESA_CLASSES:
            raise ValueError("Channel %s: esa must be one of %s, got %r" % (full['name'], list(ESA_CLASSES), full['esa']))
        if full['keithley'] not in DC_METERS:
            raise ValueError("Channel %s: keithley must be one of %s, got %r" % (full['name'], list(DC_METERS), full['keithley']))
        if not full['esa_ip']:                             # addresses: the channel's own, else the tables of rin_measurement.py
            full['esa_ip'] = (getattr(cfg, 'ESA_ADDRESSES', None) or {}).get(full['esa'], '')
        for key, val in ((getattr(cfg, 'KEITHLEY_ADDRESSES', None) or {}).get(full['keithley'], {})).items():
            if full.get(key) in ('', None):
                full[key] = val
        if not full['esa_ip']:
            raise ValueError('Channel %s: no address for ESA %s (ESA_ADDRESSES in rin_measurement.py)' % (full['name'], full['esa']))
        if full['keithley'] == '2450' and not full['keithley_ip']:
            raise ValueError('Channel %s: no address for Keithley 2450 (KEITHLEY_ADDRESSES in rin_measurement.py)' % full['name'])
        if bt.safe_name(full['name']) != full['name']:
            raise ValueError('Channel name %r must only contain letters, digits and . _ + -' % full['name'])
        chans.append(full)
    cfg.CHANNELS = chans                                   # with all defaults filled in (this is what gets saved)
    for key in ('name', 'esa_ip', 'keithley_ip', 'keithley_port'):
        vals = [c[key] for c in chans if c[key] or key == 'name']
        if len(set(vals)) != len(vals):
            raise ValueError('Every channel needs its own %s, got %s' % (key, vals))

    max_pts = max_sweep_points(cfg)                        # 100001 (FSW), 32001 (FSV): the lowest of the channels' ESAs
    if not 101 <= cfg.ESA_POINTS:                          # more than max_pts: the segment is split below
        raise ValueError('ESA_POINTS must be at least 101, got %r' % (cfg.ESA_POINTS,))
    segs = []
    for s in cfg.ESA_SEGMENTS:
        s = tuple(float(x) for x in s)
        if len(s) == 3:
            s += (10 * s[2],)                              # VBW default: 10 x RBW
        if len(s) == 4:
            s += (float(cfg.ESA_POINTS),)                  # points default: ESA_POINTS
        if len(s) != 5:
            raise ValueError('ESA_SEGMENTS entries are (start Hz, stop Hz, RBW Hz[, VBW Hz[, points]]), got %r' % (s,))
        segs.append(s[:4] + (int(round(s[4])),))
    if not segs:
        raise ValueError('ESA_SEGMENTS is empty')
    split = split_segments(segs, max_pts)
    if split != segs:
        print('NOTE: ESA_SEGMENTS split into sweeps of at most %d points (the limit of the ESAs in CHANNELS), same point '
              'spacing: %d -> %d segments.' % (max_pts, len(segs), len(split)))
        segs = split
    if cfg.N_MEASUREMENTS < 1:
        raise ValueError('N_MEASUREMENTS must be >= 1')
    blk = getattr(cfg, 'SYNC_BLOCK_AVERAGES', 0)
    if blk and (not isinstance(blk, int) or isinstance(blk, bool) or blk < 1 or cfg.ESA_AVERAGES % blk):
        raise ValueError('SYNC_BLOCK_AVERAGES must be 0 / None or a whole number that divides ESA_AVERAGES (%d), got %r'
                         % (cfg.ESA_AVERAGES, blk))
    for key in ('ASK_DC_BLOCK_EVERY_START', 'RESET_KEITHLEY_EVERY_START', 'BACKGROUND_EVERY_START', 'COMPARE_HIGHFINESSE',
                'HIGHFINESSE_DB_AVERAGING_CORRECTION'):
        if not isinstance(getattr(cfg, key), bool):
            raise ValueError('%s must be True or False, got %r' % (key, getattr(cfg, key)))
    for i, (f0, f1, rbw, vbw, npts) in enumerate(segs):
        if not (0 < f0 < f1 and rbw > 0 and vbw > 0):
            raise ValueError('ESA_SEGMENTS[%d] = %r: need 0 < start < stop and RBW, VBW > 0' % (i, segs[i]))
        if not 101 <= npts <= max_pts:
            raise ValueError('ESA_SEGMENTS[%d]: points must be 101 ... %d (the limit of the ESAs in CHANNELS: %s), got %d'
                             % (i, max_pts, ', '.join('%s %d' % (c['name'], ESA_CLASSES[c['esa']].max_points) for c in chans), npts))
        if i and f0 < segs[i - 1][1]:
            raise ValueError('ESA_SEGMENTS must be sorted and must not overlap (segment %d starts below the stop of %d)' % (i, i - 1))
        if rbw > f0 / 10.0:
            print('WARNING: segment %d: RBW %g Hz is more than 1/10 of the start frequency %g Hz - the 0 Hz (LO) peak and '
                  'the poor resolution will distort the low end.' % (i, rbw, f0))
        spacing = (f1 - f0) / (npts - 1)
        if spacing > 1.5 * rbw:
            print('NOTE: segment %d: points are %.3g Hz apart, RBW is %g Hz - narrow lines between the points can be missed '
                  '(more points or a wider RBW).' % (i, spacing, rbw))
    cfg.ESA_SEGMENTS = segs
    sr = getattr(cfg, 'SPLIT_RATIO', None)
    if sr is not None and not (isinstance(sr, (int, float)) and sr > 0):
        raise ValueError('SPLIT_RATIO must be a positive number (detector arm / other arm) or None, got %r' % (sr,))
    if cfg.COMPARE_HIGHFINESSE and not cfg.BINS_PER_DECADE:
        raise ValueError('COMPARE_HIGHFINESSE needs BINS_PER_DECADE > 0 (both RIN spectra are compared in the same bins)')
    src = getattr(cfg, 'HIGHFINESSE_SOURCE', 'file')
    if src not in ('python', 'file'):
        raise ValueError("HIGHFINESSE_SOURCE must be 'python' or 'file', got %r" % (src,))
    n_hf = getattr(cfg, 'HF_AVERAGES', None)
    if n_hf is not None and not (isinstance(n_hf, int) and n_hf >= 1):
        raise ValueError('HF_AVERAGES must be None (= as many as the ESA) or an integer >= 1, got %r' % (n_hf,))
    pms = getattr(cfg, 'POWER_METERS', None) or []
    for p in pms:
        missing = [k for k in ('name', 'serial', 'wavelength_nm') if not p.get(k)]
        unknown = set(p) - {'name', 'serial', 'wavelength_nm', 'n_read'}
        if missing or unknown:
            raise ValueError('POWER_METERS entries are dict(name=, serial=, wavelength_nm=[, n_read=]), got %r' % (p,))
        if bt.safe_name(p['name']) != p['name']:
            raise ValueError('Power meter name %r must only contain letters, digits and . _ + -' % p['name'])
    if len({p['name'] for p in pms}) != len(pms) or len({p['serial'] for p in pms}) != len(pms):
        raise ValueError('Every power meter needs its own name and serial, got %r' % (pms,))

    need = 1.2 * max(c['pd_max_hiz_V'] for c in chans) + 1.0
    if cfg.KEITHLEY_VLIM_V < need:
        raise ValueError('KEITHLEY_VLIM_V = %g V must be above %.1f V (1.2 x PD maximum + 1 V): an external voltage above '
                         'the limit makes the 2450 draw current.' % (cfg.KEITHLEY_VLIM_V, need))
    if cfg.BACKGROUND not in ('measure', 'none') and not os.path.isfile(cfg.BACKGROUND):
        raise ValueError("BACKGROUND must be 'measure', 'none' or the path of an earlier *_rin_data.h5, got %r" % (cfg.BACKGROUND,))
    for c in chans:
        if c['pd_cal'] is None and (c['responsivity_A_W'] is None or c['transimpedance_V_A'] is None):
            print('NOTE: channel %s: responsivity_A_W / transimpedance_V_A not set - RIN is still correct (both cancel), but '
                  'the optical powers%s cannot be given.'
                  % (c['name'], '' if c['transimpedance_V_A'] else ' and the shot-noise limit'))


def confirm(msg, word='yes'):
    """Safety question that needs the typed word (ENTER alone is not enough). Anything else raises NotConfirmed."""
    bt.PROMPT_LOG.append((datetime.now().isoformat(), msg))
    bt.banner('SAFETY CHECK', msg)
    ans = bt.prompt(">>> Type '%s' + ENTER to confirm (anything else aborts): " % word, beeps=3).strip().lower()
    print()
    bt.PROMPT_LOG.append((datetime.now().isoformat(), 'answer: %r' % ans))
    if ans != word:
        raise NotConfirmed('Not confirmed (answer %r) - nothing was switched, aborting.' % ans)


def ask_next(cfg, label, n):
    """After a series: None = quit and close the session, 'k' = quit and keep it, 'b' = new background,
    else (label, number of measurements) of the next series."""
    bt.banner('NEXT', "what now? (cabling unchanged - if you touch it, quit with q)\n"
              "ENTER      %d more with label '%s'\n"
              "<number>   that many more        <text>   new label\n"
              "b          measure the background again\n"
              "k          quit, KEEP the session (next start within %g h asks nothing)\n"
              "q          quit and CLOSE the session" % (n, label, cfg.SESSION_TIMEOUT_H))
    ans = bt.prompt('>>> ').strip()
    print()
    if ans.lower() in ('q', 'quit', 'exit'):
        return None
    if ans.lower() in ('k', 'b'):
        return ans.lower()
    if ans.isdigit():
        return label, max(int(ans), 1)
    return bt.safe_name(ans) or label, n


def _snapshot(instr, cmds):
    """Read back instrument settings (queries only; never changes anything)."""
    d = {}
    for c in cmds:
        try:
            d[c] = str(instr.query(c)).strip()
        except Exception as e:
            d[c] = '<query failed: %s>' % str(e).splitlines()[0][:80]
            try:
                instr.clear()
            except Exception:
                pass
    return d


def _hz(x):
    for lim, unit in ((1e6, 'MHz'), (1e3, 'kHz')):
        if x >= lim:
            return '%g %s' % (x / lim, unit)
    return '%g Hz' % x


# =============================================================================
# ESAs: one averaged noise sweep
# =============================================================================

class _Esa:
    """What the RIN measurement needs from an ESA. Detector RMS + POWER averaging, so the trace is true mean power
    in the RBW filter and no log-averaging correction is needed."""
    kind, min_freq_hz, has_coupling = '', 0.0, False
    max_points = 100001                                    # most sweep points per sweep (validate_config)
    queries = []

    def __init__(self, drv, timeout_ms):
        self.drv, self.instr = drv, drv.instr
        self.instr.timeout = timeout_ms
        self.idn = self.instr.query('*IDN?').strip()
        self.navg = 1

    def errors(self):
        """Empty the SCPI error queue -> list of messages (a rejected command shows up here)."""
        out = []
        for _ in range(20):
            try:
                e = self.instr.query('SYST:ERR?').strip()
            except Exception as ex:
                out.append('<SYST:ERR? failed: %s>' % str(ex).splitlines()[0][:80])
                break
            if e.split(',')[0].strip().lstrip('+-') in ('0', ''):
                break
            out.append(e)
        return out

    def snapshot(self):
        return _snapshot(self.instr, self.queries)

    def overload(self):
        return None


class EsaFSW(_Esa):
    """R&S FSW (spectrum mode). DC coupling is needed below ~10 MHz - the input must then be protected from DC."""
    kind, min_freq_hz, has_coupling = 'fsw', 10.0, True
    queries = ['*IDN?', 'INP:COUP?', 'INP:ATT?', 'INP:ATT:AUTO?', 'DISP:TRAC:Y:RLEV?', 'FREQ:STAR?', 'FREQ:STOP?', 'BAND?',
               'BAND:VID?', 'SWE:POIN?', 'SWE:COUN?', 'SWE:TIME?', 'SWE:TYPE?', 'DET?', 'DISP:TRAC1:MODE?', 'AVER:TYPE?',
               'CALC:UNIT:POW?']
    session_queries = ['INP:COUP?', 'INP:ATT?', 'DISP:TRAC:Y:RLEV?', 'FREQ:STAR?', 'FREQ:STOP?', 'BAND?', 'BAND:VID?',
                       'SWE:POIN?', 'SWE:COUN?', 'DET?', 'DISP:TRAC1:MODE?', 'AVER:TYPE?']

    def __init__(self, ip, timeout_ms):
        super().__init__(pic.ESA_RS_FSW50(IP_address=ip), timeout_ms)       # no reset, coupling untouched

    def get_coupling(self):
        return self.drv.GetCoupling()

    def set_coupling(self, coupling):
        self.drv.SetCoupling(coupling)
        got = self.get_coupling()
        if got != coupling:
            raise RuntimeError('ESA coupling is %s, wanted %s' % (got, coupling))

    def set_ref_level(self, dbm):
        self.instr.write('DISP:TRAC:Y:RLEV %g' % dbm)
        return float(self.instr.query('DISP:TRAC:Y:RLEV?'))

    def setup(self, cfg):
        """Everything that is the same for all segments."""
        w = self.instr.write
        w('INIT:CONT OFF')
        w('CALC:UNIT:POW DBM')
        w('DISP:TRAC:Y:RLEV %g' % cfg.ESA_REF_LEVEL_DBM)
        w('DISP:TRAC:Y 150DB')                              # display only: the noise trace is ~100 dB below the reference
        w('DISP:TRAC:Y:RPOS 100PCT')                        # level, without this the screenshot shows an empty grid
        w('INP:ATT:AUTO ON' if cfg.ESA_ATTEN_DB is None else 'INP:ATT %g' % cfg.ESA_ATTEN_DB)
        w('SWE:TYPE %s' % cfg.ESA_SWEEP_TYPE)
        w('SWE:TIME:AUTO ON')
        w('DET RMS')
        w('DISP:TRAC1:MODE AVER')
        w('AVER:TYPE POW')

    def configure(self, f0, f1, rbw, vbw, npts, navg):
        w, q = self.instr.write, self.instr.query
        self.navg = navg
        w('FREQ:STAR %.3f HZ' % f0)
        w('FREQ:STOP %.3f HZ' % f1)
        w('BAND %.3f HZ' % rbw)
        w('BAND:VID %.3f HZ' % vbw)
        w('SWE:POIN %d' % npts)
        w('SWE:COUN %d' % navg)                             # single sweep = navg sweeps, power-averaged
        return {'start_hz': float(q('FREQ:STAR?')), 'stop_hz': float(q('FREQ:STOP?')), 'rbw_hz': float(q('BAND?')),
                'vbw_hz': float(q('BAND:VID?')), 'sweep_time_s': float(q('SWE:TIME?'))}

    def acquire(self):
        self.instr.write('INIT')
        self.instr.query('*OPC?')                            # returns when all navg sweeps are done
        return np.array(self.instr.query_binary_values('FORM REAL,32;:TRAC? TRACE1'), float)

    def overload(self):
        """STATus:QUEStionable:POWer condition register (non-zero = RF / IF overload); None if it cannot be read."""
        try:
            return int(float(self.instr.query('STAT:QUES:POW:COND?')))
        except Exception:
            return None


class EsaFSV(EsaFSW):
    """R&S FSV30 (10 Hz - 30 GHz, pic.ESA_RS_FSV30): the FSW's SCPI, but at most 32001 sweep points per sweep. Not run on
    a real detector chain yet: the first run prints the ESA's error queue after every setting (ESA [..] reports: ...)."""
    kind, min_freq_hz, has_coupling = 'fsv', 10.0, True
    max_points = 32001

    def __init__(self, ip, timeout_ms):
        _Esa.__init__(self, pic.ESA_RS_FSV30(IP_address=ip), timeout_ms)    # no reset, coupling untouched


class EsaSSA(_Esa):
    """Siglent SSA3021X (starts at 9 kHz, no coupling command).  NOT TESTED on the instrument: the commands are from the
    SSA3000X programming guide; check the error messages printed at the first run."""
    kind, min_freq_hz, has_coupling = 'ssa', 9e3, False
    queries = ['*IDN?', ':FREQ:STAR?', ':FREQ:STOP?', ':DISP:WIND:TRAC:Y:SCAL:RLEV?', ':POW:ATT?', ':BWID?', ':BWID:VID?',
               ':UNIT:POW?', ':SWE:TIME?', ':DET:TRAC1:FUNC?', ':TRAC1:MODE?', ':AVER:TYPE?', ':AVER:TRAC1:COUN?']
    session_queries = [':FREQ:STAR?', ':FREQ:STOP?', ':DISP:WIND:TRAC:Y:SCAL:RLEV?', ':POW:ATT?', ':BWID?',
                       ':DET:TRAC1:FUNC?', ':TRAC1:MODE?', ':AVER:TYPE?', ':AVER:TRAC1:COUN?']

    def __init__(self, ip, timeout_ms):
        super().__init__(pic.ESA_SIGLENT(IP_address=ip, USB_interface=-1), timeout_ms)

    def setup(self, cfg):
        w = self.instr.write
        w(':INIT:CONT OFF')
        w(':UNIT:POW DBM')
        w(':DISP:WIND:TRAC:Y:SCAL:RLEV %g' % cfg.ESA_REF_LEVEL_DBM)
        w(':POW:ATT:AUTO ON' if cfg.ESA_ATTEN_DB is None else ':POW:ATT %g' % cfg.ESA_ATTEN_DB)
        w(':DET:TRAC1:FUNC AVER')                           # 'average' detector = RMS
        w(':TRAC1:MODE AVER')
        w(':AVER:TYPE POW')

    def configure(self, f0, f1, rbw, vbw, npts, navg):
        w, q = self.instr.write, self.instr.query
        self.navg = navg
        w(':FREQ:STAR %.3f Hz' % f0)
        w(':FREQ:STOP %.3f Hz' % f1)
        w(':BWID %.3f Hz' % rbw)
        w(':BWID:VID %.3f Hz' % vbw)
        w(':AVER:TRAC1:COUN %d' % navg)
        return {'start_hz': float(q(':FREQ:STAR?')), 'stop_hz': float(q(':FREQ:STOP?')), 'rbw_hz': float(q(':BWID?')),
                'vbw_hz': float(q(':BWID:VID?')), 'sweep_time_s': float(q(':SWE:TIME?'))}

    def set_ref_level(self, dbm):
        self.instr.write(':DISP:WIND:TRAC:Y:SCAL:RLEV %g' % dbm)
        return float(self.instr.query(':DISP:WIND:TRAC:Y:SCAL:RLEV?'))

    def acquire(self):
        self.instr.write(':AVER:TRAC1:CLE')
        for _ in range(self.navg):
            self.instr.write(':INIT:IMM')
            self.instr.query('*OPC?')
        return np.array([v for v in self.instr.query(':TRAC:DATA? 1').split(',') if v.strip() != ''], float)


ESA_CLASSES = {'FSW50': EsaFSW, 'FSV30': EsaFSV, 'SSA3021X': EsaSSA}     # CHANNELS 'esa' (address: ESA_ADDRESSES)
ESA_NAMES = dict(bt.RECEIVER_NAMES, fsv='FSV30 ESA')


def max_sweep_points(cfg):
    """Most points per sweep that every ESA of the channels can do (the segments are the same for all of them)."""
    return min(ESA_CLASSES[c['esa']].max_points for c in cfg.CHANNELS)

# SCPI that differs between the two Keithleys used as DC monitor (everything else is the same)
DC_METERS = {
    '2450': dict(vlim_query=':SOUR:CURR:VLIM?', smod_query=':OUTP:CURR:SMOD?', rsen_query=':SENS:VOLT:RSEN?',
                 measure_setup=(':SENS:VOLT:RANG:AUTO ON', ':SENS:VOLT:REL:STAT OFF', ':SENS:VOLT:AVER:STAT OFF',
                                ':SENS:VOLT:NPLC %(nplc)g'),
                 queries=['*IDN?', ':ROUT:TERM?', ':OUTP?', ':SOUR:FUNC?', ':SOUR:CURR?', ':SOUR:CURR:VLIM?',
                          ':OUTP:CURR:SMOD?', ':SENS:FUNC?', ':SENS:VOLT:NPLC?', ':SENS:VOLT:RANG:AUTO?',
                          ':SENS:VOLT:RANG?', ':SENS:VOLT:RSEN?'],
                 session_queries=[':ROUT:TERM?', ':OUTP?', ':SOUR:FUNC?', ':SOUR:CURR?', ':SOUR:CURR:VLIM?',
                                  ':OUTP:CURR:SMOD?', ':SENS:FUNC?', ':SENS:VOLT:NPLC?', ':SENS:VOLT:RANG:AUTO?',
                                  ':SENS:VOLT:RSEN?']),
    '2401': dict(vlim_query=':SENS:VOLT:PROT?', smod_query=':OUTP:SMOD?', rsen_query=':SYST:RSEN?',
                 measure_setup=(':SENS:VOLT:RANG:AUTO ON', ':SENS:AVER:STAT OFF', ':SENS:VOLT:NPLC %(nplc)g',
                                ':FORM:ELEM VOLT'),
                 queries=['*IDN?', ':ROUT:TERM?', ':OUTP?', ':SOUR:FUNC?', ':SOUR:CURR?', ':SENS:VOLT:PROT?',
                          ':OUTP:SMOD?', ':SOUR:CLE:AUTO?', ':SENS:FUNC?', ':SENS:VOLT:NPLC?', ':SENS:VOLT:RANG:AUTO?',
                          ':SENS:VOLT:RANG?', ':SYST:RSEN?'],
                 session_queries=[':ROUT:TERM?', ':OUTP?', ':SOUR:FUNC?', ':SOUR:CURR?', ':SENS:VOLT:PROT?',
                                  ':OUTP:SMOD?', ':SOUR:CLE:AUTO?', ':SENS:FUNC?', ':SENS:VOLT:NPLC?',
                                  ':SENS:VOLT:RANG:AUTO?', ':SYST:RSEN?']),
}


# =============================================================================
# Keithley 2450 as DC monitor - without a reset whenever possible
# =============================================================================

def serial_resource(port):
    """'COM3' / 3 / 'ASRL3::INSTR' -> 'ASRL3::INSTR'; '' = ask (lists the serial ports VISA sees)."""
    p = str(port).strip().upper()
    if not p:
        ports = sorted(bt.pyvisa.ResourceManager().list_resources('ASRL?*::INSTR'))
        if not ports:
            raise RuntimeError('No serial (ASRL / COM) ports found by VISA - is the RS-232-to-USB adapter plugged in?')
        ans = bt.prompt('Serial port of the Keithley 2401 (%s): ' % ', '.join('%d = %s' % (i + 1, q) for i, q in enumerate(ports)))
        if not (ans.strip().isdigit() and 0 < int(ans) <= len(ports)):
            raise SystemExit('No serial port chosen, aborted.')
        return ports[int(ans) - 1]
    if p.startswith('ASRL'):
        return p
    return 'ASRL%s::INSTR' % p.replace('COM', '')


class Keithley2401:
    """Keithley 2400-series SourceMeter (the 2401, 20 V / 1 A) over RS-232, with the methods DcMonitor uses of the
    2450 driver. Baud rate and terminator are found from the *IDN? reply (BAUD first, then the 2400's other rates);
    set them on the 2401 under MENU -> COMMUNICATION -> RS-232 (8 data bits, no parity, no flow control)."""
    BAUDS = (9600, 19200, 38400, 57600, 4800, 2400)

    def __init__(self, port, baud=9600):
        self.resource = serial_resource(port)
        self.instr = bt.pyvisa.ResourceManager().open_resource(self.resource)
        i = self.instr
        try:
            from pyvisa import constants as vc
            i.data_bits, i.parity, i.stop_bits, i.flow_control = 8, vc.Parity.none, vc.StopBits.one, vc.ControlFlow.none
        except Exception:
            pass
        i.timeout = 5000
        reply = b''
        bauds = [int(baud)] + [x for x in self.BAUDS if x != int(baud)]
        for b in bauds:
            i.baud_rate = b
            i.write_raw(b'\r\n\r')                        # ends whatever a wrong baud rate left in its input
            self._drain()
            i.write_raw(b'*IDN?\r\n\r')                   # ends the command for CR, LF, CR+LF and LF+CR alike
            reply = self._read_all(1.5)
            if b'KEITHLEY' in reply.upper():
                self.baud = b
                break
        else:
            raise RuntimeError('Keithley 2401 does not answer on %s (tried %s baud). RS-232 selected on the 2401 '
                               '(MENU -> COMMUNICATION), cable / adapter, COM port?' % (self.resource, ', '.join(map(str, bauds))))
        end = reply.rstrip(b' ')[-2:]
        term = '\r\n' if end == b'\r\n' else '\n\r' if end == b'\n\r' else ('\r' if end.endswith(b'\r') else '\n')
        i.write_termination, i.read_termination = term, term[-1]
        self.idn = reply.decode(errors='replace').strip()
        self._drain()
        self.instr.write('*CLS')
        if self.baud != int(baud):
            print('Keithley 2401 answers at %d baud (setting: %d baud).' % (self.baud, int(baud)))

    def _drain(self):
        time.sleep(0.1)
        try:
            n = self.instr.bytes_in_buffer
            if n:
                self.instr.read_bytes(n)
        except Exception:
            pass

    def _read_all(self, wait_s):
        """Everything that arrives within wait_s (no terminator needed)."""
        out, t_end = b'', time.time() + wait_s
        while time.time() < t_end:
            time.sleep(0.1)
            try:
                n = self.instr.bytes_in_buffer
                if n:
                    out += self.instr.read_bytes(n)
                    if out.endswith((b'\r', b'\n')) and b'KEITHLEY' in out.upper():
                        time.sleep(0.05)
                        n = self.instr.bytes_in_buffer
                        return out + (self.instr.read_bytes(n) if n else b'')
            except Exception:
                pass
        return out

    def SetHighZVoltmeter(self, vlim=20, nplc=1.0):
        """*RST, then at once the high-Z output-off state (the 2400's default NORMAL is a 0 V source = a near short on
        the bias tee DC port), 0 A source, voltage measurement. Output left OFF; SwitchOn() afterwards."""
        w = self.instr.write
        w('*RST')
        w('*CLS')
        w(':OUTP:SMOD HIMP')                               # output relay opens when the output is off
        w(':SOUR:CLE:AUTO OFF')                            # no automatic output-off after each reading
        w(':SOUR:FUNC CURR')
        w(':SOUR:CURR:MODE FIX')
        w(':SOUR:CURR:RANG MIN')
        w(':SOUR:CURR:LEV 0')
        w(':SENS:FUNC:CONC OFF')
        w(':SENS:FUNC "VOLT"')
        w(':SENS:VOLT:PROT %g' % vlim)                     # voltage compliance (2401: max 21 V)
        w(':SENS:VOLT:RANG:AUTO ON')
        w(':SENS:VOLT:NPLC %g' % nplc)
        w(':SYST:RSEN OFF')                                # 2-wire
        w(':FORM:ELEM VOLT')
        self.AssertHighZ()

    def AssertHighZ(self):
        """Raises if the 2401 is not sourcing 0 A with the HIGH-Z output-off state."""
        func = self.instr.query(':SOUR:FUNC?').strip().upper()
        amps = float(self.instr.query(':SOUR:CURR?'))
        offstate = self.instr.query(':OUTP:SMOD?').strip().upper()
        if not func.startswith('CURR') or amps != 0.0 or not offstate.startswith('HIMP'):
            raise RuntimeError('Keithley 2401 is NOT in 0 A high-impedance mode (SOUR:FUNC=%s, SOUR:CURR=%g, off-state=%s)'
                               % (func, amps, offstate))

    def SwitchOn(self):
        self.instr.write(':OUTP ON')

    def SwitchOff(self):
        """Output off; with the HIGH-Z output-off state (AssertHighZ) the output relay opens."""
        self.instr.write(':OUTP OFF')

    def GetMeas(self):
        return float(self.instr.query(':READ?').split(',')[0])

    def CloseConnection(self):
        self.instr.close()


class DcMonitor:
    """Keithley 2450 (LAN) or 2401 (RS-232, keithley='2401') on the bias tee DC port: 0 A source = > 10 Gohm voltmeter.
    The 2401 is handled exactly like the 2450 below; only its SCPI commands differ (DC_METERS).

    The only dangerous moment is the *RST (the default output-off state is a 0 V source = near short on the 9 mA
    inductor).  So the state is READ at every start and the reset (with its unplug question) is skipped when the 2450
    already is a 0 A / high-Z voltmeter: the banana cables then stay plugged in.  The script never switches the output
    off and never resets at exit, so every start after the first one finds the 2450 ready - also in a new session."""

    def __init__(self, cfg, spec):
        self.cfg, self.name, self.spec = cfg, spec['name'], spec
        self.model = spec.get('keithley', '2450')
        m = DC_METERS[self.model]
        self.queries, self.session_queries = m['queries'], m['session_queries']
        if self.model == '2401':
            self.k = Keithley2401(spec.get('keithley_port', ''), spec.get('keithley_baud') or 9600)   # *IDN? only
            print('Keithley 2401 [%s] on %s, %d baud' % (self.name, self.k.resource, self.k.baud))
        else:
            with bt.quiet():                               # Lab_control prints 'is alive' + IDN
                self.k = pic.DC_KEITHLEY_2450(channel=21, GPIB_interface=-1, IP_address=spec['keithley_ip'])   # *IDN? / :OUTP? only
        self.instr = self.k.instr
        self.idn = self.instr.query('*IDN?').strip()
        self.state_at_start = _snapshot(self.instr, self.session_queries)     # as found, for the session check
        self.was_reset = False

    def highz_problems(self):
        """Everything that is not '0 A source, high-Z output-off state, 2-wire voltage measurement' (queries only)."""
        bad = []

        def check(cmd, ok, text):
            try:
                reply = self.instr.query(cmd).strip().upper()
                if not ok(reply):
                    bad.append('%s (%s -> %s)' % (text, cmd, reply))
            except Exception as e:
                bad.append('%s (%s failed: %s)' % (text, cmd, str(e).splitlines()[0][:60]))
                try:
                    self.instr.clear()
                except Exception:
                    pass
        m = DC_METERS[self.model]
        check(':SOUR:FUNC?', lambda r: r.startswith('CURR'), 'source function is not CURRENT')
        check(':SOUR:CURR?', lambda r: float(r) == 0.0, 'source current is not 0 A')
        check(m['vlim_query'], lambda r: float(r) >= self.cfg.KEITHLEY_VLIM_V - 1e-3,
              'voltage limit is below %g V' % self.cfg.KEITHLEY_VLIM_V)
        check(m['smod_query'], lambda r: r.startswith('HIMP'), 'output-off state is not HIGH-Z')
        check(':SENS:FUNC?', lambda r: 'VOLT' in r, 'measure function is not VOLTAGE')
        check(m['rsen_query'], lambda r: r in ('0', 'OFF'), '4-wire sense is on')
        if self.model == '2401':
            check(':SOUR:CLE:AUTO?', lambda r: r in ('0', 'OFF'), 'automatic output-off is on')
        return bad

    def prepare(self, force_reset=False, why_forced=''):
        """force_reset: reset even if the 2450 is in high-Z mode (RESET_KEITHLEY_EVERY_START).
        Without it the reset (and its unplug question) only happens when the 2450 is NOT in high-Z mode - and then
        ALWAYS: that is the one case in which the question protects the bias tee."""
        cfg = self.cfg
        bad = self.highz_problems()
        if not bad and not force_reset:
            bt.detail('Keithley [%s]: already a 0 A / high-Z voltmeter -> not reset, cables stay connected.' % self.name)
        else:
            if bad:
                why = 'is NOT in high-Z voltmeter mode:\n' + '\n'.join('      - ' + b for b in bad)
            else:
                why = 'is reset to a known state (%s).' % why_forced
            if _protected_by_series_r(cfg, self.spec):
                print('Keithley [%s] %s\n  -> reset now. The %g ohm series resistor (DC_PORT_SERIES_R_OHM) keeps this '
                      'harmless, the cables stay connected.' % (self.name, why, cfg.DC_PORT_SERIES_R_OHM))
            else:
                bt.ask('UNPLUG the banana cables from the bias tee DC port now.\n'
                       'Keithley [%s] %s\n'
                       'Its reset (*RST) briefly makes it a near short, which would overload the bias tee inductor.'
                       % (self.name, why))
            with bt.quiet():
                self.k.SetHighZVoltmeter(vlim=cfg.KEITHLEY_VLIM_V, nplc=cfg.KEITHLEY_NPLC)    # *RST + configure + AssertHighZ
            self.was_reset = True
            if cfg.KEITHLEY_STORE_POWER_ON:
                self.instr.write('*SAV 0')
                self.instr.write(':SYST:POS SAV0')
                bt.detail('Keithley [%s]: high-Z voltmeter setup stored as power-on state (*SAV 0, :SYST:POS SAV0).' % self.name)
        for cmd in DC_METERS[self.model]['measure_setup']:  # measurement-only settings: no effect on the impedance;
            self.instr.write(cmd % {'nplc': cfg.KEITHLEY_NPLC})   # no reset = clear a filter / offset left on by others
        self.k.AssertHighZ()
        with bt.quiet():
            self.k.SwitchOn()                              # 0 A source ON = voltmeter; stays on from now on
        err = _snapshot(self.instr, [':SYST:ERR?'])[':SYST:ERR?']
        if not err.lstrip('+-').startswith('0'):
            bt.warn('Keithley [%s] reports: %s' % (self.name, err))
        try:
            terminals = self.instr.query(':ROUT:TERM?').strip()
        except Exception:
            terminals = '?'
        bt.detail('Keithley [%s] terminals in use: %s' % (self.name, terminals))
        if self.was_reset and not _protected_by_series_r(cfg, self.spec):
            bt.ask('RECONNECT the bias tee DC output to the Keithley HI / LO (%s terminals).\n'
                   'Keithley [%s] is now a 0 A / high-Z voltmeter.' % (terminals, self.name))

    def read(self, n=None):
        """Mean and standard deviation of n readings (V). High-Z state is asserted first."""
        self.k.AssertHighZ()
        if int(self.instr.query(':OUTP?')) != 1:           # somebody pressed OUTPUT: 0 A source back on (still high-Z)
            self.k.SwitchOn()
        vals = np.array([self.k.GetMeas() for _ in range(n or self.cfg.KEITHLEY_NREAD)], float)
        v = float(np.mean(vals))
        if abs(v) > self.spec['pd_max_hiz_V'] + 1.0:
            raise RuntimeError('Keithley [%s] reads %.2f V - above any PD level. Cables not connected to the bias tee DC '
                               'port (an open input drifts to the voltage limit) or wrong terminals?' % (self.name, v))
        return v, float(np.std(vals))

    def snapshot(self):
        return _snapshot(self.instr, self.queries)


# =============================================================================
# Optical power meters (optional: POWER_METERS, e.g. the THG fibre output)
# =============================================================================

def _watts(w):
    """1.83e-05 -> '18.3 uW'."""
    if w is None or not np.isfinite(w):
        return 'n/a'
    for unit, scale in (('W', 1.0), ('mW', 1e-3), ('uW', 1e-6), ('nW', 1e-9)):
        if abs(w) >= scale:
            return '%.4g %s' % (w / scale, unit)
    return '%.4g pW' % (w / 1e-12)


class PowerMeter:
    """Thorlabs power meter (TLPM driver, Lab_control.PM100USB) found by its serial number. Not part of a chain: it
    monitors other light (e.g. the THG fibre output, for the pump depletion). Read like the Keithleys: before and after
    every segment, n_read readings each (mean, std). A failed reading stores NaN and warns - it never stops a measurement."""

    def __init__(self, spec):
        self.name, self.serial = spec['name'], spec['serial']
        self.wavelength_nm = float(spec['wavelength_nm'])
        self.n_read = int(spec.get('n_read') or 20)
        self.read_time_s = None
        try:
            self.pm = pic.PM100USB(lambda0=self.wavelength_nm, PM_name=self.serial)     # prints model + calibration date
        except Exception as e:
            raise RuntimeError('Power meter [%s] (serial %s) not found or not opened (%s: %s).\n'
                               'Is it plugged in (USB), and is the Thorlabs power meter software CLOSED (it holds the '
                               'device)? To measure without it: POWER_METERS = [].'
                               % (self.name, self.serial, type(e).__name__, e)) from None
        # The wavelength reads back as 200 nm (the sensor minimum) until the first measurement after it was set, then as
        # set (2026-11-12, PM101U; the power matched 700 nm all along): set it again, take the settling readings, then
        # check the read-back, so the stored wavelength is the one in use.
        from ctypes import c_double, c_int16, byref, create_string_buffer
        t = self.pm.PDinstr
        t.setWavelength(c_double(self.wavelength_nm))
        for _ in range(self.n_read):                                # the first readings after opening are off (23.6
            self.pm.GetPower()                                      # instead of 20.7 uW): thrown away
        w = c_double()
        t.getWavelength(c_int16(0), byref(w))                       # 0 = TLPM_ATTR_SET_VAL
        if abs(w.value - self.wavelength_nm) > 0.5:
            self.pm.closeConnection()
            raise RuntimeError('Power meter [%s]: wavelength %g nm set, but it reads back %g nm (outside the sensor range?)'
                               % (self.name, self.wavelength_nm, w.value))
        self.sensor = ''
        try:
            name, snr, msg = create_string_buffer(1024), create_string_buffer(1024), create_string_buffer(1024)
            t.getSensorInfo(name, snr, msg, byref(c_int16()), byref(c_int16()), byref(c_int16()))
            self.sensor = '%s %s' % (name.value.decode(), snr.value.decode())
        except Exception:
            pass
        print('Power meter [%s]: serial %s, sensor %s, wavelength %g nm (read back), %d readings per value'
              % (self.name, self.serial, self.sensor or '?', w.value, self.n_read))

    def read(self):
        """-> (mean W, std W, time) of n_read readings; NaN if the reading failed."""
        t = datetime.now().isoformat(timespec='milliseconds')
        t0 = time.time()
        try:
            vals = np.array([self.pm.GetPower() for _ in range(self.n_read)], float)
        except Exception as e:
            bt.warn('power meter [%s] reading failed (%s) - NaN stored, the RIN measurement goes on' % (self.name, e))
            return float('nan'), float('nan'), t
        if self.read_time_s is None:
            self.read_time_s = time.time() - t0
            bt.detail('  power meter [%s]: %d readings take %.2f s' % (self.name, self.n_read, self.read_time_s))
        return float(np.mean(vals)), float(np.std(vals)), t

    def close(self):
        self.pm.closeConnection()


# =============================================================================
# AC path calibration (bias tee + DC block)
# =============================================================================

def load_tee_loss_h5(path):
    """AC path loss of bias tee + DC block from a stage-2 file of bias_tee_characterization.py.

    loss(f) [dB, positive] = P('ref direct', 0 V) - mean over the DC levels of P('tee+EF500')  -> (f_Hz, loss_dB)"""
    ref, tees = None, []
    with h5py.File(path, 'r') as hf:
        for key in hf['sweeps']:
            g = hf['sweeps'][key]
            group = str(g.attrs.get('sweep_group', ''))
            if group == 'ref_dc' and abs(float(g.attrs.get('offset_V', 0.0))) < 1e-12:
                ref = (g['frequency_Hz'][()], g['p_dbm'][()])
            elif group == 'tee_block':
                tees.append(g['p_dbm'][()])
    if ref is None or not tees:
        raise ValueError("%s: need the sweep groups 'ref_dc' (0 V) and 'tee_block' - use the stage 2 file of a "
                         "STAGES_TO_RUN = [1, 2] run" % path)
    tees = np.array(tees, float)
    ok = np.isfinite(ref[1]) & np.isfinite(tees).any(axis=0)
    loss = ref[1][ok] - np.nanmean(tees[:, ok], axis=0)
    return ref[0][ok], loss


def ac_path_loss_by_level(path):
    """Stage-2 h5 file -> (function (f_Hz, dc_V) -> loss in dB, DC levels at the tee port [V], description).

    As ac_path_loss, but the loss at the DC level of the detector instead of the mean over the levels: it depends on the
    DC level below ~1 kHz (X7R AC capacitor). Each level is interpolated in log(f) over its own measured frequencies
    (held constant outside), then linearly between the levels (held constant outside). Needs 'expected_tee_dc_V'."""
    ref, tees = None, []
    with h5py.File(path, 'r') as hf:
        for key in hf['sweeps']:
            g = hf['sweeps'][key]
            group = str(g.attrs.get('sweep_group', ''))
            if group == 'ref_dc' and abs(float(g.attrs.get('offset_V', 0.0))) < 1e-12:
                ref = (g['frequency_Hz'][()], g['p_dbm'][()])
            elif group == 'tee_block':
                tees.append((float(g.attrs.get('expected_tee_dc_V', np.nan)), g['p_dbm'][()]))
    if ref is None or not tees:
        raise ValueError("%s: need the sweep groups 'ref_dc' (0 V) and 'tee_block'" % path)
    if not all(np.isfinite(v) for v, _ in tees):
        raise ValueError('%s: the tee sweeps have no expected_tee_dc_V (file of an older version)' % os.path.basename(path))
    curves = []
    for v, p in sorted(tees, key=lambda t: t[0]):
        ok = np.isfinite(ref[1]) & np.isfinite(p)
        if ok.sum() >= 2:
            o = np.argsort(ref[0][ok])
            curves.append((v, np.log10(ref[0][ok][o]), (ref[1][ok] - p[ok])[o]))
    levels = np.array([c[0] for c in curves])

    def loss(f, v):
        per_level = [np.interp(np.log10(f), lf, lt) for _, lf, lt in curves]
        return np.array([np.interp(v, levels, [pl[i] for pl in per_level]) for i in range(np.size(f))]).reshape(np.shape(f))
    return loss, levels, 'bias tee characterization %s at the detector DC level (%d levels, %g ... %g V)' % (
        os.path.basename(path), len(levels), levels.min(), levels.max())


def ac_path_loss(spec):
    """Channel setting ac_path_loss_db -> (function f_Hz -> loss in dB (positive = AC path attenuates), description).

    Allowed: a number (dB, same at all frequencies), (frequencies_Hz, loss_dB) or the path of a stage-2 h5 file.
    Tables are interpolated in log(f) and held constant outside their range."""
    if spec is None or isinstance(spec, (int, float)):
        val = float(spec or 0.0)
        fn = lambda f: np.full(np.shape(f), val)
        fn.f_range = (0.0, np.inf)
        return fn, 'constant %g dB' % val
    if isinstance(spec, str):
        ft, lt = load_tee_loss_h5(spec)
        text = 'bias tee characterization %s (%.2f ... %.2f dB)' % (os.path.basename(spec), lt.min(), lt.max())
    else:
        ft, lt = np.asarray(spec[0], float), np.asarray(spec[1], float)
        text = 'table, %d points (%.2f ... %.2f dB)' % (len(ft), lt.min(), lt.max())
    order = np.argsort(ft)
    lf, lt = np.log10(ft[order]), lt[order]
    fn = lambda f: np.interp(np.log10(f), lf, lt)
    fn.f_range = (float(ft.min()), float(ft.max()))      # the measured frequencies: outside them the loss is held constant
    return fn, text


# =============================================================================
# Calibrations: photodetector (V per W) and bias tee (AC loss, DC reading)
# =============================================================================

def _newest(folder, pattern):
    files = glob.glob(os.path.join(folder, pattern)) if folder and os.path.isdir(folder) else []
    return max(files, key=os.path.getmtime) if files else ''


def _ask_path(title, initialdir, pattern=None, preselect=''):
    """File pop-up (pattern given) or folder pop-up (pattern None). '' = cancelled. Pre-selected: `preselect` if it
    exists (a file: highlighted in its folder; a folder: the pop-up opens in it), else the newest match in initialdir.
    Falls back to a console prompt if no display is available."""
    preselect = os.path.normpath(preselect) if preselect and os.path.exists(preselect) else ''
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes('-topmost', True)
        if pattern:
            pick = preselect if os.path.isfile(preselect) else _newest(initialdir, pattern)
            path = filedialog.askopenfilename(title=title, initialdir=(os.path.dirname(pick) if pick else initialdir) or None,
                                              parent=root, initialfile=os.path.basename(pick),
                                              filetypes=[(pattern, pattern), ('all files', '*.*')])
        else:
            path = filedialog.askdirectory(title=title, initialdir=(preselect if os.path.isdir(preselect) else initialdir)
                                           or None, mustexist=True, parent=root)
        root.destroy()
        return os.path.normpath(path) if path else ''
    except Exception as e:
        print('(pop-up not available: %s)' % e)
        if preselect:
            ans = bt.prompt('%s\n  path (empty = %s, - = none): ' % (title, preselect)).strip().strip('"')
            return '' if ans == '-' else (ans or preselect)
        return bt.prompt('%s\n  path (empty = none): ' % title).strip().strip('"')


def load_pd_cal(path, load='HiZ'):
    """Photodetector characterization (Photodetector/photodetector_characterization.py, *.h5) -> dict.

    Uses its measured gain V_net / P_detector [V/W] (P = power out of the fibre onto the detector, incl. any coupling
    loss) and its TIA gain [V/A] (for the photocurrent / shot noise). It must have been measured into the load the
    detector sees here: Hi-Z for the Keithley at the DC port (default), '50ohm' for a 50 ohm scope input."""
    norm = lambda s: str(s).replace(' ', '').replace('_', '').lower()
    with h5py.File(path, 'r') as h:
        r = h['results'].attrs if 'results' in h else {}
        if 'gain_V_per_W' not in r:
            raise ValueError('%s has no fit result (%s) - choose another run' % (os.path.basename(path),
                                                                                h.attrs.get('analysis_error', 'no results')))
        measured = str(h.attrs.get('load', '?'))
        if norm(measured) != norm(load):
            raise ValueError('%s was measured into %s; here the detector sees %s - choose a %s characterization'
                             % (os.path.basename(path), measured, load, load))
        num = lambda x: float(x) if x is not None and str(x) not in ('None', 'nan', '') else np.nan
        v_per_w, tia = num(r['gain_V_per_W']), num(h.attrs.get('tia_gain_V_per_A'))
        p_comp = num(r.get('P_comp_W'))
        cal = {'pd_file': os.path.normpath(path), 'v_per_w': v_per_w, 'tia_v_per_a': tia if np.isfinite(tia) else None,
               'pd_wavelength_nm': num(h.attrs.get('wavelength_nm')), 'pd_dut': str(h.attrs.get('dut', '')),
               'pd_load': measured,
               # highest voltage known to be linear: the 1 % compression point if one was found, else the largest one measured
               'v_linear_max': p_comp * v_per_w if np.isfinite(p_comp) else num(r.get('V_max'))}
    cal['pd_text'] = ('%s: %.4g V/mW%s, linear to %.2f V (%s)'
                      % (cal['pd_dut'] or 'detector', v_per_w / 1e3,
                         ', TIA %g V/A -> %.3f A/W' % (tia, v_per_w / tia) if cal['tia_v_per_a'] else '',
                         cal['v_linear_max'], os.path.basename(path)))
    return cal


def load_dc_cal_h5(path):
    """Stage 3 of the bias tee characterization -> (function V_through_tee -> tee / direct ratio, description)."""
    with h5py.File(path, 'r') as h:
        t = {k: h['table'][k][()] for k in h['table']}
    ok = np.isfinite(t['tee_mean_V']) & np.isfinite(t['direct_mean_V']) & (np.abs(t['direct_mean_V']) > 0.1) #Drop 0V calibration level (background noise)
    if not ok.any():
        raise ValueError('%s: no level with both a direct and a through-the-tee reading' % os.path.basename(path))
    vt, ratio = t['tee_mean_V'][ok], t['tee_mean_V'][ok] / t['direct_mean_V'][ok]
    order = np.argsort(vt)
    vt, ratio = vt[order], ratio[order]
    return (lambda v: np.interp(v, vt, ratio)), ('reading through the tee / direct = %.5f ... %.5f (%s)'
                                                 % (ratio.min(), ratio.max(), os.path.basename(path)))


def load_bias_tee_cal(path):
    """Bias tee characterization folder (newest *_stage2_data.h5 = AC loss, newest *_stage3_data.h5 = DC reading) or
    one stage-2 file -> dict."""
    if os.path.isdir(path):
        s2, s3 = _newest(path, '*_stage2_data.h5'), _newest(path, '*_stage3_data.h5')
        if not s2:
            raise ValueError('no *_stage2_data.h5 in %s' % path)
    else:
        s2, s3 = path, ''
    loss_fn, loss_text = ac_path_loss(s2)
    dc_ratio, dc_text = load_dc_cal_h5(s3) if s3 else (None, 'not corrected (no stage 3 in %s)' % os.path.basename(path))
    return {'bias_tee_source': os.path.normpath(path), 'stage2_file': s2, 'stage3_file': s3 or None,
            'loss_fn': loss_fn, 'loss_text': loss_text, 'dc_ratio': dc_ratio, 'dc_text': dc_text}


def resolve_calibrations(cfg, spec, kept=None, warn_range=True):
    """Channel settings pd_cal / bias_tee_cal -> one calibration dict for compute_rin.

        'ask'  pop-up (Cancel = none). In a continued session the choice made when it was opened (`kept`) is reused.
        path   used as it is (errors stop the script)
        None   manual settings: responsivity_A_W x transimpedance_V_A, ac_path_loss_db, no DC correction
    warn_range: warn when the response table does not reach the ESA_SEGMENTS / TONES_HZ range (RinSetup with
    range_from_calibration reports the calibrated and uncalibrated bands itself)."""
    name = spec['name']
    kept = kept or {}
    cal = {}

    def choose(key, title, folder, pattern, loader):
        setting = spec[key]
        if setting != 'ask':
            return loader(setting) if setting else None
        if key in kept and (kept[key] == '' or os.path.exists(kept[key])):
            print('[%s] %s: the choice of this session is used (%s)' % (name, key, kept[key] or 'none'))
            return loader(kept[key]) if kept[key] else None
        for _ in range(3):
            path = _ask_path(title, folder, pattern, spec.get(key + '_preselect') or '')
            if not path:
                print('[%s] %s: none chosen' % (name, key))
                return None
            try:
                return loader(path)
            except Exception as e:
                print('[%s] %s: %s' % (name, key, e))
        return None

    pd = choose('pd_cal', 'RIN [%s]: photodetector characterization (*_HiZ.h5) - Cancel = use responsivity_A_W x '
                          'transimpedance_V_A' % name, getattr(cfg, 'PD_CAL_FOLDER', ''), '*_HiZ.h5', load_pd_cal)
    if pd is None:
        G, R = spec['transimpedance_V_A'], spec['responsivity_A_W']
        pd = {'pd_file': None, 'v_per_w': float(G) * float(R) if (G and R) else np.nan, 'tia_v_per_a': G or None,
              'pd_wavelength_nm': np.nan, 'pd_dut': spec['pd_model'], 'v_linear_max': np.inf,
              'pd_text': ('settings: %g A/W x %g V/A' % (R, G)) if (G and R) else
                         'none - RIN is still right (K cancels), but no optical power%s' % ('' if G else ' / shot noise')}
    cal.update(pd)
    if pd['pd_file'] and spec['pd_model'] and spec['pd_model'] != pd['pd_dut']:
        print('WARNING [%s]: the detector calibration is for %s, pd_model is %s - the V/mW depends on the fibre adapter, '
              'so the optical power is only right for the same adapter (RIN is not affected)' % (name, pd['pd_dut'], spec['pd_model']))
    wl = spec['wavelength_nm']
    cal['wavelength_nm'] = wl
    if wl and np.isfinite(cal['pd_wavelength_nm']) and abs(wl - cal['pd_wavelength_nm']) > 1:
        # RIN = S_voc / V_dc^2 does not depend on V/W, the shot-noise line (I = V / TIA gain) and the linear voltage limit
        # do not either. Only the optical power / optical noise PSD need the responsivity at the laser wavelength.
        ratio = spec.get('responsivity_ratio')
        if ratio:
            cal['v_per_w'] = cal['v_per_w'] * float(ratio)
            cal['pd_text'] += '\n                    at %g nm: x %.4g (responsivity_ratio) -> %.4g V/mW' % (
                wl, float(ratio), cal['v_per_w'] / 1e3)
            print('NOTE [%s]: the detector was characterized at %g nm, the laser is at %g nm: optical power from the '
                  'characterization x responsivity_ratio %.4g (RIN is not affected).' % (name, cal['pd_wavelength_nm'], wl, float(ratio)))
        else:
            cal['v_per_w'] = np.nan
            cal['pd_text'] += '\n                    at %g nm: responsivity unknown -> no optical power (RIN is right)' % wl
            print('NOTE [%s]: the detector was characterized at %g nm, the laser is at %g nm and responsivity_ratio is not set: '
                  'no optical power / optical noise PSD is given. RIN, the shot-noise line and the linear voltage limit '
                  '(%.2f V) do not depend on it.' % (name, cal['pd_wavelength_nm'], wl, cal['v_linear_max']))

    folder = getattr(cfg, 'BIAS_TEE_CAL_FOLDER', '')
    newest_run = os.path.dirname(_newest(folder, os.path.join('*', '*_stage2_data.h5'))) or folder   # dialog opens there
    tee = choose('bias_tee_cal', 'RIN [%s]: bias tee characterization FOLDER (stage 2 = AC loss, stage 3 = DC) - '
                                 'Cancel = ac_path_loss_db' % name, newest_run, None, load_bias_tee_cal)
    if tee is None:
        fn, text = ac_path_loss(spec['ac_path_loss_db'])
        tee = {'bias_tee_source': None, 'stage2_file': None, 'stage3_file': None, 'loss_fn': fn,
               'loss_text': 'ac_path_loss_db: ' + text, 'dc_ratio': None, 'dc_text': 'not corrected'}
    cal.update(tee)
    cal['response_file'], cal['response_text'] = None, 'not corrected (no response_cal)'
    cal['response_table'] = None
    cal['tee_f_range'] = getattr(tee['loss_fn'], 'f_range', (0.0, np.inf))     # bias tee loss is held constant outside it
    if spec.get('response_cal'):                       # absolute detector response (absolute_response_test.py)
        fr, er = load_response_cal(spec['response_cal'], all_rows=True)     # the use = 0 rows too: weakly calibrated, flagged
        tee_loss = cal['loss_fn']
        lf = np.log10(fr)
        cal['loss_fn'] = lambda f, _t=tee_loss: _t(f) - np.interp(np.log10(f), lf, er)   # reading too high by er
        cal['response_file'] = os.path.normpath(spec['response_cal'])
        cal['response_text'] = '%s (all rows applied: %+.2f ... %+.2f dB, %s - %s, held constant outside)' % (
            os.path.basename(spec['response_cal']), er.min(), er.max(), _hz(fr.min()), _hz(fr.max()))
        cal['response_table'] = load_response_table(spec['response_cal'])
        cal.update(response_trust(cfg, cal['response_table'], cal['tee_f_range']))
        rnm = spec.get('response_cal_nm')
        if wl and rnm and abs(wl - rnm) > 1:               # measured with the 1550 nm modulator, used at another wavelength
            cal['response_text'] += ('\n                    measured at %g nm, laser at %g nm: applied unchanged (valid for the '
                                     'electronics-limited part; the photodiode\'s own response at this wavelength is NOT verified)'
                                     % (rnm, wl))
            print('NOTE [%s]: the detector response was measured at %g nm and is applied at %g nm unchanged: it holds for the '
                  'amplifier / bias-tee-limited part of the response, not necessarily for the photodiode itself (diffusion tail of '
                  'Si at long wavelengths, extended InGaAs near its cutoff).' % (name, rnm, wl))
        f_meas = [s[0] for s in getattr(cfg, 'ESA_SEGMENTS', ())] + [s[1] for s in getattr(cfg, 'ESA_SEGMENTS', ())] \
            + list(getattr(cfg, 'TONES_HZ', ()))
        for edge, held, bad in (('above', fr.max(), [f for f in f_meas if f > fr.max() * 1.0001]),
                                ('below', fr.min(), [f for f in f_meas if f < fr.min() * 0.9999])):
            if bad and warn_range:                          # the table does not reach the measured range: the end value is held
                cal['response_text'] += '\n                    NOT CALIBRATED %s %s (held at the value there)' % (edge, _hz(held))
                print('WARNING [%s]: the detector response table ends at %s - the measurement reaches %s, so %s %s the response '
                      'correction is only the held end value (not measured): treat the RIN there as uncorrected.'
                      % (name, _hz(held), _hz(max(bad) if edge == 'above' else min(bad)), 'above' if edge == 'above' else 'below',
                         _hz(held)))
    return cal


def load_response_cal(path, all_rows=False):
    """Detector response table of absolute_response_test.py (_response.csv): frequency_Hz, detector_error_dB
    (positive = the ESA chain reads too high) -> (f, error_dB). Only the rows with use = 1 unless all_rows."""
    with open(path, encoding='utf-8') as fh:
        rows = [r for r in csv.DictReader(fh) if all_rows or r.get('use', '1') in ('1', 'True', 'true')]
    f = np.array([float(r['frequency_Hz']) for r in rows])
    e = np.array([float(r['detector_error_dB']) for r in rows])
    ok = np.isfinite(f) & np.isfinite(e)
    if ok.sum() < 1:
        raise ValueError('%s: no usable rows' % path)
    o = np.argsort(f[ok])
    return f[ok][o], e[ok][o]


def load_response_table(path):
    """Every row of a detector response table (_response.csv) -> dict(f, err_db, unc_db, use), sorted by frequency.
    use = True for the rows load_response_cal applies (3f measured, small uncertainty)."""
    with open(path, encoding='utf-8') as fh:
        rows = list(csv.DictReader(fh))
    f = np.array([float(r['frequency_Hz']) for r in rows])
    e = np.array([float(r['detector_error_dB']) for r in rows])
    u = np.array([float(r.get('uncertainty_dB') or 'nan') for r in rows])          # tables of older versions have none
    use = np.array([r.get('use', '1') in ('1', 'True', 'true') for r in rows])
    o = np.argsort(f)
    return {'f': f[o], 'err_db': e[o], 'unc_db': u[o], 'use': use[o]}


CAL_FULL, CAL_WEAK, CAL_NONE = 1.0, 0.5, 0.0     # values of res['calibrated'] / the CSV column response_calibrated


def response_trust(cfg, table, tee_range):
    """How far the detector response correction can be trusted -> calibration entries (trust_*).

    Every row of the table is applied. Per frequency (CAL_FULL / CAL_WEAK / CAL_NONE):
        1    calibrated          inside the range of the use = 1 rows (3f measured, small uncertainty) and of the bias tee
        0.5  weakly calibrated   inside the range of the other rows (use = 0, e.g. 3f above the highest tone): applied,
                                 but the real error can be larger than the table's uncertainty
        0    not calibrated      outside the table (or the bias tee characterization): the end value is held
    Uncertainty [dB] = the table's uncertainty column, interpolated in log f and held outside. Nothing is added: no scatter
    of the trace, no bias tee error, no day-to-day repeatability."""
    ok = np.isfinite(table['f']) & np.isfinite(table['err_db'])
    t_lo, t_hi = float(tee_range[0]), float(tee_range[1])
    f_all, f_use = table['f'][ok], table['f'][ok & table['use']]
    bottom, top = max(float(f_all.min()), t_lo), min(float(f_all.max()), t_hi)
    lo, hi = (max(float(f_use.min()), t_lo), min(float(f_use.max()), t_hi)) if len(f_use) else (np.inf, 0.0)
    ku = ok & np.isfinite(table['unc_db'])
    fu, uu = np.log10(table['f'][ku]), table['unc_db'][ku]

    def unc(f):
        f = np.asarray(f, float)
        return np.interp(np.log10(f), fu, uu) if len(fu) else np.full(np.shape(f), np.nan)

    def calibrated(f):
        f = np.asarray(f, float)
        inside = lambda a, b: (f >= a * 0.9999) & (f <= b * 1.0001)
        return np.where(inside(lo, hi), CAL_FULL, np.where(inside(bottom, top), CAL_WEAK, CAL_NONE))
    return {'trust_unc_fn': unc, 'trust_calibrated_fn': calibrated, 'trust_f_lo': lo, 'trust_f_hi': hi,
            'trust_f_bottom': bottom, 'trust_f_top': top}


def trust_bands(cal, f_start, f_stop):
    """The measurement range split into bands of equal calibration -> [(level, f0, f1, unc0, unc1)], level = CAL_*."""
    inner = [x for x in (cal['trust_f_bottom'], cal['trust_f_lo'], cal['trust_f_hi'], cal['trust_f_top'])
             if np.isfinite(x) and f_start < x < f_stop]
    edges = [f_start] + sorted(set(inner)) + [f_stop]
    unc = cal['trust_unc_fn']
    return [(float(cal['trust_calibrated_fn'](np.sqrt(a * b))), a, b, float(unc(a * 1.0001)), float(unc(b / 1.0001)))
            for a, b in zip(edges[:-1], edges[1:])]


def trust_text(name, cal, f_start, f_stop):
    """Console text: which bands of the measurement range are calibrated, weakly calibrated or not calibrated."""
    lines = ['Detector response [%s]: measurement range %s - %s' % (name, _hz(f_start), _hz(f_stop))]
    for level, a, b, u0, u1 in trust_bands(cal, f_start, f_stop):
        u = ('%.2f - %.2f dB' % (min(u0, u1), max(u0, u1))) if np.isfinite(u0 + u1) else 'not in the table'
        if level == CAL_FULL:
            lines.append('   %9s - %-9s calibrated (table uncertainty %s)' % (_hz(a), _hz(b), u))
        elif level == CAL_WEAK:
            lines.append('   %9s - %-9s WEAKLY calibrated: table rows applied, but not verified (3f not measured or large '
                         'uncertainty) - the real error can be larger than the table uncertainty %s' % (_hz(a), _hz(b), u))
        else:
            held = cal['trust_f_top'] if a >= cal['trust_f_top'] * 0.9999 else cal['trust_f_bottom']
            lines.append('   %9s - %-9s NOT calibrated: outside the response table, held at its value at %s'
                         % (_hz(a), _hz(b), _hz(held)))
    return '\n'.join(lines)


def split_segments(segs, max_points):
    """ESA segments [(start, stop, rbw, vbw, points)] with more than max_points points split into equal sweeps with the same
    point spacing (neighbours share their edge frequency, as the segments of the scripts do)."""
    out = []
    for f0, f1, rbw, vbw, n in segs:
        if n <= max_points:
            out.append((f0, f1, rbw, vbw, n))
            continue
        steps = n - 1
        k = -(-steps // (max_points - 1))                  # number of sweeps (ceil)
        step = (f1 - f0) / steps
        edges = [int(round(i * steps / k)) for i in range(k + 1)]
        for a, b in zip(edges[:-1], edges[1:]):
            out.append((f0 + a * step, f1 if b == steps else f0 + b * step, rbw, vbw, b - a + 1))
    return out


def segments_for_range(segs, f_start, f_stop, extra_rbw_hz, max_points=100001):
    """ESA segments [(start, stop, rbw, vbw, points)] cut / extended to f_start ... f_stop, keeping the point spacing of the
    segments that stay; above the last segment one more segment with RBW extra_rbw_hz (VBW 10 x, one point per RBW).
    max_points: most points per sweep of the ESAs used (max_sweep_points); longer segments are split (split_segments)."""
    segs = [tuple(s) for s in segs]
    segs = [s for s in segs if s[1] > f_start and s[0] < f_stop]

    def resized(s, a, b):
        step = (s[1] - s[0]) / (s[4] - 1)
        return (a, b, s[2], s[3], int(max(101, round((b - a) / step) + 1)))
    if not segs:
        raise ValueError('ESA_SEGMENTS do not cover %s - %s: nothing to cut from' % (_hz(f_start), _hz(f_stop)))
    segs[0] = resized(segs[0], f_start, segs[0][1])
    segs[-1] = resized(segs[-1], segs[-1][0], min(segs[-1][1], f_stop))
    if f_stop > segs[-1][1] * 1.0001:
        a = segs[-1][1]
        segs.append((a, f_stop, extra_rbw_hz, 10 * extra_rbw_hz, int(round((f_stop - a) / extra_rbw_hz) + 1)))
    return split_segments(segs, max_points)


# =============================================================================
# Channels, safety prompts, one measurement
# =============================================================================

class Channel:
    def __init__(self, cfg, spec):
        self.spec, self.name = spec, spec['name']
        self.cal = None                                    # calibrations, filled by RinSetup._resolve_calibrations
        self.esa = ESA_CLASSES[spec['esa']](spec['esa_ip'], cfg.ESA_TIMEOUT_MS)
        bt.detail('ESA [%s]: %s' % (self.name, self.esa.idn))
        self.esa_state_at_start = _snapshot(self.esa.instr, self.esa.session_queries)   # as found, for the session check
        self.coupling_at_start = None
        if self.esa.has_coupling:                          # safe state until the DC block is confirmed
            self.coupling_at_start = self.esa.get_coupling()
            self.esa.set_coupling('AC')
            bt.detail('ESA [%s]: input found %s-coupled; kept AC-coupled until the DC block is confirmed.'
                      % (self.name, self.coupling_at_start))
        self.dc = DcMonitor(cfg, spec)

    def segments(self, cfg):
        """ESA_SEGMENTS clipped to what this ESA can do -> [(index, start, stop, rbw, vbw, points)]."""
        out = []
        for i, (f0, f1, rbw, vbw, npts) in enumerate(cfg.ESA_SEGMENTS):
            if f1 <= self.esa.min_freq_hz:
                continue
            out.append((i, max(f0, self.esa.min_freq_hz), f1, rbw, vbw, npts))
        return out


def _session_path(cfg):
    return os.path.join(cfg.SAVE_FOLDER, 'rin_session.json')


def _esa_signature(cfg):
    return json.dumps([cfg.ESA_SEGMENTS, cfg.ESA_POINTS, cfg.ESA_AVERAGES, cfg.ESA_REF_LEVEL_DBM, cfg.ESA_ATTEN_DB,
                       cfg.ESA_SWEEP_TYPE], default=str)


def _channels_signature(cfg):
    return json.dumps(cfg.CHANNELS, sort_keys=True, default=str)


def take_session(cfg):
    """The open session left by the previous start -> dict, or None (= new session: everything is asked).

    The file is REMOVED here and only written again by a clean exit with 'k' (RinSetup.close). So an error, Ctrl+C or a
    killed console always ends the session, and the questions are back at the next start."""
    path = _session_path(cfg)
    if not os.path.isfile(path):
        print('New session.')
        return None
    s, why = None, ''
    try:
        with open(path, encoding='utf-8') as fh:
            s = json.load(fh)
        age_h = (datetime.now() - datetime.fromisoformat(s['last_used'])).total_seconds() / 3600.0
        if age_h > cfg.SESSION_TIMEOUT_H:
            why = 'the kept session was last used %.1f h ago (SESSION_TIMEOUT_H = %g)' % (age_h, cfg.SESSION_TIMEOUT_H)
        elif s['channels_signature'] != _channels_signature(cfg):
            why = 'CHANNELS changed since the kept session'
    except Exception as e:
        why = 'the session file is not readable (%s)' % e
    try:
        os.remove(path)
    except OSError as e:
        why = why or 'the session file cannot be removed (%s)' % e
    if why:
        print('NEW SESSION: %s.' % why)
        return None
    return s


class RinSetup:
    """Holds the channels and the safe-operation logic.

    Session = from the first start of the script until it is quit with 'q', an error / Ctrl+C, SESSION_TIMEOUT_H without
    use, or somebody else using an instrument. Quitting with 'k' keeps it open: the next start then skips what the
    switches ASK_DC_BLOCK_EVERY_START / BACKGROUND_EVERY_START allow to skip.
    A NEW session always asks the DC-block question and measures the background.
    The Keithley does not depend on the session: it is reset only when it is not in high-Z mode (DcMonitor)."""

    def __init__(self, cfg, range_from_calibration=False):
        """range_from_calibration: cfg.ESA_SEGMENTS are cut / extended to cfg.RANGE_START_HZ ... a stop from
        cfg.RANGE_STOP_CHOICES_HZ chosen by the detector's response table, and the calibrated / uncalibrated bands are
        reported (rin_measurement.py). Without it ESA_SEGMENTS stay as they are."""
        self.cfg = cfg
        self.range_from_calibration = bool(range_from_calibration)
        self.tee = bt.Tee()                                # console log -> _log.txt and h5
        self.channels = []
        self.dc_block_confirmed = False
        self.dc_block_time = None
        self.keep_session = False
        self.last_h5 = None
        self.timing_shown = set()
        self.hf = None                                     # HighFinessePython (HIGHFINESSE_SOURCE = 'python')
        self.power_meters = []                             # POWER_METERS (optional)
        kept = take_session(cfg)                           # before anything can fail: a failed start ends the session
        print('Connecting to instruments...')
        try:
            if hf_python_enabled(cfg):                     # first: a GUI that is not running stops the start at once
                self.hf = HighFinessePython(cfg)
            for spec in (getattr(cfg, 'POWER_METERS', None) or []):     # also early: a missing meter stops at once
                self.power_meters.append(PowerMeter(spec))
            for spec in cfg.CHANNELS:
                self.channels.append(Channel(cfg, spec))
        except BaseException:
            self.close()
            raise
        self.session = self._check_session(kept)
        self.session_opened = self.session['opened'] if self.session else datetime.now().isoformat(timespec='seconds')
        try:
            self._resolve_calibrations()
        except BaseException:
            self.close()
            raise
        if self.range_from_calibration:
            self._range_from_calibration()
        for ch in self.channels:
            skipped = [s for s in cfg.ESA_SEGMENTS if s[0] < ch.esa.min_freq_hz]
            if skipped:
                print('NOTE [%s]: this ESA starts at %s - the range below is not measured.' % (ch.name, _hz(ch.esa.min_freq_hz)))
        if self.range_from_calibration:
            self.report_trust()

    def _range_from_calibration(self):
        """ESA_SEGMENTS from RANGE_START_HZ to the smallest of RANGE_STOP_CHOICES_HZ that reaches the highest frequency of
        the detector response table (all rows, also those not used), at most the highest frequency of the bias tee
        characterization. Several channels: the range every table reaches."""
        cfg = self.cfg
        tabs = [(ch, ch.cal['response_table']) for ch in self.channels if ch.cal.get('response_table') is not None]
        if not tabs:                                       # e.g. the VIGO: same start as the calibrated runs, stop as in the script
            old = list(cfg.ESA_SEGMENTS)
            cfg.ESA_SEGMENTS = segments_for_range(old, float(cfg.RANGE_START_HZ), float(old[-1][1]),
                                                  float(cfg.RANGE_EXTRA_RBW_HZ), max_sweep_points(cfg))
            print('NOTE: RANGE_FROM_CALIBRATION: no detector response table - the detector response is NOT corrected; '
                  'range %s (RANGE_START_HZ) - %s (stop of ESA_SEGMENTS).' % (_hz(cfg.ESA_SEGMENTS[0][0]), _hz(cfg.ESA_SEGMENTS[-1][1])))
            return
        f_top = min(float(t['f'].max()) for _, t in tabs)
        tee_top = min(float(ch.cal['tee_f_range'][1]) for ch, _ in tabs)
        choices = sorted(float(x) for x in cfg.RANGE_STOP_CHOICES_HZ)
        stop = next((c for c in choices if c >= 0.9 * f_top), choices[-1])
        if stop > tee_top:
            below = [c for c in choices if c <= tee_top]
            stop = below[-1] if below else tee_top
            print('NOTE: the bias tee characterization ends at %s: the measurement range stops there.' % _hz(tee_top))
        old = list(cfg.ESA_SEGMENTS)
        cfg.ESA_SEGMENTS = segments_for_range(old, float(cfg.RANGE_START_HZ), stop, float(cfg.RANGE_EXTRA_RBW_HZ),
                                              max_sweep_points(cfg))
        print('\nMeasurement range from the detector calibration (highest response table frequency %s): %s - %s'
              % (_hz(f_top), _hz(cfg.ESA_SEGMENTS[0][0]), _hz(cfg.ESA_SEGMENTS[-1][1])))
        for i, (f0, f1, rbw, vbw, npts) in enumerate(cfg.ESA_SEGMENTS):
            print('   segment %d: %9s - %-9s RBW %g Hz, VBW %g Hz, %d points' % (i, _hz(f0), _hz(f1), rbw, vbw, npts))
        if cfg.ESA_SEGMENTS != old:
            print('   (ESA_SEGMENTS of the script changed; a background taken with other segments cannot be used)')

    def report_trust(self):
        """Print which bands of the measurement range are calibrated (also saved in the log / h5)."""
        for ch in self.channels:
            if ch.cal.get('trust_unc_fn') is None:
                print('Detector response [%s]: NOT corrected and NOT calibrated (no response_cal): the response of the '
                      'detector is not known at any frequency.' % ch.name)
                continue
            segs = ch.segments(self.cfg)
            text = trust_text(ch.name, ch.cal, segs[0][1], segs[-1][2])
            print('\n' + text)
            if not all(b[0] == CAL_FULL for b in trust_bands(ch.cal, segs[0][1], segs[-1][2])):
                print('WARNING [%s]: part of the range is not fully calibrated (plots: grey bands, * in the summary).' % ch.name)

    def _resolve_calibrations(self):
        """Photodetector and bias tee calibration per channel. 'ask' = pop-up in a new session; a kept session reuses
        the choice made when it was opened (also 'none')."""
        for ch in self.channels:
            kept = ((self.session or {}).get('calibrations') or {}).get(ch.name)
            ch.cal = resolve_calibrations(self.cfg, ch.spec, kept, warn_range=not self.range_from_calibration)
            c = ch.cal
            print('\nCalibration files [%s]:\n   detector       : %s\n   bias tee AC    : %s\n   bias tee DC    : %s\n'
                  '   det. response  : %s\n' % (ch.name, c['pd_text'], c['loss_text'], c['dc_text'], c['response_text']))

    def _check_session(self, s):
        """A kept session only continues if every instrument is exactly as this script left it."""
        if s is None:
            return None
        for ch in self.channels:
            old = s['channels'].get(ch.name, {})
            diff = [what for what, a, b in (('ESA', old.get('esa_idn'), ch.esa.idn), ('Keithley', old.get('keithley_idn'), ch.dc.idn))
                    if a != b]
            for inst, now in (('ESA', ch.esa_state_at_start), ('Keithley', ch.dc.state_at_start)):
                was = old.get(inst, {})
                diff += ['%s %s %s -> %s' % (inst, q, was.get(q), now[q]) for q in now if was.get(q) != now[q]]
            if diff:
                print('NEW SESSION: [%s] is not as this script left it - somebody used the instrument since then:\n      %s'
                      % (ch.name, '\n      '.join(diff[:6])))
                return None
        print('SESSION CONTINUES (opened %s, DC block confirmed %s, last used %s).'
              % (s['opened'], s['dc_block_confirmed'], s['last_used']))
        return s

    def _session_state(self):
        """What the next start needs to continue this session (instrument states = as they are left now)."""
        cfg = self.cfg
        return {'opened': self.session_opened, 'last_used': datetime.now().isoformat(timespec='seconds'),
                'dc_block_confirmed': self.dc_block_time, 'background_h5': self.last_h5,
                'esa_signature': _esa_signature(cfg), 'channels_signature': _channels_signature(cfg),
                'calibrations': {ch.name: {'pd_cal': ch.cal['pd_file'] or '', 'bias_tee_cal': ch.cal['bias_tee_source'] or ''}
                                 for ch in self.channels},
                'channels': {ch.name: {'esa_idn': ch.esa.idn, 'keithley_idn': ch.dc.idn,
                                       'ESA': _snapshot(ch.esa.instr, ch.esa.session_queries),
                                       'Keithley': _snapshot(ch.dc.instr, ch.dc.session_queries)} for ch in self.channels}}

    def prepare_dc_monitors(self):
        """Keithley reset (+ unplug question) only if the 2450 is found NOT in high-Z mode (see DcMonitor.prepare) -
        in a new session too. RESET_KEITHLEY_EVERY_START forces it at every start."""
        for ch in self.channels:
            ch.dc.prepare(force_reset=self.cfg.RESET_KEITHLEY_EVERY_START, why_forced='RESET_KEITHLEY_EVERY_START = True')

    def wiring_text(self, ch):
        cfg = self.cfg
        tee = os.path.basename(str(ch.cal.get('bias_tee_source') or '').rstrip('\\/')) or 'no characterization'
        return ('  PD %s output  ->  bias tee AC+DC input  [calibration of: %s]\n' % (ch.spec['pd_model'] or ch.name, tee) +
                '  bias tee AC output  ->  %s  ->  %s RF input\n' % (cfg.DC_BLOCK_NAME, ESA_NAMES[ch.esa.kind]) +
                '  bias tee DC output  ->  Keithley %s HI / LO  (0 A source, high-Z)\n' % ch.dc.model +
                ('  (series resistor in the DC line: %g ohm, at the bias tee connector)\n' % cfg.DC_PORT_SERIES_R_OHM
                 if cfg.DC_PORT_SERIES_R_OHM > 0 else ''))

    def confirm_dc_block(self):
        """The ESA is only DC-coupled after the DC block was confirmed by typing 'yes' - in a new session always, at the
        later starts of a kept session only with ASK_DC_BLOCK_EVERY_START."""
        ask = self.session is None or self.cfg.ASK_DC_BLOCK_EVERY_START
        self.dc_block_time = datetime.now().isoformat(timespec='seconds') if ask else self.session['dc_block_confirmed']
        for ch in self.channels:
            action = ('The ESA input will be switched to DC coupling (needed for 1 kHz - 10 MHz).' if ch.esa.has_coupling
                      else 'Check the maximum DC input rating of this ESA.')
            if ask:
                confirm('is the %s connected between the bias tee AC output and the ESA [%s] input?\n'
                        % (self.cfg.DC_BLOCK_NAME, ch.name) + self.wiring_text(ch) +
                        '%s\nA DC-coupled ESA input is destroyed by the detector DC level.' % action)
            else:
                print('ESA [%s]: DC block confirmed earlier in this session (%s), wiring taken as unchanged.'
                      % (ch.name, self.dc_block_time))
            if ch.esa.has_coupling:
                ch.esa.set_coupling('DC')
                bt.detail('ESA [%s] input coupling: DC' % ch.name)
            ch.esa.setup(self.cfg)
            for e in ch.esa.errors():
                bt.warn('ESA [%s] reports: %s' % (ch.name, e))
        self.dc_block_confirmed = True

    def measure(self, what):
        """One pass over all segments, all channels in parallel. what = 'laser' or 'background'.

        -> {'what', 't_start', 't_end', 'channels': {name: [segment dict, ...]}}"""
        cfg = self.cfg
        if not self.dc_block_confirmed:
            raise RuntimeError('DC block not confirmed - refusing to measure')
        out = {'what': what, 't_start': datetime.now().isoformat(), 'channels': {ch.name: [] for ch in self.channels},
               'power_meters': {pm.name: [] for pm in self.power_meters}}
        plan = {ch.name: {s[0]: s for s in ch.segments(cfg)} for ch in self.channels}
        # Several channels with SYNC_BLOCK_AVERAGES = k: the ESAs sweep in LOCKSTEP - every ESA does k sweeps (one INIT), all
        # wait for the slowest, then the next block starts for all. ESA_AVERAGES / k blocks per segment, power-averaged here
        # (equal blocks = the mean of all ESA_AVERAGES sweeps). Without it (0 / None) every ESA runs all its averages alone and
        # only the segment boundary waits for the slowest one.
        block = int(getattr(cfg, 'SYNC_BLOCK_AVERAGES', 0) or 0)
        lock = block > 0 and len(self.channels) > 1
        n_blocks = cfg.ESA_AVERAGES // block if lock else 1
        navg_esa = block if lock else cfg.ESA_AVERAGES                 # SWE:COUN of one INIT
        with ThreadPoolExecutor(max_workers=len(self.channels)) as pool:
            for i in range(len(cfg.ESA_SEGMENTS)):
                active = [ch for ch in self.channels if i in plan[ch.name]]
                segs = {}
                for ch in active:
                    _, f0, f1, rbw, vbw, npts = plan[ch.name][i]
                    rb = ch.esa.configure(f0, f1, rbw, vbw, npts, navg_esa)
                    segs[ch.name] = dict(rb, index=i, rbw_set_hz=rbw, vbw_set_hz=vbw, points_set=npts,
                                         averages=cfg.ESA_AVERAGES, sync_block_averages=block if lock else 0,
                                         sync_blocks=n_blocks,
                                         settings=ch.esa.snapshot(), errors=ch.esa.errors())
                    for e in segs[ch.name]['errors']:
                        bt.warn('ESA [%s] reports: %s' % (ch.name, e))
                    est = rb['sweep_time_s'] * cfg.ESA_AVERAGES
                    if (ch.name, i) not in self.timing_shown:                     # once per session
                        self.timing_shown.add((ch.name, i))
                        bt.detail('  [%s] %s - %s: %d sweeps of %.2f s (as reported by the ESA) = about %.0f s'
                                  % (ch.name, _hz(f0), _hz(f1), cfg.ESA_AVERAGES, rb['sweep_time_s'], est))
                        if 1e3 * est > 0.8 * cfg.ESA_TIMEOUT_MS:
                            bt.warn('[%s] ESA_TIMEOUT_MS is only %.0f s - raise it, or use fewer averages / a '
                                    'wider RBW.' % (ch.name, cfg.ESA_TIMEOUT_MS / 1e3))
                for ch in active:
                    segs[ch.name]['v_before'], segs[ch.name]['v_before_std'] = ch.dc.read()
                pm_before = {pm.name: pm.read() for pm in self.power_meters}
                def timed(ch):
                    t0 = time.time()
                    return ch.esa.acquire(), time.time() - t0
                if lock:
                    parts = {ch.name: [] for ch in active}
                    busy = {ch.name: 0.0 for ch in active}
                    t_seg = time.time()
                    for _ in range(n_blocks):
                        futures = {ch.name: pool.submit(timed, ch) for ch in active}    # all ESAs start the block together
                        for name, fut in futures.items():                               # and the next block waits for the slowest
                            tr, d = fut.result()
                            parts[name].append(tr)
                            busy[name] += d
                    wall = time.time() - t_seg
                    dcs = {ch.name: pool.submit(ch.dc.read) for ch in active}           # all Keithleys at once
                    pm_after = {pm.name: pm.read() for pm in self.power_meters}         # while the Keithleys read
                    done = {}
                    for ch in active:
                        p = np.asarray(parts[ch.name], float)
                        done[ch.name] = (10 * np.log10(np.mean(10 ** (p / 10.0), axis=0)), wall, dcs[ch.name].result(),
                                         busy[ch.name])
                else:
                    def sweep(ch):                               # one ESA sweep, then its Keithley: right after ITS sweep ended,
                        trace, dur = timed(ch)                   # not after the slowest ESA (the ESAs differ in sweep time)
                        return trace, dur, ch.dc.read(), dur
                    futures = {ch.name: pool.submit(sweep, ch) for ch in active}        # all ESAs sweep at the same time
                    done = {name: fut.result() for name, fut in futures.items()}
                    pm_after = {pm.name: pm.read() for pm in self.power_meters}
                traces = {name: d[0] for name, d in done.items()}
                for ch in active:
                    s = segs[ch.name]
                    dur = done[ch.name][1]
                    s['busy_s'] = done[ch.name][3]
                    s['v_after'], s['v_after_std'] = done[ch.name][2]
                    s['v_dc'] = 0.5 * (s['v_before'] + s['v_after'])
                    s['dbm'] = traces[ch.name]
                    s['f'] = np.linspace(s['start_hz'], s['stop_hz'], len(s['dbm']))
                    s['duration_s'] = dur
                    s['overload'] = ch.esa.overload()
                    drift = s['v_after'] - s['v_before']
                    enbw = ch.spec['noise_bw_factor'] * s['rbw_hz']
                    flags = ''
                    if s['overload']:
                        flags += '  <-- ESA OVERLOAD (status %d): raise ESA_REF_LEVEL_DBM / ESA_ATTEN_DB' % s['overload']
                    if what == 'laser' and abs(drift) > cfg.DC_DRIFT_WARN_FRAC * abs(s['v_dc']):
                        flags += '  <-- DC level drifted during the sweep'
                    if lock and dur > 0:
                        flags += '   (ESA busy %.0f %% of the segment: %s)' % (
                            100 * s['busy_s'] / dur, 'sets the pace' if s['busy_s'] >= 0.9 * dur else 'waits for the slower ESA')
                    print('  [%s] %-10s %8s - %-8s median %7.1f dBm/Hz   Vdc %.4f V   %4.1f s%s'
                          % (ch.name, what, _hz(s['start_hz']), _hz(s['stop_hz']),
                             float(np.median(s['dbm'])) - 10 * np.log10(enbw), s['v_dc'], dur, flags))
                    out['channels'][ch.name].append(s)
                for pm in self.power_meters:
                    (b, b_sd, tb), (a, a_sd, ta) = pm_before[pm.name], pm_after[pm.name]
                    out['power_meters'][pm.name].append(dict(index=i, before_W=b, before_std_W=b_sd, t_before=tb,
                                                             after_W=a, after_std_W=a_sd, t_after=ta))
                    print('  [%s] %-10s power meter  before %s  after %s' % (pm.name, what, _watts(b), _watts(a)))
        out['t_end'] = datetime.now().isoformat()
        bt.sweep_done()
        return out

    def measure_background(self):
        bt.ask('BLOCK the laser: no light on the detector(s). The detector stays powered.\n'
               '(Background: noise floor of detector + bias tee + ESA, and the dark offset.)')
        bg = self.measure('background')
        bt.ask('UNBLOCK the laser and wait until it is stable.')
        return bg

    def get_background(self):
        """Per cfg.BACKGROUND: measure with the laser blocked, load from an earlier file, or None."""
        cfg = self.cfg
        if cfg.BACKGROUND == 'none':
            print('BACKGROUND = none: no noise-floor subtraction; dark offset from the channel settings.')
            return None
        if cfg.BACKGROUND != 'measure':
            return self._load_background(cfg.BACKGROUND)
        if self.session is not None and not cfg.BACKGROUND_EVERY_START:      # kept session: use its background again
            source = self.session.get('background_h5')
            if self.session['esa_signature'] != _esa_signature(cfg):
                print('ESA settings changed since the background of this session -> new background.')
            elif source and os.path.isfile(source):
                try:
                    bg = self._load_background(source)
                    print('Background: the one of this session is used.')
                    return bg
                except Exception as e:
                    print('Background of this session cannot be used (%s) -> new background.' % e)
        return self.measure_background()

    def _load_background(self, source):
        bg = {'what': 'background', 'source': source, 'channels': {}}
        for ch in self.channels:
            bg['channels'][ch.name] = load_background(source, ch.name)
        print('Background loaded from %s' % source)
        return bg

    def close(self):
        """ESA back to AC coupling (safe). The Keithley is left as it is: 0 A source ON = high-Z voltmeter, ready for the
        next start. The session file is only written here, and only after quitting with 'k'."""
        ok = True
        for ch in self.channels:
            if ch.esa.has_coupling and self.cfg.ESA_AC_COUPLED_AT_EXIT:
                try:
                    ch.esa.set_coupling('AC')
                except Exception as e:
                    ok = False
                    print('cleanup warning:', e)
        if self.keep_session and self.dc_block_confirmed and ok:
            try:
                state = self._session_state()
                os.makedirs(self.cfg.SAVE_FOLDER, exist_ok=True)
                with open(_session_path(self.cfg), 'w', encoding='utf-8') as fh:
                    json.dump(state, fh, indent=1)
                print('\nSESSION KEPT OPEN: a start within %g h asks nothing that is switched off - unless an instrument was '
                      'used in between.\n  Do NOT change the RF / DC cabling. (Deleting %s closes the session.)'
                      % (self.cfg.SESSION_TIMEOUT_H, _session_path(self.cfg)))
            except Exception as e:
                print('\nSESSION CLOSED (could not be kept: %s).' % e)
        else:
            print('\nSESSION CLOSED: the next start asks the DC-block question and measures the background again.')
        for ch in self.channels:
            for fn in (lambda ch=ch: ch.esa.drv.CloseConnection(), lambda ch=ch: ch.dc.k.CloseConnection()):
                try:
                    fn()
                except Exception as e:                     # keep cleaning up
                    print('cleanup warning:', e)
        for pm in self.power_meters:
            try:
                pm.close()
            except Exception as e:
                print('cleanup warning:', e)
        self.tee.close()


# =============================================================================
# Analysis: ESA trace + DC voltage -> optical power, optical noise, RIN
# =============================================================================

def _dbm_to_w(dbm):
    return 1e-3 * 10 ** (np.asarray(dbm, float) / 10.0)


def _db(x):
    with np.errstate(divide='ignore', invalid='ignore'):
        return 10 * np.log10(np.where(np.asarray(x, float) > 0, x, np.nan))


def log_bin(f, y, per_decade):
    """Mean of y (linear power quantities) in logarithmically spaced frequency bins -> (f_bin, y_bin).

    A sweep with one RBW has linearly spaced points: 90 in the first decade and 90 000 in the last. Binning gives the
    same number of points per decade and averages the trace scatter away where the points are dense. Bins without a
    point do not exist; NaNs are ignored (a bin of only NaNs is NaN). f_bin is the geometric mean of the members."""
    lf = np.log10(f) * per_decade
    idx = np.minimum(np.floor(lf + 1e-9), np.floor(lf.max() - 1e-9)).astype(int)     # a stop frequency on a bin edge
    _, inv = np.unique(idx, return_inverse=True)                                     # joins the bin below it
    ok = np.isfinite(y)
    n_ok = np.bincount(inv, weights=ok.astype(float))
    with np.errstate(divide='ignore', invalid='ignore'):
        yb = np.bincount(inv, weights=np.where(ok, y, 0.0)) / np.where(n_ok > 0, n_ok, np.nan)
    return 10 ** (np.bincount(inv, weights=np.log10(f)) / np.bincount(inv)), yb


def compute_rin(cfg, spec, cal, laser, background=None):
    """Segments of one channel -> merged spectra and RIN.

        S_esa(f)  = P_trace / (noise_bw_factor x RBW)               W/Hz    at the ESA input (single-sided)
        S_pd(f)   = S_esa x 10^(loss/10)                            W/Hz    in front of bias tee + DC block
        S_voc(f)  = S_pd x r_in x ((r_in + r_out) / r_in)^2         V^2/Hz  open-circuit (Hi-Z) PD voltage noise
        V         = V_dc / dc_ratio(V_dc) - V_dark                  V       Keithley (Hi-Z), corrected to the reading WITHOUT
                                                                            the bias tee (stage 3), dark offset removed
        P_avg     = V / K                                           W       average optical power out of the fibre
        S_P(f)    = S_voc / K^2                                     W^2/Hz  optical power noise
        RIN(f)    = S_P / P_avg^2  ( = S_voc / V^2 : K cancels )    1/Hz, single-sided
        shot      = 2 q / I_pd,  I_pd = V / G
    K [V/W] = measured gain of the photodetector characterization (Hi-Z), or responsivity_A_W x transimpedance_V_A;
    G [V/A] = its transimpedance (TIA) gain; loss and dc_ratio from the bias tee characterization (see resolve_calibrations).

    'rin_raw' uses the laser trace as measured; 'rin' has the background (laser blocked) subtracted in linear power and
    is NaN where the laser trace is less than MIN_ABOVE_BACKGROUND_DB above it; 'floor' is the background as RIN.
    'binned' holds the same in BINS_PER_DECADE logarithmic bins: laser and background are averaged in each bin FIRST and
    subtracted afterwards, so far fewer points are lost to the background criterion. This is what the plot shows.
    """
    r_in, r_out = float(cfg.ESA_INPUT_OHM), float(spec['pd_output_ohm'])   # ESA input, detector output impedance
    to_voc2 = r_in * ((r_in + r_out) / r_in) ** 2          # W/Hz at the ESA -> V^2/Hz open circuit
    k, G, loss_fn = cal['v_per_w'], cal['tia_v_per_a'], cal['loss_fn']   # V/W, V/A, f -> dB (tee loss - response error)
    dcr = cal['dc_ratio']                                  # V through tee / V direct (stage 3), or None
    vfix = (lambda x: x / dcr(x)) if dcr else (lambda x: x)   # Keithley reading through the tee -> reading without it
    bg_by_index = {s['index']: s for s in (background or [])}   # background segments by segment number
    if background:
        v_dark = float(np.mean([vfix(s['v_dc']) for s in background]))   # dark level: DC with the laser blocked
    else:
        v_dark = float(spec['dark_offset_V'])              # no background: dark level from the settings

    unc_fn, cal_fn = cal.get('trust_unc_fn'), cal.get('trust_calibrated_fn')
    trust = lambda f: (np.asarray(unc_fn(f), float) if unc_fn else np.full(np.shape(f), np.nan),     # no response table:
                       np.asarray(cal_fn(f), float) if cal_fn else np.zeros(np.shape(f)))             # nothing is calibrated
    cols = {key: [] for key in ('f', 'rbw', 'esa_dbm', 'bg_dbm', 'psd', 'bg_psd', 'loss_db', 'v_dc')}   # one array per segment
    for n, s in enumerate(laser):
        f, enbw = s['f'], spec['noise_bw_factor'] * s['rbw_hz']   # RBW (ESA read-back) -> noise bandwidth [Hz]
        keep = np.ones(len(f), bool)
        if n + 1 < len(laser) and np.isclose(f[-1], laser[n + 1]['f'][0], rtol=1e-9):
            keep[-1] = False                               # shared boundary point: take it from the next segment
        b = bg_by_index.get(s['index'])
        if b is not None:
            if len(b['f']) != len(f) or not np.allclose(b['f'], f, rtol=1e-6) or not np.isclose(b['rbw_hz'], s['rbw_hz'], rtol=1e-3):
                raise ValueError('Background segment %d (%s - %s, RBW %s) does not match the measurement (%s - %s, RBW %s): '
                                 're-measure the background with the present ESA_SEGMENTS / ESA_POINTS.'
                                 % (s['index'], _hz(b['f'][0]), _hz(b['f'][-1]), _hz(b['rbw_hz']),
                                    _hz(f[0]), _hz(f[-1]), _hz(s['rbw_hz'])))
            bg_dbm = np.asarray(b['dbm'], float)           # background trace, same frequency grid
        else:
            bg_dbm = np.full(len(f), np.nan)               # no background: NaN
        cols['f'].append(f[keep])
        cols['rbw'].append(np.full(keep.sum(), s['rbw_hz']))
        cols['esa_dbm'].append(np.asarray(s['dbm'], float)[keep])       # as measured: dBm in the RBW
        cols['bg_dbm'].append(bg_dbm[keep])
        cols['psd'].append(_dbm_to_w(s['dbm'])[keep] / enbw)           # dBm -> W, / noise bandwidth -> W/Hz at the ESA
        cols['bg_psd'].append(_dbm_to_w(bg_dbm)[keep] / enbw)
        cols['loss_db'].append(np.asarray(loss_fn(f), float)[keep])    # correction [dB] at each frequency
        cols['v_dc'].append(np.full(keep.sum(), vfix(s['v_dc'])))     # this segment's DC level, tee-corrected
    c = {key: np.concatenate(v) for key, v in cols.items()}             # segments joined: one long array per column

    v = c['v_dc'] - v_dark                                  # Hi-Z voltage caused by the light, per point
    v_mean = float(np.mean([vfix(s['v_dc']) for s in laser])) - v_dark   # mean over all segments
    if abs(v_mean) < cfg.MIN_SIGNAL_V:
        raise RuntimeError('Channel %s: DC signal is only %.4f V above the dark level (%.4f V) - no light on the detector, '
                           'or the Keithley is not connected to the bias tee DC port?' % (spec['name'], v_mean, v_dark))
    if v_mean < 0:                                         # RIN = S / V^2 does not care about the sign, but say so
        print('NOTE [%s]: the DC level with light (%.4f V) is BELOW the dark level (%.4f V): a detector with a negative-going '
              'output - or the background was taken with light on the detector.' % (spec['name'], v_mean + v_dark, v_dark))
    gain = 10 ** (c['loss_db'] / 10.0) * to_voc2          # correction in linear power x open-circuit conversion
    voc_raw = c['psd'] * gain                              # V^2/Hz, as measured
    voc_bg = c['bg_psd'] * gain
    have_bg = np.isfinite(voc_bg)
    above = c['psd'] >= c['bg_psd'] * 10 ** (cfg.MIN_ABOVE_BACKGROUND_DB / 10.0)   # check if far enough above the background
    voc = np.where(have_bg, np.where(above, voc_raw - voc_bg, np.nan), voc_raw)    # background subtracted (linear)

    rin_raw, rin, floor = voc_raw / v ** 2, voc / v ** 2, voc_bg / v ** 2         # RIN = S_voc / V^2 [1/Hz]
    i_pd = abs(v_mean) / float(G) if G else np.nan         # photocurrent, for the shot-noise level
    res = {'f': c['f'], 'rbw': c['rbw'], 'esa_dbm': c['esa_dbm'], 'bg_dbm': c['bg_dbm'], 'loss_db': c['loss_db'],
           'v_dc': c['v_dc'], 'psd_dbm_hz': _db(c['psd'] * 1e3), 'bg_psd_dbm_hz': _db(c['bg_psd'] * 1e3),
           'opt_psd_w2_hz': voc / k ** 2, 'opt_psd_raw_w2_hz': voc_raw / k ** 2,
           'rin_raw_db': _db(rin_raw), 'rin_db': _db(rin), 'floor_db': _db(floor),
           'v_dc_mean': v_mean + v_dark, 'v_dark': v_dark, 'v_signal': v_mean, 'p_avg_w': abs(v_mean) / k, 'i_pd_a': i_pd,
           'p_other_arm_w': abs(v_mean) / k / cfg.SPLIT_RATIO if getattr(cfg, 'SPLIT_RATIO', None) else np.nan,
           'rin_shot_db': float(_db(2 * Q_E / i_pd)) if G else np.nan,
           'rin_rms_raw': float(np.sqrt(_trapz(rin_raw, c['f']))),
           'rin_rms': float(np.sqrt(_trapz(np.nan_to_num(rin, nan=0.0), c['f']))),
           'valid_fraction': float(np.mean(np.isfinite(rin))), 'background': bool(have_bg.any()),
           'v_linear_max': cal['v_linear_max']}
    res['unc_db'], res['calibrated'] = trust(c['f'])        # detector response: uncertainty [dB] and 1 = calibrated, 0 = not

    if cfg.BINS_PER_DECADE:
        fb, raw_b = log_bin(c['f'], rin_raw, cfg.BINS_PER_DECADE)   # binned in linear units, not dB
        floor_b = log_bin(c['f'], floor, cfg.BINS_PER_DECADE)[1]
        psd_b = log_bin(c['f'], c['psd'], cfg.BINS_PER_DECADE)[1]
        bg_psd_b = log_bin(c['f'], c['bg_psd'], cfg.BINS_PER_DECADE)[1]
    else:
        fb, raw_b, floor_b, psd_b, bg_psd_b = c['f'], rin_raw, floor, c['psd'], c['bg_psd']
    with np.errstate(invalid='ignore'):
        above_b = raw_b >= floor_b * 10 ** (cfg.MIN_ABOVE_BACKGROUND_DB / 10.0)
    rin_b = np.where(np.isfinite(floor_b), np.where(above_b, raw_b - floor_b, np.nan), raw_b)   # subtracted after binning
    res['binned'] = {'f': fb, 'rin_raw_db': _db(raw_b), 'rin_db': _db(rin_b), 'floor_db': _db(floor_b),
                     'psd_dbm_hz': _db(psd_b * 1e3), 'bg_psd_dbm_hz': _db(bg_psd_b * 1e3)}
    res['binned']['unc_db'], res['binned']['calibrated'] = trust(fb)
    return res


def rin_at(res, freq, key='rin_db'):
    """Median RIN (dBc/Hz) within +-10 % of freq (NaN if nothing valid there)."""
    sel = (res['f'] >= freq / 1.1) & (res['f'] <= freq * 1.1) & np.isfinite(res[key])
    return float(np.median(res[key][sel])) if sel.any() else np.nan


def print_summary(cfg, name, spec, res):
    sat = '  <-- CLOSE TO SATURATION' if abs(res['v_dc_mean']) > 0.9 * spec['pd_max_hiz_V'] else ''
    if not sat and abs(res['v_dc_mean']) > res['v_linear_max']:
        sat = '  <-- above %.2f V, where the detector characterization showed it linear' % res['v_linear_max']
    shot = ('   shot-noise RIN %.1f dBc/Hz' % res['rin_shot_db']) if np.isfinite(res['rin_shot_db']) else ''
    power = ('%.4g mW on the detector' % (1e3 * res['p_avg_w'])) if np.isfinite(res['p_avg_w']) else 'optical power not known'
    print('\n[%s] Vdc %.4f V (dark %.4f V) -> %s%s%s' % (name, res['v_dc_mean'], res['v_dark'], power, shot, sat))
    if np.isfinite(res.get('p_other_arm_w', np.nan)):
        bt.detail('[%s] other arm of the splitter (SPLIT_RATIO = %.4g): %.4g mW' % (name, cfg.SPLIT_RATIO, 1e3 * res['p_other_arm_w']))
    decades = [f for f in 10.0 ** np.arange(0, 12) if res['f'][0] <= f <= res['f'][-1]]
    finite_unc = np.isfinite(res['unc_db']) if 'unc_db' in res else np.zeros(len(res['f']), bool)

    has_cal = 'calibrated' in res and np.isfinite(res['unc_db']).any()      # a response table was applied

    def mark(f):                                           # '*' = RIN at a frequency where the response is not fully calibrated
        sel = (res['f'] >= f / 1.1) & (res['f'] <= f * 1.1)
        return '*' if has_cal and sel.any() and not np.all(res['calibrated'][sel] == CAL_FULL) else ''
    print('[%s] RIN (dBc/Hz): %s' % (name, '   '.join('%s: %.1f%s' % (_hz(f), rin_at(res, f), mark(f)) for f in decades)))
    if has_cal and not np.all(res['calibrated'] == CAL_FULL):
        print('[%s] %sdetector response only weakly / not calibrated in part of the range: see the start of the log'
              % (name, '* = ' if any(mark(f) for f in decades) else ''))
    print('[%s] integrated %s - %s: %.4g %% rms (%.0f %% of the points > %g dB above the background)'
          % (name, _hz(res['f'][0]), _hz(res['f'][-1]), 100 * res['rin_rms'], 100 * res['valid_fraction'],
             cfg.MIN_ABOVE_BACKGROUND_DB))
    bt.detail('[%s] integrated as measured (no background subtraction): %.4g %% rms' % (name, 100 * res['rin_rms_raw']))
    if res['background'] and res['valid_fraction'] < 0.5:
        bt.warn('[%s] most of the spectrum is at the measurement floor: more optical power or a lower '
                'ESA_REF_LEVEL_DBM is needed.' % name)


# =============================================================================
# Saving: csv, plot, h5
# =============================================================================

# =============================================================================
# HighFinesse comparison: a HighFinesse LWA RIN measurement taken at the same time (other arm of a splitter)
# =============================================================================

HF_IMAGES = ('*.png', '*.jpg', '*.jpeg', '*.bmp')

COMPARE_COLUMNS = [('frequency_Hz', 'f'), ('esa_rin_dBc_Hz', 'esa_db'), ('esa_measurement_floor_dBc_Hz', 'floor_db'),
                   ('highfinesse_rin_as_exported_dB_Hz', 'hf_raw_db'),
                   ('highfinesse_db_averaging_correction_dB', 'hf_corr_db'),
                   ('highfinesse_rin_corrected_dB_Hz', 'hf_db'), ('esa_minus_highfinesse_corrected_dB', 'diff_db')]

# -----------------------------------------------------------------------------
# HighFinesse averaging: it averages its spectra in dB, NOT in power
# -----------------------------------------------------------------------------
HF_AVERAGING_DOC = """\
The HighFinesse LWA averages its 'Av count' = N spectra in dB (mean of 10 log10 of each spectrum), not in power.
For noise this reads LOW: every FFT line of a single spectrum is exponentially distributed, and the mean of its
logarithm lies 10 gamma / ln 10 = 2.507 dB below the logarithm of its mean (gamma = Euler's constant) - for any N.
(Measured 2026-10-17 with N = 1, 2, 5, 10, 20 on one laser: the levels and the point-to-point scatter follow this
exactly; power averaging would have left the level unchanged.)

This script averages the HighFinesse FFT lines in LINEAR units in the logarithmic bins (as the ESA RIN). A linear mean
of lines that are themselves dB-averages of N spectra lies
        bias(N) = 10 N log10( Gamma(1 + 1/N) )   dB
below the true power spectral density:  N = 1: 0,  2: -1.05,  5: -1.86,  10: -2.17,  20: -2.33 dB.
With HIGHFINESSE_DB_AVERAGING_CORRECTION = True, -bias(N) (N from 'Av count' in the file) is ADDED to the binned
HighFinesse RIN before it is compared or plotted as 'corrected'. The file itself and the faint 'every FFT line' curve
are left as exported (those lines read 2.51 dB low on average for noise). Valid for broadband noise; a steady tone is
not biased by dB averaging, so the correction over-corrects narrow lines by the same amount."""


def hf_av_count(header):
    """Number of spectra the HighFinesse averaged, from its file header ('Av count'; 'Averaging = 0' or 'Av count = 0'
    = one single spectrum) -> int >= 1, or None if the header does not say."""
    try:
        n = int(float(str(header.get('Av count', '')).strip()))
    except ValueError:
        return None
    if str(header.get('Averaging', '1')).strip() == '0':
        n = 1
    return max(n, 1)


def hf_db_averaging_bias_db(n):
    """Level of a LINEAR mean over many FFT lines that are each the mean of n spectra in dB, relative to the true
    power spectral density (dB, <= 0): 10 n log10(Gamma(1 + 1/n)). See HF_AVERAGING_DOC."""
    return 10.0 * n * np.log10(math.gamma(1.0 + 1.0 / n))


def prepare_highfinesse(cfg, hf):
    """Decide the dB-averaging correction of one HighFinesse file (stored in hf, used by bin_highfinesse):
        hf['av_count']        N from the header (None = unknown)
        hf['correction_db']   dB ADDED to the binned HighFinesse RIN (0 if switched off or N unknown)
        hf['correction_text'] one line saying what was done (printed, in the plots and in the h5)"""
    n = hf_av_count(hf['header'])
    hf['av_count'] = n
    if not getattr(cfg, 'HIGHFINESSE_DB_AVERAGING_CORRECTION', True):
        hf['correction_db'], hf['corrected'] = 0.0, False
        hf['correction_text'] = ('HighFinesse NOT corrected for its dB averaging (HIGHFINESSE_DB_AVERAGING_CORRECTION = '
                                 'False): it reads %s low for noise' % ('%.2f dB' % -hf_db_averaging_bias_db(n) if n else
                                                                         'up to 2.51 dB'))
    elif n is None:
        hf['correction_db'], hf['corrected'] = 0.0, False
        hf['correction_text'] = ('HighFinesse NOT corrected: "Av count" missing in the file header, so its dB-averaging '
                                 'bias (up to -2.51 dB) is unknown')
    elif 'python power average' in str(hf['header'].get('Binning mode', '')).lower():
        hf['correction_db'], hf['corrected'] = 0.0, True
        hf['correction_text'] = ('HighFinesse file written by Python (%s): power-averaged, so no dB-averaging correction '
                                 'is needed (+0.00 dB)' % hf['header']['Binning mode'])
    else:
        hf['correction_db'], hf['corrected'] = abs(hf_db_averaging_bias_db(n)), True
        if n == 1:
            hf['correction_text'] = ('HighFinesse: one single spectrum (Av count 1) - not averaged, so no dB-averaging '
                                     'correction is needed (+0.00 dB)')
        else:
            hf['correction_text'] = ('HighFinesse corrected %+.2f dB: it averages its %d spectra in dB, not in power, '
                                     'which reads noise %.2f dB low after the linear mean in the bins'
                                     % (hf['correction_db'], n, hf['correction_db']))
    return hf


def highfinesse_dir(cfg, label_folder=None):
    """HIGHFINESSE_FOLDER: a name = a subfolder of the label folder (SAVE_FOLDER/<label>/<name>), so the HighFinesse
    files sit with the measurement they belong to; or an absolute path = one folder for everything.
    Without label_folder a name is taken in SAVE_FOLDER (where it was before 2026-10-20)."""
    d = cfg.HIGHFINESSE_FOLDER
    return d if os.path.isabs(d) else os.path.join(label_folder or cfg.SAVE_FOLDER, d)


def prepare_label_folder(cfg, label):
    """Create SAVE_FOLDER/<label>/ and (COMPARE_HIGHFINESSE) its HighFinesse folder BEFORE anything is measured,
    so the HighFinesse software can be pointed at it in advance. -> the label folder."""
    folder = os.path.join(cfg.SAVE_FOLDER, label)
    os.makedirs(folder, exist_ok=True)
    if getattr(cfg, 'COMPARE_HIGHFINESSE', False) and not hf_python_enabled(cfg):   # Python capture: no files to save
        d = highfinesse_dir(cfg, folder)
        os.makedirs(d, exist_ok=True)
        print('HighFinesse files: save them in  %s' % d)
    return folder


def parse_highfinesse(path):
    """HighFinesse LWA text export (RIN mode) -> dict(file, header, f, db, binned_export, image) in dB/Hz.

    Save it as 'raw data': one row per FFT line (50 Hz apart up to 10 MHz) of the spectrum averaged 'Av count' times.
    'Binned data' is a 2048-point display buffer with two rows per point - equal where the point is one FFT line
    (below ~60 kHz), the MAX and MIN of the lines in it above. It holds no average, so it is not compared
    (binned_export = True; 'db' is then the max of each point)."""
    header, rows = {}, []
    with open(path, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            line = line.strip()
            if line.startswith('#'):
                key, _, val = line[1:].partition('=')
                header[key.strip()] = val.strip()
                continue
            parts = line.split(',')
            try:
                rows.append((float(parts[0]), float(parts[1])))
            except (ValueError, IndexError):
                continue                                   # column title line
    if not rows:
        raise ValueError('%s: no data rows' % os.path.basename(path))
    if 'RIN' not in header.get('Outputmode', 'RIN').upper():
        print('  WARNING: %s is not a RIN export (Outputmode = %s)' % (os.path.basename(path), header.get('Outputmode')))
    f_all, y_all = np.array(rows).T
    f, inv, count = np.unique(f_all, return_inverse=True, return_counts=True)
    db = np.full(len(f), -np.inf)
    np.maximum.at(db, inv, y_all)
    return {'file': os.path.normpath(path), 'header': header, 'f': f, 'db': db,
            'binned_export': bool((count > 1).any()), 'image': None,
            'av_count': hf_av_count(header), 'correction_db': 0.0, 'corrected': False,
            'correction_text': 'HighFinesse as exported (prepare_highfinesse not called)'}


def bin_highfinesse(hf, per_decade, f_lo=0.0, f_hi=np.inf, corrected=True):
    """HighFinesse RIN between f_lo and f_hi, averaged in LINEAR units in the same logarithmic bins as the ESA RIN
    -> (f, dB/Hz). corrected=True adds hf['correction_db'] (its dB-averaging correction, see HF_AVERAGING_DOC and
    prepare_highfinesse); corrected=False = the bins of the file as exported."""
    sel = (hf['f'] >= f_lo) & (hf['f'] <= f_hi)
    if not sel.any():
        return np.array([]), np.array([])
    fb, yb = log_bin(hf['f'][sel], 10 ** (hf['db'][sel] / 10.0), per_decade)
    return fb, _db(yb) + (hf.get('correction_db', 0.0) if corrected else 0.0)


def _bin_id(f_bin, per_decade):
    """Number of the log_bin bin a bin frequency (geometric mean of its members) lies in."""
    return np.floor(np.log10(f_bin) * per_decade + 1e-9).astype(int)


def compare_highfinesse(cfg, res, hf):
    """ESA RIN of one channel (binned, background subtracted) vs the HighFinesse RIN averaged in the SAME bins, over
    the ESA frequency range only -> dict(f, esa_db, floor_db, hf_db, diff_db, median_db, n_compared, bands).

    Both are linear means of the points in each bin, so ESA - HighFinesse compares the same frequencies with the same
    weight. The HighFinesse bins are CORRECTED for its dB averaging (hf['correction_db'], see HF_AVERAGING_DOC);
    'hf_raw_db' holds them as exported. 'bands' = difference of the linear means per decade. Bins where the ESA RIN is
    at its measurement floor (NaN) are not compared."""
    nb = cfg.BINS_PER_DECADE
    b = res['binned']
    fh, hdb = bin_highfinesse(hf, nb, res['f'][0], res['f'][-1], corrected=True)
    _, ie, ih = np.intersect1d(_bin_id(b['f'], nb), _bin_id(fh, nb), return_indices=True)
    f, esa, hfv = b['f'][ie], b['rin_db'][ie], hdb[ih]
    corr = float(hf.get('correction_db', 0.0))
    diff = esa - hfv
    ok = np.isfinite(diff)
    lin = lambda x: 10 ** (np.asarray(x) / 10.0)
    bands = {}
    for a in 10.0 ** np.arange(0, 11):
        dec = ok & (f >= a) & (f < 10 * a)
        if dec.sum() >= 3:
            bands['%s-%s' % (_hz(a), _hz(10 * a))] = float(_db(lin(esa[dec]).mean()) - _db(lin(hfv[dec]).mean()))
    return {'f': f, 'esa_db': esa, 'floor_db': b['floor_db'][ie], 'hf_db': hfv, 'hf_raw_db': hfv - corr,
            'hf_corr_db': np.full(len(f), corr), 'diff_db': diff, 'correction_db': corr,
            'median_db': float(np.median(diff[ok])) if ok.any() else np.nan, 'n_compared': int(ok.sum()), 'bands': bands}


def format_bands(c):
    return '   '.join('%s: %+.2f' % kv for kv in c['bands'].items()) + \
        '   | median of %d bins: %+.2f' % (c['n_compared'], c['median_db'])


def _hf_state(hf):
    if _hf_is_python(hf):
        return 'Python power average of %d captures, no correction needed' % hf['n_captures']
    return 'corrected' if hf.get('corrected') else 'as exported, NOT corrected'


def print_compare(name, c, hf):
    bt.detail('[%s] %s' % (name, hf['correction_text']))
    print('[%s] ESA - HighFinesse, dB: %s' % (name, format_bands(c)))


def collect_highfinesse(cfg, t_start, base):
    """After the ESA measurement: wait until the HighFinesse RIN file ('raw data' export) and a screenshot, saved
    after t_start, are there. The newest of each is used and copied next to the ESA data as <base>_highfinesse.txt /
    <base>_highfinesse_screenshot.<ext>. -> parsed dict, or None if skipped.
    They are looked for in the HighFinesse folder of the label folder that base is in."""
    d = highfinesse_dir(cfg, os.path.dirname(base))
    since = datetime.fromtimestamp(t_start).strftime('%H:%M:%S')
    new = lambda patterns: sorted((p for pat in patterns for p in glob.glob(os.path.join(d, pat))
                                   if os.path.getmtime(p) > t_start), key=os.path.getmtime)
    msg = ('HIGHFINESSE: stop its measurement and SAVE in\n  %s\n'
           '    - the RIN spectrum as "raw data" (.txt) - NOT "binned data" (only max / min per display point)\n'
           '    - a screenshot of the HighFinesse window (.png / .jpg / .bmp)\n'
           '  ENTER when saved   s = continue without the HighFinesse comparison : ' % d)
    while True:
        bt.PROMPT_LOG.append((datetime.now().isoformat(), 'HighFinesse: save'))
        ans = bt.prompt('\n' + '=' * 78 + '\n' + msg).strip().lower()
        if ans == 's':
            print('  no HighFinesse comparison for this measurement')
            return None
        txt = new(['*.txt'])
        if not txt:
            print('  no .txt saved in %s since %s - try again' % (d, since))
            continue
        try:
            hf = parse_highfinesse(txt[-1])
        except Exception as e:
            print('  %s cannot be read (%s) - try again' % (os.path.basename(txt[-1]), e))
            continue
        if hf['binned_export']:
            print('  %s is a "binned data" export (max / min per display point, no average): export it again as '
                  '"raw data"' % os.path.basename(txt[-1]))
            continue
        imgs = new(HF_IMAGES)
        if imgs or ans == 'n':
            break
        msg = ('  no screenshot saved in %s since %s.\n  ENTER after saving one   n = continue without a screenshot   '
               's = continue without the HighFinesse comparison : ' % (d, since))
    hf['image'] = os.path.normpath(imgs[-1]) if imgs else None
    shutil.copy2(hf['file'], base + '_highfinesse.txt')
    if hf['image']:
        shutil.copy2(hf['image'], base + '_highfinesse_screenshot' + os.path.splitext(hf['image'])[1].lower())
    h = hf['header']
    print('  HighFinesse: %s (its timestamp %s, Av count %s, optical power %s; ESA measurement started %s)%s'
          % (os.path.basename(hf['file']), h.get('Timestamp', '?'), h.get('Av count', '?'), h.get('OpticalPower', '?'),
             since, '' if hf['image'] else ' - no screenshot'))
    prepare_highfinesse(cfg, hf)
    print('  %s' % hf['correction_text'])
    return hf


# -----------------------------------------------------------------------------
# HighFinesse captured from Python (HIGHFINESSE_SOURCE = 'python')
# -----------------------------------------------------------------------------
HF_PYTHON_DOC = """\
HIGHFINESSE_SOURCE = 'python': the HighFinesse spectra are read straight from the running HighFinesse GUI
(LWA_Control.exe) by HighFinesse_LWA/lwa_utils.py - no export, no file prompt. While the ESA sweeps, n single
captures are taken and averaged in LINEAR power, 10 log10(mean(10^(RIN_dB/10))), exactly as the ESA averages its
sweeps (RMS detector, power average). n = HF_AVERAGES, or with None the same number as the ESA (ESA_AVERAGES).
A power average has no dB-averaging bias, so no correction is added (correction_db = 0). Every single capture is
kept in the h5 (HF_SAVE_CAPTURES). Verified 2026-10-21: a Python capture equals the GUI's raw export of the same
capture (to the 1e-10 digits of the export), ~0.5 s per capture.
GUI: Noise mode = RIN (checked at the start), Digitizer Averaging = Off (cannot be read remotely - check it)."""


def hf_python_enabled(cfg):
    return bool(getattr(cfg, 'COMPARE_HIGHFINESSE', False)) and getattr(cfg, 'HIGHFINESSE_SOURCE', 'file') == 'python'


def hf_n_average(cfg, esa_averages):
    """Captures per HighFinesse measurement: HF_AVERAGES, or (None) as many as the ESA sweeps it is compared with."""
    n = getattr(cfg, 'HF_AVERAGES', None)
    return int(n) if n else int(esa_averages)


def import_lwa_utils():
    """HighFinesse_LWA/lwa_utils.py (next to this folder in the repository)."""
    d = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'HighFinesse_LWA'))
    if d not in sys.path:
        sys.path.insert(0, d)
    import lwa_utils
    return lwa_utils


class HighFinessePython:
    """The HighFinesse LWA through its running GUI: n single captures, power-averaged in Python (HF_PYTHON_DOC).
    start(n) runs them in a background thread (while the ESA sweeps), join() returns the average."""

    def __init__(self, cfg):
        self.lu = lu = import_lwa_utils()
        self.cfg = cfg
        self.timeout_s = float(getattr(cfg, 'HF_CAPTURE_TIMEOUT_S', 60.0))
        self.datasets = tuple(getattr(cfg, 'HF_DATASETS', ('noise', 'lineshape')))
        self.lwa = lu.LWA1k(verbose=False)                 # raises LWAError with the reason if the GUI is not there
        self.source_file = lu.__file__
        st = self.lwa.status()
        if not lu.states_nominal(st['states']):
            bt.warn('HighFinesse instrument state %s is not nominal (digitizer / analyzer connected, in range)'
                    % st['states'])
        try:                                               # test capture: RIN mode? lineshape evaluated in this mode?
            cap = self.lwa.capture(self.datasets, min(self.timeout_s, 15.0), results=False)
        except lu.LWAError:
            if self.datasets == ('noise',):
                raise
            self.datasets = ('noise',)
            print('NOTE: the HighFinesse delivered no lineshape - only the noise spectrum is requested from now on '
                  '(this switches its lineshape Autoeval to Inactive)')
            cap = self.lwa.capture(self.datasets, self.timeout_s, results=False)
        if lu.detect_scale(cap['noise']['y']) != 'db':
            raise RuntimeError('The HighFinesse GUI is in FN mode: set Analyzer -> Noise mode = RIN, then start again')
        self.n_points = len(cap['noise']['y'])
        bt.detail('HighFinesse (Python, %s): RIN mode, %d lines %s - %s, test capture %.2f s, state %s'
                  % (os.path.basename(self.lwa.gui_path or 'LWA_Control.exe'), self.n_points, _hz(cap['noise']['x'][0]),
                     _hz(cap['noise']['x'][-1]), cap['duration_s'], st['states']))
        print('HighFinesse: connected, RIN mode. Keep its Digitizer Averaging OFF (cannot be checked remotely).')
        self._thread, self._result, self._error = None, None, None

    def acquire(self, n, stop=None):
        caps = []
        for _ in range(n):
            if stop is not None and stop.is_set():
                break
            caps.append(self.lwa.capture(self.datasets, self.timeout_s, results=False))
        if not caps:
            raise RuntimeError('no HighFinesse capture')
        return self.lu.average_captures(caps, ('noise',), {'noise': 'db'}, mode='power')

    def start(self, n):
        import threading
        self._result, self._error = None, None
        self._stop = threading.Event()

        def run():
            try:
                self._result = self.acquire(n, self._stop)
            except BaseException as e:                     # reported by join(); never lose the ESA measurement
                self._error = e
        self._n = n
        self._thread = threading.Thread(target=run, name='HighFinesse', daemon=True)
        self._thread.start()

    def join(self):
        """-> the averaged measurement (lwa_utils.average_captures), or None after a failure (printed)."""
        if self._thread is None:
            return None
        self._thread.join()
        self._thread = None
        if self._error is not None:
            bt.warn('HighFinesse capture failed (%s) - no HighFinesse comparison for this measurement' % self._error)
            return None
        m = self._result
        bt.detail('  HighFinesse: %d captures (power-averaged) in %.1f s, %.2f s each'
                  % (m['n'], m['duration_s'], m['duration_s'] / m['n']))
        if not m['states_nominal']:
            bt.warn('HighFinesse instrument state was NOT nominal during the captures')
        return m

    def abort(self):
        if self._thread is not None:
            self._stop.set()
            self._thread.join(timeout=2 * self.timeout_s)
            self._thread = None


def hf_from_python(cfg, meas, base=None, write_txt=False):
    """Averaged Python capture -> the same dict as parse_highfinesse + prepare_highfinesse give for a file, so every
    comparison / plot works unchanged. write_txt: also <base>_highfinesse.txt in the GUI export layout (Averaging = 0:
    rin_compare_highfinesse.py / hf_av_count then add no correction - right for a power average)."""
    lu = import_lwa_utils()
    nz = meas['noise']
    n, t0 = int(meas['n']), float(meas['t_start'])
    caps = meas['captures']
    header = {'Device': 'LWA-1k 1550 (captured with lwa_utils.py)', 'Outputmode': 'RIN mode',
              'Timestamp': datetime.fromtimestamp(t0).strftime('%H:%M:%S'), 'Averaging': '0', 'Av count': '0',
              'Binning mode': 'raw; Python power average of %d capture(s)' % n, 'Source': 'python',
              'Captures': str(n), 'Duration_s': '%.2f' % meas['duration_s'],
              'States': json.dumps(caps[-1].get('states', {}))}
    path = None
    if write_txt and base:
        path = base + '_highfinesse.txt'
        lu.write_gui_format(path, nz['x'], nz['y'], fn=False, n_avg=n, averaging='power', t=t0)
        bt.detail('  Saved: %s' % path)
    return {'file': os.path.normpath(path) if path else 'HighFinesse Python capture (power average of %d)' % n,
            'header': header, 'f': np.asarray(nz['x'], float), 'db': np.asarray(nz['y'], float),
            'binned_export': False, 'image': None, 'source': 'python', 'av_count': n, 'n_captures': n,
            'correction_db': 0.0, 'corrected': True,
            'correction_text': ('HighFinesse read from Python: power average of %d single captures, as the ESA averages '
                                '- no dB-averaging correction needed (+0.00 dB)' % n),
            'captures_db': np.asarray(nz['all']), 'capture_t_start_unix_s': np.array([c['t_start'] for c in caps]),
            'capture_duration_s': np.array([c['duration_s'] for c in caps]), 't_start_unix_s': t0,
            'duration_s': float(meas['duration_s']), 'states_nominal': bool(meas['states_nominal'])}


def _hf_is_python(hf):
    return hf.get('source') == 'python'


def _hf_colour(n_channels):
    return bt.CATEGORICAL[n_channels] if n_channels < len(bt.CATEGORICAL) else bt.INK2


def rin_plot_limits(results, hf, per_decade):
    """Axis limits shared by the ESA, HighFinesse and comparison plots, so they can be laid over each other."""
    xs = [hf['f'][0], hf['f'][-1]]
    ys = [bin_highfinesse(hf, per_decade)[1], np.percentile(hf['db'], [0.5, 99.5])]
    for res in results.values():
        b = res['binned']
        xs += [res['f'][0], res['f'][-1]]
        ys += [b['rin_db'], b['floor_db'], [res['rin_shot_db']]]
    y = np.concatenate([np.ravel(v) for v in ys])
    y = y[np.isfinite(y)]
    return (min(xs) / 1.2, max(xs) * 1.2), (5 * np.floor(y.min() / 5) - 2, 5 * np.ceil(y.max() / 5) + 2)


def make_highfinesse_rin_report(cfg, label, stamp, hf, n_channels, base_path, lims=None):
    """The HighFinesse RIN on its own: every FFT line of the raw export (faint, as exported), the same logarithmic bins
    as the ESA RIN (linear mean) as exported (thin dashed) and corrected for its dB averaging (bold, what is compared).
    Saved as PDF and SVG, with the axes of the ESA plot when lims is given."""
    nb = cfg.BINS_PER_DECADE
    fb, db = bin_highfinesse(hf, nb, corrected=True)
    _, db_raw = bin_highfinesse(hf, nb, corrected=False)
    h, colour = hf['header'], _hf_colour(n_channels)
    corr = hf.get('correction_db', 0.0)
    with plt.rc_context({'pdf.fonttype': 42, 'font.family': 'sans-serif', 'font.size': 9}):
        fig, ax = plt.subplots(figsize=(8.5, 5.0))
        fig.patch.set_facecolor(bt.SURFACE)
        spacing = _hz(float(np.median(np.diff(hf['f']))))
        ax.plot(hf['f'], hf['db'], color=colour, lw=0.5, alpha=0.3, rasterized=True,
                label=('every FFT line (%d, %s apart), power average of %d captures' % (len(hf['f']), spacing,
                                                                                      hf['n_captures']))
                if _hf_is_python(hf) else
                ('every FFT line as exported (%d, %s apart; dB-averaged: noise reads 2.51 dB low)' % (len(hf['f']), spacing)))
        if corr:
            ax.plot(fb, db_raw, '--', color=colour, lw=0.9, label='%d bins per decade, linear mean, as exported' % nb)
        if _hf_is_python(hf):
            lab = '%d bins per decade, linear mean (Python power average, no correction needed)' % nb
        elif hf.get('corrected'):
            lab = ('%d bins per decade, linear mean, corrected %+.2f dB (dB averaging, Av count %s)'
                   % (nb, corr, hf.get('av_count')))
        else:
            lab = '%d bins per decade, linear mean, as exported (NOT corrected)' % nb
        ax.plot(fb, db, color=colour, lw=1.6, label=lab)
        ax.set_xscale('log')
        if lims:
            ax.set_xlim(lims[0])
            ax.set_ylim(lims[1])
        info = ',  '.join('%s %s' % (k, h[k]) for k in ('Timestamp', 'OpticalPower', 'Av count', 'Range[V]') if k in h)
        ax.set_title('HighFinesse RIN   %s   %s\n%s\n%s\n%s' % (label, stamp, os.path.basename(hf['file']), info,
                                                             hf.get('correction_text', '')),
                     loc='left', color=bt.INK, fontsize=9)
        ax.set_ylabel('RIN (dB/Hz)')
        ax.set_xlabel('Frequency (Hz)')
        bt._style_axes(ax)
        ax.legend(fontsize=8, frameon=False, labelcolor=bt.INK2)
        fig.tight_layout()
        _finish(fig, base_path, show=False)


def make_compare_report(cfg, label, stamp, results, hf, cmp, base_path, lims=None, show=False):
    """ESA RIN of every channel and the HighFinesse RIN in the same bins (top), ESA - HighFinesse per bin (bottom)."""
    fb, db = bin_highfinesse(hf, cfg.BINS_PER_DECADE, corrected=True)
    corr = hf.get('correction_db', 0.0)
    with plt.rc_context({'pdf.fonttype': 42, 'font.family': 'sans-serif', 'font.size': 9}):
        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(8.5, 7.6), sharex=True, gridspec_kw={'height_ratios': [3, 1.5]})
        fig.patch.set_facecolor(bt.SURFACE)
        state = (_hf_state(hf) if _hf_is_python(hf) else
                 ('corrected %+.2f dB for its dB averaging' % corr) if hf.get('corrected') else 'as exported, NOT corrected')
        ax1.plot(fb, db, color=_hf_colour(len(results)), lw=1.6,
                 label=('HighFinesse LWA, %s (%s)' % (state, hf['header'].get('Timestamp', '?'))) if _hf_is_python(hf) else
                 ('HighFinesse LWA, %s (%s, %s)' % (state, os.path.basename(hf['file']), hf['header'].get('Timestamp', '?'))))
        spread = [3.0]
        for i, (name, res) in enumerate(results.items()):
            c, b, d = bt.CATEGORICAL[i], res['binned'], cmp[name]
            shade_uncalibrated((ax1, ax2), b, name)
            ax1.plot(b['f'], b['rin_db'], color=c, lw=1.4, label='%s  RIN (ESA, background subtracted)' % name)
            if np.isfinite(b['floor_db']).any():
                ax1.plot(b['f'], b['floor_db'], ':', color=c, lw=1.0, label='%s  ESA measurement floor' % name)
            ax2.plot(d['f'], d['diff_db'], color=c, lw=1.4,
                     label='%s - HighFinesse  (median %+.2f dB)' % (name, d['median_db']))
            if np.isfinite(d['diff_db']).any():
                spread.append(np.nanpercentile(np.abs(d['diff_db']), 98))
        ax1.set_ylabel('RIN (dBc/Hz), single-sided\n(%d bins per decade)' % cfg.BINS_PER_DECADE)
        ax1.set_title('RIN   %s   %s   ESA vs HighFinesse, measured at the same time\n%s'
                      % (label, stamp, hf.get('correction_text', '')), loc='left', color=bt.INK, fontsize=9)
        ax2.axhline(0, color=bt.AXIS, lw=0.9)
        for y in (-3, 3):                                  # a factor 2 = single- against double-sided spectrum
            ax2.axhline(y, color=bt.MUTED, ls='--', lw=0.8)
        lim = np.ceil(max(spread)) + 1
        ax2.set_ylim(-lim, lim)
        ax2.set_ylabel('ESA - HighFinesse\n(%s), dB\n(dashed: +-3 dB = factor 2)' % _hf_state(hf).split(',')[0])
        ax2.set_xlabel('Frequency (Hz)')
        for ax in (ax1, ax2):
            ax.set_xscale('log')
            bt._style_axes(ax)
            ax.legend(fontsize=8, frameon=False, labelcolor=bt.INK2)
        if lims:
            ax1.set_xlim(lims[0])
            ax1.set_ylim(lims[1])
        fig.tight_layout()
        _finish(fig, base_path, show)


def save_highfinesse_outputs(cfg, label, stamp, results, hf, cmp, base, show=False):
    """Plots and tables of one ESA measurement + one HighFinesse file, all RIN plots on the same axes:
        <base>.pdf/.svg                   ESA RIN (make_rin_report)
        <base>_highfinesse.pdf/.svg       HighFinesse RIN
        <base>_vs_highfinesse.pdf/.svg    both + ESA - HighFinesse (shown if show)
        <base>_vs_highfinesse_<ch>.csv    the compared bins"""
    for name, c in cmp.items():
        save_csv('%s_vs_highfinesse_%s.csv' % (base, name), c, COMPARE_COLUMNS)
    lims = rin_plot_limits(results, hf, cfg.BINS_PER_DECADE)
    make_rin_report(cfg, label, stamp, results, base, lims=lims)
    make_highfinesse_rin_report(cfg, label, stamp, hf, len(results), base + '_highfinesse', lims)
    make_compare_report(cfg, label, stamp, results, hf, cmp, base + '_vs_highfinesse', lims, show)


def _write_highfinesse(hf_group, cfg, hf, cmp):
    ckw = dict(compression='gzip', compression_opts=6, shuffle=True)
    hf_group.attrs['file'] = hf['file']
    hf_group.attrs['image'] = hf['image'] or 'None'
    hf_group.attrs['header_json'] = json.dumps(hf['header'])
    hf_group.attrs['compared'] = ('ESA rin_dBc_Hz (binned) - HighFinesse averaged in linear units in the same '
                                  'logarithmic bins, over the ESA frequency range, PLUS db_averaging_correction_dB')
    hf_group.attrs['av_count'] = hf.get('av_count') if hf.get('av_count') is not None else -1
    hf_group.attrs['db_averaging_correction_dB'] = float(hf.get('correction_db', 0.0))
    hf_group.attrs['db_averaging_correction'] = hf.get('correction_text', '')
    hf_group.attrs['db_averaging_doc'] = HF_AVERAGING_DOC
    hf_group.attrs['source'] = hf.get('source', 'file')
    hf_group.create_dataset('frequency_Hz', data=hf['f'], **ckw)
    hf_group.create_dataset('rin_dB_Hz', data=hf['db'], **ckw)                    # every FFT line
    if _hf_is_python(hf):
        hf_group.attrs['python_doc'] = HF_PYTHON_DOC
        hf_group.attrs['n_captures'] = hf['n_captures']
        hf_group.attrs['t_start_unix_s'], hf_group.attrs['duration_s'] = hf['t_start_unix_s'], hf['duration_s']
        hf_group.attrs['states_nominal'] = hf['states_nominal']
        hf_group['rin_dB_Hz'].attrs['note'] = ('power average of the %d captures: 10 log10(mean(10^(captures/10))) - '
                                               'no dB-averaging bias' % hf['n_captures'])
        hf_group.create_dataset('capture_t_start_unix_s', data=hf['capture_t_start_unix_s'])
        hf_group.create_dataset('capture_duration_s', data=hf['capture_duration_s'])
        if getattr(cfg, 'HF_SAVE_CAPTURES', True) and hf.get('captures_db') is not None:
            ds = hf_group.create_dataset('captures_dB_Hz', data=np.asarray(hf['captures_db'], np.float32), **ckw)
            ds.attrs['note'] = 'every single capture as the GUI published it (dB/Hz), one row per capture'
    else:
        hf_group['rin_dB_Hz'].attrs['note'] = 'as exported (dB-averaged: noise reads 2.51 dB low on average)'
    fb, db = bin_highfinesse(hf, cfg.BINS_PER_DECADE, corrected=True)
    bg = hf_group.create_group('binned')
    bg.attrs['note'] = 'linear mean in the logarithmic bins; rin_corrected = rin_as_exported + db_averaging_correction_dB'
    bg.create_dataset('frequency_Hz', data=fb, **ckw)
    bg.create_dataset('rin_as_exported_dB_Hz', data=bin_highfinesse(hf, cfg.BINS_PER_DECADE, corrected=False)[1], **ckw)
    bg.create_dataset('rin_corrected_dB_Hz', data=db, **ckw)
    for name, path in (('file_bytes', hf['file']), ('image_bytes', hf['image'])):
        if path and os.path.isfile(path) and not _hf_is_python(hf):     # a Python .txt is written from rin_dB_Hz
            hf_group.create_dataset(name, data=np.frombuffer(open(path, 'rb').read(), np.uint8), compression='gzip')
    for ch, c in cmp.items():
        g = hf_group.create_group('compared_' + ch)
        for col, key in COMPARE_COLUMNS:
            g.create_dataset(col, data=c[key], **ckw)
        g.attrs['median_dB'] = c['median_db']
        g.attrs['bands_json'] = json.dumps(c['bands'])
        g.attrs['highfinesse_db_averaging_correction_dB'] = c['correction_db']


def load_rin_h5(path):
    """Saved measurement (*_rin_data.h5) -> (cfg with the settings the plots need, label, stamp, laser start time,
    {channel: results as compute_rin returns them, without the per-segment data}), to compare it again later."""
    with h5py.File(path, 'r') as h:
        c = h['config'].attrs
        cfg = SimpleNamespace(BINS_PER_DECADE=int(c['BINS_PER_DECADE']),
                              MIN_ABOVE_BACKGROUND_DB=float(c['MIN_ABOVE_BACKGROUND_DB']))
        label, t_start = str(h.attrs['label']), str(h.attrs['laser_t_start'])
        results = {}
        for name, g in h['channels'].items():
            res = {k: float(v) for k, v in g.attrs.items() if isinstance(v, (float, int, np.floating, np.integer))}
            for col, key in CSV_COLUMNS:
                if key in OPTIONAL_COLUMNS and col not in g:
                    res[key] = np.full(len(g['frequency_Hz']), np.nan if key == 'unc_db' else 0.0)
                else:
                    res[key] = g[col][()]
            res['binned'] = {key: (g['binned'][col][()] if col in g['binned'] else np.full(len(g['binned/frequency_Hz']), np.nan))
                             for col, key in BINNED_COLUMNS}
            results[name] = res
    stamp = os.path.basename(path).split('_rin_data')[0]
    return cfg, label, stamp, t_start, results


def compare_saved(esa_h5, hf_txt, max_gap_min=30.0, show=False, db_averaging_correction=True):
    """Compare a saved ESA RIN measurement with a HighFinesse 'raw data' export (rin_compare_highfinesse.py).
    Output in <folder of esa_h5>/<stamp>_vs_<HighFinesse file name>/ (see save_highfinesse_outputs). -> comparisons
    db_averaging_correction: correct the HighFinesse for its dB averaging (HF_AVERAGING_DOC) - also for files measured
    before this correction existed, since it only depends on the 'Av count' in the HighFinesse file."""
    cfg, label, stamp, t_start, results = load_rin_h5(esa_h5)
    cfg.HIGHFINESSE_DB_AVERAGING_CORRECTION = bool(db_averaging_correction)
    if not cfg.BINS_PER_DECADE:
        raise ValueError('%s was saved with BINS_PER_DECADE = 0; the comparison needs logarithmic bins' % esa_h5)
    hf = prepare_highfinesse(cfg, parse_highfinesse(hf_txt))
    if hf['binned_export']:
        raise ValueError('%s is a "binned data" export (max / min per display point, no average): export the '
                         'HighFinesse spectrum as "raw data"' % hf_txt)
    gap = (os.path.getmtime(hf_txt) - datetime.fromisoformat(t_start).timestamp()) / 60.0
    print('ESA        : %s  (label %s, started %s)' % (esa_h5, label, t_start[:19]))
    print('HighFinesse: %s  (saved %.1f min after the ESA start, its timestamp %s, Av count %s)'
          % (hf_txt, gap, hf['header'].get('Timestamp', '?'), hf['header'].get('Av count', '?')))
    if not 0 <= gap <= max_gap_min:
        print('WARNING: the HighFinesse file was saved %.1f min %s the ESA measurement started - probably not the '
              'same measurement' % (abs(gap), 'before' if gap < 0 else 'after'))
    out = os.path.join(os.path.dirname(os.path.abspath(esa_h5)),
                       '%s_vs_%s' % (stamp, bt.safe_name(os.path.splitext(os.path.basename(hf_txt))[0])))
    os.makedirs(out, exist_ok=True)
    shutil.copy2(hf_txt, out)
    cmp = {name: compare_highfinesse(cfg, res, hf) for name, res in results.items()}
    for name, c in cmp.items():
        print_compare(name, c, hf)
    save_highfinesse_outputs(cfg, label, stamp, results, hf, cmp, os.path.join(out, stamp + '_rin'), show)
    return cmp


CSV_COLUMNS = [('frequency_Hz', 'f'), ('rbw_Hz', 'rbw'), ('esa_dBm', 'esa_dbm'), ('background_dBm', 'bg_dbm'),
               ('esa_psd_dBm_Hz', 'psd_dbm_hz'), ('background_psd_dBm_Hz', 'bg_psd_dbm_hz'), ('ac_path_loss_dB', 'loss_db'),
               ('v_dc_V', 'v_dc'), ('optical_noise_W2_Hz', 'opt_psd_w2_hz'), ('rin_as_measured_dBc_Hz', 'rin_raw_db'),
               ('rin_dBc_Hz', 'rin_db'), ('measurement_floor_dBc_Hz', 'floor_db'),
               ('response_uncertainty_dB', 'unc_db'), ('response_calibrated', 'calibrated')]    # 1 = calibrated, 0.5 = weakly, 0 = not
OPTIONAL_COLUMNS = ('unc_db', 'calibrated')            # files saved before these existed do not have them


BINNED_COLUMNS = [('frequency_Hz', 'f'), ('esa_psd_dBm_Hz', 'psd_dbm_hz'), ('background_psd_dBm_Hz', 'bg_psd_dbm_hz'),
                  ('rin_as_measured_dBc_Hz', 'rin_raw_db'), ('rin_dBc_Hz', 'rin_db'), ('measurement_floor_dBc_Hz', 'floor_db'),
                  ('response_uncertainty_dB', 'unc_db'), ('response_calibrated', 'calibrated')]


def save_csv(path, res, columns=CSV_COLUMNS):
    with open(path, 'w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow([name for name, _ in columns])
        for row in zip(*[res[key] for _, key in columns]):
            w.writerow(['%.9g' % x for x in row])
    bt.detail('  Saved: %s' % path)


_shown_fig = []        # the plot window of the previous measurement (closed when the next one is shown)


def close_shown_plots():
    while _shown_fig:
        plt.close(_shown_fig.pop())


def _finish(fig, base_path, show):
    """Save as PDF and SVG; then show the window (closed by the next close_shown_plots) or close the figure."""
    for ext in ('pdf', 'svg'):
        p = '%s.%s' % (base_path, ext)
        fig.savefig(p, bbox_inches='tight', facecolor=fig.get_facecolor())
        bt.detail('  Saved: %s' % p)
    if show:
        _shown_fig.append(fig)
        fig.show()
        plt.pause(0.5)
    else:
        plt.close(fig)


def shade_uncalibrated(axes, r, name=''):
    """Grey bands over the frequencies where the detector response is only weakly calibrated (light) or not calibrated
    (darker) (binned result r); labels on the first axis only. Nothing when no response table was applied."""
    unc, cal = np.asarray(r.get('unc_db', np.nan), float), np.asarray(r.get('calibrated', np.nan), float)
    if np.ndim(unc) == 0 or not np.isfinite(unc).any():
        return
    for level, alpha, text in ((CAL_WEAK, 0.14, 'detector response WEAKLY calibrated (rows applied, not verified)'),
                               (CAL_NONE, 0.28, 'detector response NOT calibrated (held value)')):
        band = cal == level
        if band.any():
            for k, ax in enumerate(axes):
                ax.fill_between(r['f'], 0, 1, where=band, transform=ax.get_xaxis_transform(), step='mid', color=bt.MUTED,
                                alpha=alpha, lw=0, label=('%s  %s' % (name, text)) if k == 0 else None)


def make_rin_report(cfg, label, stamp, results, base_path, show=False, lims=None):
    """RIN (top) and the ESA noise density it was computed from (bottom), log-binned. Saved as PDF and SVG.
    Grey band: the detector response is not calibrated there; the lighter band around the RIN is its uncertainty.
    lims = ((f_min, f_max), (rin_min, rin_max)): the axes of the HighFinesse plots (rin_plot_limits)."""
    with plt.rc_context({'pdf.fonttype': 42, 'font.family': 'sans-serif', 'font.size': 9}):
        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(8.5, 7.8), sharex=True, gridspec_kw={'height_ratios': [3, 2]})
        fig.patch.set_facecolor(bt.SURFACE)
        info = []
        for i, (name, res) in enumerate(results.items()):
            c, r = bt.CATEGORICAL[i], res['binned']
            shade_uncalibrated((ax1, ax2), r, name)
            ax1.plot(r['f'], r['rin_db'], '-', color=c, lw=1.4, label='%s  RIN' % name)
            if 'unc_db' in r and np.isfinite(r['unc_db']).any():
                ax1.fill_between(r['f'], r['rin_db'] - r['unc_db'], r['rin_db'] + r['unc_db'], color=c, alpha=0.18, lw=0,
                                 label='%s  uncertainty of the detector response (table)' % name)
            if np.isfinite(r['floor_db']).any():
                ax1.plot(r['f'], r['floor_db'], ':', color=c, lw=1.2, label='%s  measurement floor (laser blocked)' % name)
            if np.isfinite(res['rin_shot_db']):
                ax1.axhline(res['rin_shot_db'], color=c, ls='--', lw=1.0,
                            label='%s  shot-noise limit (%.1f dBc/Hz)' % (name, res['rin_shot_db']))
            ax2.plot(r['f'], r['psd_dbm_hz'], '-', color=c, lw=1.2, label='%s  laser on' % name)
            if np.isfinite(r['bg_psd_dbm_hz']).any():
                ax2.plot(r['f'], r['bg_psd_dbm_hz'], ':', color=c, lw=1.2, label='%s  laser blocked' % name)
            power = ('P = %.3g mW,  ' % (1e3 * res['p_avg_w'])) if np.isfinite(res['p_avg_w']) else ''
            if np.isfinite(res.get('p_other_arm_w', np.nan)):
                power += 'other arm %.3g mW (split %.4g),  ' % (1e3 * res['p_other_arm_w'], res['p_avg_w'] / res['p_other_arm_w'])
            wl = next((c['wavelength_nm'] for c in cfg.CHANNELS if c['name'] == name and c.get('wavelength_nm')), None)
            info.append('%s:  %sVdc = %.3f V,  %s%.3g %% rms (%s - %s)'
                        % (name, ('%g nm,  ' % wl) if wl else '', res['v_dc_mean'], power, 100 * res['rin_rms'],
                           _hz(res['f'][0]), _hz(res['f'][-1])))
        binning = ('%d bins per decade' % cfg.BINS_PER_DECADE) if cfg.BINS_PER_DECADE else 'every ESA point'
        ax1.set_ylabel('RIN (dBc/Hz), single-sided\n(%s)' % binning)
        ax1.set_title('RIN   %s   %s\n%s' % (label, stamp, '\n'.join(info)), loc='left', color=bt.INK, fontsize=10)
        ax2.set_ylabel('Noise at the ESA input (dBm/Hz)')
        ax2.set_xlabel('Frequency (Hz)')
        for ax in (ax1, ax2):
            ax.set_xscale('log')
            bt._style_axes(ax)
            ax.legend(fontsize=8, frameon=False, labelcolor=bt.INK2)
        if lims:
            ax1.set_xlim(lims[0])
            ax1.set_ylim(lims[1])
        fig.tight_layout()
        _finish(fig, base_path, show)


def _write_segments(group, segs, with_settings=True):
    ckw = dict(compression='gzip', compression_opts=6, shuffle=True)
    for s in segs:
        g = group.create_group('s%02d' % s['index'])
        g.create_dataset('frequency_Hz', data=s['f'], **ckw)
        g.create_dataset('trace_dBm', data=np.asarray(s['dbm'], np.float32), **ckw)
        for key, val in s.items():
            if key in ('f', 'dbm', 'settings', 'errors'):
                continue
            g.attrs[key] = bt._attr(val)
        if s.get('errors'):
            g.attrs['esa_errors'] = json.dumps(s['errors'])
        if with_settings and 'settings' in s:
            sg = g.create_group('esa_settings')
            for cmd, reply in s['settings'].items():
                sg.attrs[cmd] = reply


PM_COLUMNS = ('index', 'before_W', 'before_std_W', 'after_W', 'after_std_W', 't_before', 't_after')


def power_meter_summary(recs, dark_recs=None):
    """Readings of one power meter over a run (before + after every segment) -> mean / min / max (W) and the dark level
    (mean of the readings with the laser blocked, if the background was measured in this session)."""
    vals = np.array([r[k] for r in recs for k in ('before_W', 'after_W')], float)
    vals = vals[np.isfinite(vals)]
    dark = np.array([r[k] for r in (dark_recs or []) for k in ('before_W', 'after_W')], float)
    dark = dark[np.isfinite(dark)]
    return dict(mean_W=float(vals.mean()) if vals.size else float('nan'),
                min_W=float(vals.min()) if vals.size else float('nan'),
                max_W=float(vals.max()) if vals.size else float('nan'),
                n_values=int(vals.size), dark_W=float(dark.mean()) if dark.size else float('nan'))


def _write_power_meters(hf, R, laser, background):
    """/power_meters/<name>: laser/ (and background/) = one row per segment (PM_COLUMNS), attrs serial, wavelength, summary."""
    ckw = dict(compression='gzip', compression_opts=6, shuffle=True)
    pg = hf.create_group('power_meters')
    for pm in R.power_meters:
        g = pg.create_group(pm.name)
        g.attrs.update(serial=pm.serial, sensor=pm.sensor, wavelength_nm=pm.wavelength_nm, n_read=pm.n_read, unit='W',
                       note='mean (and std) of n_read readings right before and right after every ESA segment, like the '
                            'Keithley DC readings; background = laser blocked (dark level of the meter)')
        dark = ((background or {}).get('power_meters') or {}).get(pm.name)
        for key, val in power_meter_summary(laser['power_meters'][pm.name], dark).items():
            g.attrs[key] = val
        for what, recs in (('laser', laser['power_meters'][pm.name]), ('background', dark)):
            if not recs:
                continue
            sg = g.create_group(what)
            for col in PM_COLUMNS:
                data = [r[col] for r in recs]
                if col.startswith('t_'):
                    sg.create_dataset(col, data=data, dtype=h5py.string_dtype('utf-8'))
                else:
                    sg.create_dataset(col, data=np.asarray(data, float if col != 'index' else int), **ckw)


def write_sources(group, paths):
    """The exact source files (read back with bt.extract_script), with their sha256."""
    for path in paths:
        data = open(path, 'rb').read()
        ds = group.create_dataset(os.path.basename(path), data=np.frombuffer(data, np.uint8), compression='gzip',
                                  compression_opts=9)
        ds.attrs['sha256'] = hashlib.sha256(data).hexdigest()


def write_rin_h5(path, cfg, R, label, laser, background, results, log_idx, prompt_idx, hfm=None, cmp=None):
    """One HDF5 file per measurement.

    /                              attrs: label, created
    /config                        attrs: every UPPER_CASE setting of the runner (+ config_json; CHANNELS with defaults)
    /analysis                      attrs: the formulas of compute_rin
    /environment, /script          versions, git commit, the exact source files (read back with bt.extract_script)
    /log                           console_log, prompts
    /channels/<name>               attrs: instrument IDNs, setting_* (the CHANNELS entry), v_dc, P_avg, I_pd, shot-noise RIN, ...
        frequency_Hz, rin_dBc_Hz, rin_as_measured_dBc_Hz, ...   every ESA point (same columns as the csv)
        binned/...                 the same in BINS_PER_DECADE logarithmic bins (what the plot shows)
        keithley_settings          attrs: what the Keithley reported back
        laser/sNN                  frequency_Hz, trace_dBm (as read from the ESA) + attrs (RBW, sweep time, v_dc before/after)
        background/sNN             the same with the laser blocked (what load_background() reads)
    /highfinesse                   (COMPARE_HIGHFINESSE) the simultaneous HighFinesse spectrum: frequency_Hz, rin_dB_Hz,
                                   binned/rin_as_exported_dB_Hz + rin_corrected_dB_Hz, attrs source, av_count,
                                   db_averaging_correction_dB (+ the text and HF_AVERAGING_DOC), header,
                                   compared_<channel>/ (COMPARE_COLUMNS).
                                   source 'python': rin_dB_Hz = power average of the captures, captures_dB_Hz (every
                                   capture), capture_t_start_unix_s, n_captures; correction 0.
                                   source 'file': rin_dB_Hz as exported, the file and screenshot bytes
    /power_meters/<name>           (POWER_METERS) laser/ and background/: index, before_W, after_W (+ _std_W, t_before,
                                   t_after) per segment; attrs serial, wavelength_nm, mean_W, min_W, max_W, dark_W
    """
    ckw = dict(compression='gzip', compression_opts=6, shuffle=True)
    with h5py.File(path, 'w') as hf:
        hf.attrs['label'] = label
        hf.attrs['created'] = datetime.now().isoformat()
        hf.attrs['script'] = 'rin_measurement.py / rin_utils.py'
        hf.attrs['session_opened'], hf.attrs['dc_block_confirmed'] = R.session_opened, R.dc_block_time
        hf.attrs['session_continued_from_earlier_start'] = R.session is not None
        hf.attrs['laser_t_start'], hf.attrs['laser_t_end'] = laser['t_start'], laser['t_end']
        if background:
            hf.attrs['background_source'] = background.get('source', 'measured in this session')
            hf.attrs['background_t_start'] = background.get('t_start', '')
        cg = hf.create_group('config')
        for k, v in vars(cfg).items():
            cg.attrs[k] = bt._attr(v)
        cg.attrs['config_json'] = json.dumps(vars(cfg), default=str, indent=1, sort_keys=True)
        hf.create_group('analysis').attrs['formulas'] = compute_rin.__doc__
        bt._write_provenance(hf)
        sources = [os.path.join(bt._here, name)
                   for name in ('rin_measurement.py', 'rin_utils.py') + tuple(getattr(cfg, 'EXTRA_SOURCE_FILES', ()))]
        if R.hf is not None:
            sources.append(R.hf.source_file)                # HighFinesse_LWA/lwa_utils.py
        write_sources(hf['script'], sources)
        lg = hf.create_group('log')
        lg.create_dataset('console_log', data='\n'.join(R.tee.lines[log_idx:]), dtype=h5py.string_dtype('utf-8'))
        lg.create_dataset('prompts', data=['[%s] %s' % pr for pr in bt.PROMPT_LOG[prompt_idx:]], dtype=h5py.string_dtype('utf-8'))

        chg = hf.create_group('channels')
        for ch in R.channels:
            res = results[ch.name]
            g = chg.create_group(ch.name)
            g.attrs['esa_idn'], g.attrs['keithley_idn'] = ch.esa.idn, ch.dc.idn
            g.attrs['esa_coupling_at_start'] = bt._attr(ch.coupling_at_start)
            for k, v in ch.cal.items():
                if not callable(v):
                    g.attrs['cal_' + k] = bt._attr(v)
            g.attrs['keithley_was_reset_this_session'] = ch.dc.was_reset
            for k, v in ch.spec.items():
                g.attrs['setting_' + k] = bt._attr(v)
            for k, v in res.items():
                if not isinstance(v, dict) and np.ndim(v) == 0:
                    g.attrs[k] = bt._attr(v)
            for col, key in CSV_COLUMNS + [('optical_noise_as_measured_W2_Hz', 'opt_psd_raw_w2_hz')]:
                g.create_dataset(col, data=res[key], **ckw)
            bg_ = g.create_group('binned')
            bg_.attrs['bins_per_decade'] = cfg.BINS_PER_DECADE
            for col, key in BINNED_COLUMNS:
                bg_.create_dataset(col, data=res['binned'][key], **ckw)
            kg = g.create_group('keithley_settings')
            for cmd, reply in ch.dc.snapshot().items():
                kg.attrs[cmd] = reply
            _write_segments(g.create_group('laser'), laser['channels'][ch.name])
            if background and background['channels'].get(ch.name):
                _write_segments(g.create_group('background'), background['channels'][ch.name])
        if hfm:
            _write_highfinesse(hf.create_group('highfinesse'), cfg, hfm, cmp)
        if R.power_meters and laser.get('power_meters'):
            _write_power_meters(hf, R, laser, background)
    bt.detail('  HDF5 saved: %s' % path)


def load_background(h5_path, channel):
    """Laser-blocked segments of one channel from an earlier *_rin_data.h5 -> list of segment dicts."""
    with h5py.File(h5_path, 'r') as hf:
        if 'channels/%s/background' % channel not in hf:
            raise ValueError('%s has no background for channel %s' % (h5_path, channel))
        g = hf['channels/%s/background' % channel]
        return [{'index': int(g[key].attrs['index']), 'f': g[key]['frequency_Hz'][()],
                 'dbm': g[key]['trace_dBm'][()].astype(float), 'rbw_hz': float(g[key].attrs['rbw_hz']),
                 'v_dc': float(g[key].attrs['v_dc'])} for key in sorted(g)]


# =============================================================================
# One measurement, saved
# =============================================================================

def run_measurement(R, label, background):
    """Measure the laser on all channels, compute RIN and write  <timestamp>_rin_data.h5 / _<channel>.csv / .pdf / .svg / _log.txt
    to SAVE_FOLDER/<label>/."""
    cfg = R.cfg
    stamp = pic.datetimestring()
    folder = prepare_label_folder(cfg, label)            # normally already made by main() when the label was chosen
    base = os.path.join(folder, stamp + '_rin')
    log_idx, prompt_idx = len(R.tee.lines), len(bt.PROMPT_LOG)
    print('\nMeasuring RIN  [%s]' % label)
    for ch in R.channels:                                  # keep it in front of the data being taken
        if ch.cal.get('trust_unc_fn') is not None and R.range_from_calibration:
            segs = ch.segments(cfg)
            for level, a, b, u0, u1 in trust_bands(ch.cal, segs[0][1], segs[-1][2]):
                if level != CAL_FULL:
                    print('NOTE [%s]: %s - %s is %s' % (ch.name, _hz(a), _hz(b), 'only WEAKLY calibrated (table rows applied, '
                          'not verified)' if level == CAL_WEAK else 'NOT calibrated (response held)'))
    hfm = cmp = None
    python_hf = cfg.COMPARE_HIGHFINESSE and R.hf is not None
    if cfg.COMPARE_HIGHFINESSE and not python_hf:
        bt.ask('START the HighFinesse RIN measurement now (averaging on). The ESA starts when you press ENTER.\n'
               'Afterwards save its "raw data" file and a screenshot in  %s' % highfinesse_dir(cfg, folder))
    t_start = time.time()
    if python_hf:                                          # captured while the ESA sweeps, power-averaged
        n_hf = hf_n_average(cfg, cfg.ESA_AVERAGES)
        bt.detail('  HighFinesse: %d single captures read from Python while the ESA sweeps (power average)' % n_hf)
        R.hf.start(n_hf)
    try:
        laser = R.measure('laser')
    except BaseException:
        if python_hf:
            R.hf.abort()
        raise
    if python_hf:
        meas = R.hf.join()
        if meas:
            hfm = hf_from_python(cfg, meas, base, getattr(cfg, 'HF_WRITE_GUI_TXT', True))
            bt.detail('  %s' % hfm['correction_text'])
    elif cfg.COMPARE_HIGHFINESSE:
        hfm = collect_highfinesse(cfg, t_start, base)
    results = {}
    for ch in R.channels:
        bg = background['channels'].get(ch.name) if background else None
        results[ch.name] = compute_rin(cfg, ch.spec, ch.cal, laser['channels'][ch.name], bg)
        print_summary(cfg, ch.name, ch.spec, results[ch.name])
    for pm in R.power_meters:
        s = power_meter_summary(laser['power_meters'][pm.name], ((background or {}).get('power_meters') or {}).get(pm.name))
        print('\nPower meter [%s] (%g nm): mean %s, %s - %s over the run (%d values)%s'
              % (pm.name, pm.wavelength_nm, _watts(s['mean_W']), _watts(s['min_W']), _watts(s['max_W']), s['n_values'],
                 ('; laser blocked: %s' % _watts(s['dark_W'])) if np.isfinite(s['dark_W']) else ''))
    if hfm:
        cmp = {name: compare_highfinesse(cfg, res, hfm) for name, res in results.items()}
        for name, c in cmp.items():
            print_compare(name, c, hfm)
    write_rin_h5(base + '_data.h5', cfg, R, label, laser, background, results, log_idx, prompt_idx, hfm, cmp)  # data first
    R.last_h5 = base + '_data.h5'                          # holds the background: a kept session reuses it
    for ch in R.channels:
        save_csv('%s_%s.csv' % (base, ch.name), results[ch.name])
        save_csv('%s_%s_binned.csv' % (base, ch.name), results[ch.name]['binned'], BINNED_COLUMNS)
        if cfg.SAVE_SCREENSHOTS:
            try:
                bt.save_screenshot_png(ch.esa.drv, '%s_%s_esa.png' % (base, ch.name))
            except Exception as e:                         # a screenshot must never lose the measurement
                bt.warn('screenshot failed (%s)' % e)
    try:
        close_shown_plots()
        if hfm:
            save_highfinesse_outputs(cfg, label, stamp, results, hfm, cmp, base, show=cfg.SHOW_PLOTS)
        else:
            make_rin_report(cfg, label, stamp, results, base, show=cfg.SHOW_PLOTS)
    except Exception as e:
        bt.warn('plot failed (%s) - the data are saved in the h5 file' % e)
    print('Saved: %s_*  (h5, csv, plots, log)' % base)
    with open(base + '_log.txt', 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(R.tee.lines[log_idx:]) + '\n')
    bt.sweep_done(notify=True)
    return results
