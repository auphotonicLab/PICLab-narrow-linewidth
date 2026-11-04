#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Circuit model of the custom bias tee (BiasTee.pptx, replaces bias_tee.ipynb)
============================================================================
                 source (Thevenin V_s, R_s)
                          |
                       node N ----- C_ac (3 x 4.7 uF) ---- AC out -> load (50 ohm)
                          |
               L_small (100 uH, SRF 13 MHz)
                          |
               L_large || R_damp (100 mH, SRF 90 kHz, 1 kohm)
                          |
                       DC port ---- C_feed (33 nF) to ground || Keithley (Hi-Z)

Insertion loss = |V_load without the tee| / |V_load with the tee|, the same source and load (what stage 2 measures).
It depends on the source impedance: SDG 50 ohm, PDA05CF2 50 ohm, HP11982A ~276 ohm, ideal current source = inf.
Loss convention as rin_utils: positive dB = the tee loses signal.
A prediction from the design values: the calibration is the measured stage 2 loss, not this model.
"""

import csv
import numpy as np

# Design values: parts bought, data-sheet limits for the inductors (min SRF, max DCR)
CIRCUIT = dict(
    large_L=100e-3, large_srf=90e3, large_dcr=82.0, large_r_damp=1e3,     # Abracon AISR-01-104J (9 mA); 1 kohm (in-house)
    small_L=100e-6, small_srf=13e6, small_dcr=0.65,                       # Bourns SRR0604-101KL
    ac_C=3 * 4.7e-6, ac_esl=1e-9 / 3, ac_esr=0.01 / 3,                    # 3 x KYOCERA AVX KAF32LR71H475KL (X7R 1210)
    feed_C=33e-9, feed_srf=150e6, feed_esr=0.025,                         # Knowles Syfer SFSWG1000333MX0 (ESR, SRF guessed)
    dc_port_ohm=10e9,                                                     # Keithley 2450 high-Z (> 10 Gohm)
    ef500_ohm=2.9,                                                        # EF500 as a series R (its flat 0.25 dB, stage 1)
)


# =============================================================================
# Components
# =============================================================================
def par(*z):
    """Impedances in parallel (None is skipped)."""
    z = [x for x in z if x is not None]
    return 1.0 / sum(1.0 / x for x in z)


def c_from_srf(srf, L):
    return 1.0 / ((2 * np.pi * srf) ** 2 * L)


def inductor(f, L, srf=None, dcr=0.0, r_parallel=None):
    """L + DCR, parasitic C (from the SRF) and an optional damping resistor in parallel."""
    w = 2 * np.pi * np.asarray(f, float)
    z = dcr + 1j * w * L
    if srf:
        z = par(z, 1 / (1j * w * c_from_srf(srf, L)))
    return par(z, r_parallel) if r_parallel else z


def capacitor(f, C, esl=0.0, esr=0.0, srf=None):
    """C + ESR + ESL (ESL from the SRF if given)."""
    w = 2 * np.pi * np.asarray(f, float)
    if srf:
        esl = 1.0 / ((2 * np.pi * srf) ** 2 * C)
    return 1 / (1j * w * C) + esr + 1j * w * esl


# =============================================================================
# Circuit
# =============================================================================
def dc_port(f, c=CIRCUIT):
    """Feedthrough capacitor || Keithley."""
    return par(capacitor(f, c['feed_C'], esr=c['feed_esr'], srf=c['feed_srf']), c['dc_port_ohm'])


def dc_path(f, c=CIRCUIT):
    """Impedance from node N to ground through the DC side."""
    return (inductor(f, c['small_L'], c['small_srf'], c['small_dcr'])
            + inductor(f, c['large_L'], c['large_srf'], c['large_dcr'], c['large_r_damp']) + dc_port(f, c))


def ac_path(f, c=CIRCUIT, load_ohm=50.0, after_tee_ohm=0.0):
    """Impedance from node N through C_ac (+ what follows the tee) into the load."""
    return capacitor(f, c['ac_C'], c['ac_esl'], c['ac_esr']) + after_tee_ohm + load_ohm


def transfer(f, c=CIRCUIT, source_ohm=50.0, load_ohm=50.0, after_tee_ohm=0.0):
    """Complex V_load(with tee) / V_load(without tee). source_ohm=np.inf: ideal current source."""
    z_dc, z_ac = dc_path(f, c), ac_path(f, c, load_ohm, after_tee_ohm)
    if np.isinf(source_ohm):                       # current divider: without the tee all current reaches the load
        return z_dc / (z_dc + z_ac)
    zn = par(z_ac, z_dc)
    return zn / (source_ohm + zn) * load_ohm / z_ac / (load_ohm / (source_ohm + after_tee_ohm + load_ohm))


def insertion_loss_db(f, c=CIRCUIT, source_ohm=50.0, load_ohm=50.0, after_tee_ohm=0.0):
    """Positive dB = the tee loses signal."""
    return -20 * np.log10(np.abs(transfer(f, c, source_ohm, load_ohm, after_tee_ohm)))


def dc_port_leak_db(f, c=CIRCUIT):
    """AC at the DC port relative to node N (what the Keithley side sees)."""
    return 20 * np.log10(np.abs(dc_port(f, c) / dc_path(f, c)))


def stage2_prediction(f, c=CIRCUIT, source_ohm=50.0, with_ef500=False):
    """Loss of a stage 2 comparison: 'tee only' vs 'ref direct', or 'tee+EF500' vs 'ref EF500' (with_ef500)."""
    return insertion_loss_db(f, c, source_ohm, 50.0, c['ef500_ohm'] if with_ef500 else 0.0)


# =============================================================================
# Measurement
# =============================================================================
def load_stage2_summary(path):
    """Stage 2 _summary.csv -> f, and per comparison the loss (positive dB, mean over DC levels) and its spread."""
    with open(path, encoding='utf-8') as fh:
        rows = list(csv.DictReader(fh))
    f = np.array([float(r['freq_Hz']) for r in rows])
    cols = rows[0].keys()

    def loss(sample, ref):
        lv = sorted({k[len(sample) + 4:-6] for k in cols if k.startswith(sample + ' DC ') and k.endswith(' V_dBm')})
        d = []
        for v in lv:
            r_key = '%s DC %s V_dBm' % (ref, v)
            r_key = r_key if r_key in cols else '%s DC 0.00 V_dBm' % ref       # ESA runs: one reference level
            d.append([float(r[r_key]) - float(r['%s DC %s V_dBm' % (sample, v)]) for r in rows])
        d = np.array(d)
        return np.nanmean(d, 0), np.nanstd(d, 0)       # fine-sweep points: 0 V only

    out = {'f': f}
    if any(k.startswith('tee only DC ') for k in cols):
        out['tee_only'], out['tee_only_std'] = loss('tee only', 'ref direct')
    if any(k.startswith('tee+EF500 DC ') for k in cols):
        out['tee_ef500'], out['tee_ef500_std'] = loss('tee+EF500', 'ref EF500')
    return out
