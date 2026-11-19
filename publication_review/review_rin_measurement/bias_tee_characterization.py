#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Bias tee characterization (custom bias tee, 1 kHz - 10 MHz)
===========================================================

Same layout as Eye_diagram_lab.py / eye_diagram_utils.py:
    bias_tee_characterization.py   <- this file: settings + which stage(s) to run (edit, then run it)
    bias_tee_utils.py              <- all instrument handling, analysis, plotting and saving

How to use
    1. Set MEASUREMENT (receiver) and the IP addresses below.
    2. Set STAGES_TO_RUN, e.g. [1] for references only, [1, 2] for a full run.  Each stage tells you how to wire the next step.
    3. Run the script.  A pop-up asks for a label; everything is saved in  SAVE_FOLDER/<label>/ :
           <timestamp>_stage<N>_data.h5          all data (raw scope records / ESA traces, screenshots, settings)
           <timestamp>_stage<N>_summary.csv      power vs frequency of every sweep
           <timestamp>_stage<N>_report.pdf/.svg  plots (power, change vs reference, Keithley DC, scope: harmonics)
           <timestamp>_stage<N>_spectra.pdf/.svg spectra (+ scope time signal) of every sweep at SPECTRA_FREQS_HZ
           <timestamp>_stage<N>_fftcheck.pdf/.svg  scope only: screenshot of the scope's own FFT next to ours
           <timestamp>_stage<N>_log.txt          console log of the stage
           <timestamp>_stage<N>_screenshots/*.png  screenshots of the receiver at SCREENSHOT_FREQS_HZ

Mimics a Thorlabs amplified photodetector (PDA05CF2, PDA10A2, ...) with the Siglent SDG6022X and measures the
AC path of the bias tee on a scope / ESA, while a Keithley 2450 monitors the DC port as a HIGH-IMPEDANCE voltmeter.

ALL main measurements use DC50 (scope: SCOPE_COUPLING['DC'] = 'D50').  AC50 is only ever an EXTRA (STAGE1_ALSO_AC_COUPLED).

Stage 1 - all NO-TEE references, one wiring pass (no bias tee, no Keithley)
    A  SDG CH1 -> receiver                         'ref direct DC x V'  : 0 V (pure AC) + every level in PD_DC_LEVELS_V
    B  SDG CH1 -> Thorlabs EF500 -> receiver       'ref EF500 DC x V'   : same levels (EF500 blocks DC, scope sees pure AC)
    The EF500 stays on the receiver side from here on.
    X  (extra, STAGE1_ALSO_AC_COUPLED) 0 V sweep of B with the receiver AC-coupled (scope A50)
    Result: DC block insertion loss = P(B) - P(A); response vs DC level of the no-tee setup.
    ESA: only B at 0 V (A is skipped - the SDG never reaches the ESA without the EF500).

Stage 2 - bias tee, AC + DC  (receiver DC-coupled, Keithley monitors the DC port)
    Part A (tee_block): SDG -> bias tee -> EF500 -> receiver, all DC levels = what the photodetector does.
        Compared with stage 1 ref EF500 at the same DC level.
    Part B (tee_iso, scope only): SDG -> bias tee -> receiver (no EF500), all DC levels.
        Compared with stage 1 ref direct at the same DC level.
    => run STAGES_TO_RUN = [1, 2] in one go (the references are taken from memory).

ESA check (MEASUREMENT = 'fsw', STAGES_TO_RUN = [1, 2]) - the FSW as the RIN measurement uses it
    The ESA is DC-coupled for stage 1-B and 2-A, as in rin_measurement.py, and ONLY after you typed 'yes' for the EF500
    directly at its input (it is AC-coupled while you re-wire, during stage 3 and at exit). RMS detector, ESA_ATTEN_DB.
    DC levels are ramped in ESA_DC_RAMP_STEP_V steps (a DC step passes the capacitors as a transient).
    Each stage is compared with the scope run SCOPE_REFERENCE_H5 (same cables, frequencies and VPP):
        <timestamp>_stage<N>_vs_scope.csv / .pdf / .svg  (+ group esa_vs_scope in the h5)
        ref EF500 0 V:  ESA - scope = the ESA's absolute level = the error of the RIN measured with it (+ = too high)
        tee+EF500 at each DC level: ESA - scope, and the bias tee loss on the ESA vs on the scope

    Prediction (MODEL_PREDICTION): the circuit model of bias_tee_model.py is drawn in the loss panel and the printout
    gives measured - predicted per sweep (model alone: bias_tee_model_run.py).

Stage 3 - DC calibration (Keithley only, pure DC from the SDG, the receiver is not measured)
    A  SDG -> Keithley directly (BNC-to-banana)                 Keithley vs 2 x SDG offset = the SDG's own DC error
    B  SDG -> bias tee, DC port -> Keithley (same cable),       Keithley vs 2 x SDG offset
       AC port -> EF500 -> receiver (as 2-A)
    Result: 'tee - direct' per level = the effect of the bias tee on the DC reading (and the RIN error it causes).
    Files: <timestamp>_stage3_data.h5 / _dc.csv / _report.pdf/.svg / _log.txt

DC convention
    A Thorlabs PD has a 50 ohm series resistor: 0-10 V into Hi-Z, 0-5 V into 50 ohm.  The SDG is kept in its
    "50 ohm load" mode, so what you type is what a 50 ohm load sees.  In the bias tee the AC path ends in the
    receiver (50 ohm) but the DC path is (almost) open, so the Keithley reads DC_AT_TEE_FACTOR (= 2) x the SDG offset.

Safety
    * The Keithley is ALWAYS a 0 A source / high-Z voltmeter.  Never source voltage on the DC port: the 100 mH
      inductor is only rated for 9 mA.
    * ESA with DC coupling (R&S FSW): the input must be protected against DC by you - the EF500 directly at its input,
      ALWAYS. DC coupling (and any DC offset) only after you typed 'yes' for it; AC-coupled while re-wiring and at exit.
      The SDG output is OFF while configuring, its settings are verified by read-back, and it is switched OFF at every
      re-wiring prompt and at exit.
    * Scope: 1 MOhm input => put a 50 ohm feed-through terminator on it.  Only 8 bit => the vertical scale is
      auto-adjusted so the signal fills ~6 divisions.
    * SSA3021X: starts at 9 kHz (lower points are skipped); no coupling command - check the input DC rating.
    * EF500 is a BNC feed-through: use the same BNC-SMA adapters in the reference and the measurement.
"""

import os
import sys

import numpy as np

import bias_tee_utils as bt

# =============================================================================
# Settings
# =============================================================================
STAGES_TO_RUN = [3]        # run both together so stage 2 can use stage 1 references in memory. Stage 2 needs the Keithley. Stage 3 test DC levels of Keithley
                              # [3] = DC calibration only (Keithley direct vs through the bias tee), see stage 3 above.
MEASUREMENT = 'scope'             # receiver: 'scope' = Siglent SDS2352X-E, 'fsw' = R&S FSW50, 'ssa' = Siglent SSA3021X

# --- instruments ---
AFG_IP = '192.168.1.101'          # Siglent SDG6022X
AFG_CH = 1
AFG_LOAD = 50                     # SDG load setting (see 'DC convention')
SCOPE_IP = '192.168.1.52'         # Siglent SDS2352X-E
FSW_IP = '192.168.1.7'            # R&S FSW50
SSA_IP = '192.168.1.11'           # Siglent SSA3021X
KEITHLEY_IP = '192.168.1.151'     # Keithley 2450

# --- saving ---
SAVE_FOLDER = r'C:\Users\Group Login\Documents\Jeppe_Surrow\Characterization\Bias_tee\bias_tee_no_1' #r'C:\Users\shd-photonics-inp\Documents\Jeppe_Surrow\Bias_tee'
DEFAULT_SAVE_LABEL = ''           # pre-filled text in the label pop-up
SAVE_SCREENSHOTS = True           # receiver screenshots (PNG, also embedded in the h5)
SCREENSHOT_FREQS_HZ = [1e3, 1e5, 1e7]   # take a screenshot at these tones (set [] for none)
SCREENSHOT_SETTLE_S = 0.5        # wait before screenshot so scope FFT display has time to update
SPECTRA_FREQS_HZ = [1e3, 1e5, 1e7]   # tones shown in the _spectra / _fftcheck figures (must be in FREQUENCIES_HZ)
SHOW_PLOTS = False                 # also open the plot windows at the end of each stage
PROMPT_SOUND = True               # beep when a sweep has finished and the script waits for you (silent until the first sweep ends)
DC_RESPONSE_FREQS_HZ = [100, 300, 1e3, 3e3, 10e3, 30e3, 100e3, 300e3, 1e6, 3e6, 10e6, 30e6]   # _dcresponse plot (nearest
                                  # measured at every DC level; 100 / 300 Hz only with LOW_SWEEP)
DESIGN_MIN_HZ = 1e3               # pass/fail (PASS_TOL_DB) only between DESIGN_MIN_HZ and DESIGN_MAX_HZ
DESIGN_MAX_HZ = 10e6              # outside DESIGN_MIN_HZ ... DESIGN_MAX_HZ: dashed in the _dcresponse plot

# --- signal ---
FINE_SWEEP = True                # True: also FINE_SWEEP_HZ, only in the 0 V sweeps (72 extra points each), e.g. to look
                                  # for a narrow resonance
FINE_SWEEP_HZ = (2e6, 10e6, 0.1e6)   # start, stop, step
_STANDARD_HZ = {m * 10 ** e for e in range(3, 8) for m in (1, 2, 3, 4, 5, 6, 7, 8, 9)} #| {10e6, 20e6, 30e6}   # 1 kHz ... 90 MHz
FINE_ONLY_HZ = sorted({round(f) for f in np.arange(FINE_SWEEP_HZ[0], FINE_SWEEP_HZ[1] + 1, FINE_SWEEP_HZ[2])}
                      - _STANDARD_HZ) if FINE_SWEEP else []
LOW_SWEEP = True                 # True: also LOW_SWEEP_HZ below the design range (AC capacitor roll-off, ~3.6 dB at
                                  # 100 Hz) at EVERY DC level - the X7R AC capacitor loses capacitance with DC bias, which
                                  # matters here. Scope only; 9 extra points per sweep, ~30 min more for stages 1 + 2
LOW_SWEEP_HZ = (100, 1000, 100)    # start, stop, step. Multiples of 50 Hz, >= 100 Hz: the AC also reaches the DC port here,
                                  # and the Keithley's 20 ms reading (1 PLC) then averages whole periods of it
LOW_ONLY_HZ = sorted({round(f) for f in np.arange(LOW_SWEEP_HZ[0], LOW_SWEEP_HZ[1] + 1, LOW_SWEEP_HZ[2])}
                     - _STANDARD_HZ) if LOW_SWEEP else []
ONLY_AT_0V_HZ = list(FINE_ONLY_HZ)   # measured in the 0 V sweeps only (fine sweep)
FREQUENCIES_HZ = sorted(_STANDARD_HZ | set(FINE_ONLY_HZ) | set(LOW_ONLY_HZ))
VPP = 0.5                         # sine amplitude, Vpp into 50 ohm (-2 dBm). Keep small, like a PD AC signal.
# PD output into 50 ohm (PDA05CF2 / PDA10A2: 0-5 V). 0 = clean AC. DC + VPP/2 must stay <= PD_MAX_50OHM_V.
PD_DC_LEVELS_V = [0, 0.5, 1, 2, 2.5, 3, 3.5]
PD_MAX_50OHM_V = 5.0              # PD / SDG limit into 50 ohm
PD_MAX_HIZ_V = 10.0               # PD saturation into Hi-Z
DC_AT_TEE_FACTOR = 2.0            # DC at bias tee DC port = factor x SDG offset
DC_TOL_FRAC, DC_TOL_ABS_V = 0.05, 0.02    # Keithley vs expected DC: flag deviations beyond this
DC_ABORT_LOW_FRAC, DC_ABORT_HIGH_FRAC = 0.25, 1.5   # ABORT (SDG off) if the Keithley reads outside this fraction of the expected DC
# --- protection of the bias tee DC port (short circuit) ---
INDUCTOR_MAX_A = 9e-3             # rating of the weakest inductor (100 mH: 9 mA)
DC_PORT_SERIES_R_OHM = 0.0        # resistor you put in series with the Keithley input, at the bias tee DC connector. 100e3 is
                                  # recommended: it limits a short to < 0.1 mA and changes the reading by only R/10 GOhm = 1e-5.
                                  # Only recorded/used for the warnings and current estimates - the script cannot see it.
DC_PRECHECK_OFFSET_V = 0.1        # each DC sweep starts with this small SDG offset (2*0.1 V/50 ohm = 4 mA even into a dead short)
                                  # and only goes to the real level if the Keithley reads ~2x of it

STAGE1_ALSO_AC_COUPLED = False    # EXTRA only: one more 0 V sweep with the receiver AC-coupled (scope A50). Never used as a reference.
STAGE3_NREAD = 20                 # stage 3: Keithley readings per DC level (after the reading has settled)
STAGE3_SETTLE_S = 1.0             # stage 3: wait after changing the DC level
SETTLE_S = 0.5                    # wait after changing the SDG
PASS_TOL_DB = 1.0                 # flat-response criterion relative to the reference
MODEL_PREDICTION = True           # stage 2: predicted loss from bias_tee_model.py in the report and the printout
MODEL_CIRCUIT = {}                # changes to bias_tee_model.CIRCUIT, e.g. {'large_r_damp': 1.2e3}
MODEL_SOURCE_OHM = 50.0           # source impedance of the prediction (SDG = 50 ohm)

# --- ESA settings ('fsw' / 'ssa') ---
ESA_REF_LEVEL_DBM = 10
ESA_NREAD = 2                     # sweeps per point (max of the peaks is reported)
ESA_ATTEN_DB = 10                 # FSW input attenuation - same as rin_measurement.py (None = auto)
ESA_DETECTOR = 'RMS'              # FSW detector - same as rin_measurement.py
ESA_DC_RAMP_STEP_V = 0.1          # DC-coupled ESA: DC offsets are changed in steps of this size (SDG 50 ohm convention)
ESA_DC_RAMP_SETTLE_S = 0.05       # wait per ramp step
SCOPE_REFERENCE_H5 = (r'C:\Users\Group Login\Documents\Jeppe_Surrow\Characterization\Bias_tee\Legacy\bias_tee_no1_full_charac_inc_DC_fine_sweep'
                      r'\2026-10-27_12-53-50_stage2_data.h5')   # ESA runs are compared with this scope run ('' = no comparison)

# --- scope settings ('scope') ---
SCOPE_CH = 1
SCOPE_COUPLING = {'DC': 'D50', 'AC': 'A50'}   # 50 ohm input (built-in termination). 'DC' (D50) is used for EVERY main measurement;
                                              # 'AC' (A50) only for the optional extra sweep above.
SCOPE_MEMORY = '140K'             # memory depth (the scope reports what it really used)
SCOPE_NCYC = 100                  # record length >= this many signal periods
SCOPE_NACQ = 3                    # records per point (power-averaged)
SCOPE_PP_CODES = (100, 190)       # wanted peak-peak range in ADC codes (25 codes/div, +-127 max)
SCOPE_BWL = False                 # 20 MHz bandwidth limit

RECEIVER_TIMEOUT_MS = 60000       # slow RBWs at 1 kHz on the ESA


# =============================================================================
def main():
    cfg = bt.config_from_globals(globals())
    bt.validate_config(cfg)
    stages = list(cfg.STAGES_TO_RUN)

    label = bt.ask_label(cfg.SAVE_FOLDER, cfg.DEFAULT_SAVE_LABEL)
    label = bt.safe_name(label) or 'unlabelled'
    run_folder = os.path.join(cfg.SAVE_FOLDER, label)
    os.makedirs(run_folder, exist_ok=True)
    print('Label: %s\nSaving in: %s\nStages: %s   Receiver: %s' % (label, run_folder, stages, bt.RECEIVER_NAMES[cfg.MEASUREMENT]))

    S = bt.Setup(cfg, need_keithley=any(s >= 2 for s in stages))
    try:
        for stage in stages:
            bt.run_stage(S, stage, run_folder, label)
    finally:
        S.close()


if __name__ == '__main__':
    main()
