#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RIN measurement with photodetector + bias tee + ESA (500 Hz - 10 or 30 MHz, from the detector's response calibration; the
log, plots and files say which part is calibrated). Settings here, everything else in rin_utils.py.

Wiring
    detector  ->  bias tee AC+DC input
    bias tee AC output  ->  EF500 DC block  ->  ESA (DC-coupled)
    bias tee DC output  ->  Keithley 2450 or 2401 HI / LO (0 A source = high-Z voltmeter; CHANNELS: keithley)

Run with  py -3 rin_measurement.py . At the start: choose the bias tee and the detector (buttons) and a label.
Everything is saved in SAVE_FOLDER/<label>/: <timestamp>_rin_data.h5 (all data), _rin_<channel>.csv (+ _binned),
plots, ESA screenshot, log.

RIN = S_voc / V_dc^2:
    V_dc   Keithley (Hi-Z) reading, dark level subtracted
    S_voc  ESA power / (1.065 RBW) x bias tee + DC block loss x 50 ohm x ((50 + R) / 50)^2, R = detector output
           resistance (PDA05CF2 50 ohm, HP11982A effective 276 ohm: see DETECTORS)
The detector's V/mW only sets the optical power; it cancels in RIN. With response_cal (absolute_response_test.py) the
detector's measured AC/DC error vs frequency is removed as well.

Session: a start with 'k' at the end keeps the session; the next start then skips the DC-block question and the
background. Any error, 'q', a change of instrument state or of CHANNELS starts a new session. Do not touch the
cabling while a session is kept.
"""

import os
import time

import rin_utils as rin

# =============================================================================
# Settings
# =============================================================================

# --- laser wavelength [nm]. RIN itself does not depend on it (V/W cancels), but: the HighFinesse comparison is switched off
# away from HIGHFINESSE_NM, and a detector characterized at another wavelength (see DETECTORS) gets no optical power unless its
# 'responsivity_ratio' is given. Detector calibrations (cal_HiZ, response_cal) are 1550 nm unless noted. ---
WAVELENGTH_NM = 2100 #1550

# --- detector on the ESA chain: 'ask' = buttons at the start, a key of DETECTORS, or None (CHANNELS as written) ---
DETECTOR = 'ask'
_PD_DIR = r'C:\Users\Group Login\Documents\Jeppe_Surrow\Characterization\Photodetector'
# Optional keys of a DETECTORS entry, for lasers other than 1550 nm (detector_channel() picks them by WAVELENGTH_NM):
#   cal_HiZ_by_nm={1050: path, ...}      photodetector_characterization.py runs at other wavelengths (WAVELENGTH_NM there; the
#                                        power meter must cover it). Used instead of cal_HiZ at that wavelength.
#   responsivity_ratio={1050: 0.62, ...} R(wavelength) / R(wavelength of the cal_HiZ used), data sheet or measured: only needed
#                                        for the optical power; without it the power is left out (RIN is right either way).
#   response_cal_nm=1550                 wavelength response_cal was measured at (absolute_response_test.py: 1550 nm modulator).
#                                        A detector that does not respond at 1550 nm (Si) has response_cal='' = response not corrected.
DETECTORS = {   # only detectors with a characterization; also used by rin_comparison_test.py, absolute_response_test.py
    'PDA05CF2_SM1FCA2': dict(
        pd_model='PDA05CF2_SM1FCA2',             # dut name of the characterization (DET1 + SM1FCA2 adapter)
        output_ohm=50.0,                         # Thevenin output resistance (data sheet)
        max_hiz_V=10.0,                          # saturation into Hi-Z
        tia_hiz_V_A=10e3,                        # transimpedance into Hi-Z (shot-noise line)
        cal_HiZ=_PD_DIR + r'\PDA05CF2\2026-10-16_16-37-30_PDA05CF2_SM1FCA2_1550nm_HiZ.h5',   # 6.964 V/mW, linear to 8.5 V
        cal_50ohm='',                            # none: on a 50 ohm input the Hi-Z one is scaled by 50 / (50 + R)
        response_cal=r'C:\\Users\\Group Login\\Documents\\Jeppe_Surrow\\Characterization\\Detector_AM_response\\absolute_AM_response_PDA05CF2_SM1FCA2\\2026-11-05_17-05-41_response.csv',# absolute response (absolute_response_test.py *_response.csv), '' = none
        bandwidth_hz=150e6,                       # None = unknown: absolute_response_test.py asks (data sheet value, e.g. 150e6)
        max_power_mW=1.2),
    'PDA05CF2_S120-APC2': dict(                  # the same detector (DET1) with the S120-APC2 fibre adapter
        pd_model='PDA05CF2_S120-APC2',           # V/mW from this adapter's own characterization
        output_ohm=50.0,
        max_hiz_V=10.0,
        tia_hiz_V_A=10e3,
        cal_HiZ=_PD_DIR + r'\PDA05CF2\2026-10-16_15-47-50_PDA05CF2_S120-APC2_1550nm_HiZ.h5',   # 4.66 V/mW (SM1FCA2: 6.96), -0.5 % from linear at 2.0 mW (9.3 V), 1 % compression at 2.19 mW
        cal_50ohm='',
        response_cal=r"C:\Users\Group Login\Documents\Jeppe_Surrow\Characterization\Detector_AM_response\absolute_AM_response_PDA05CF2_S120-APC2\2026-11-05_15-39-54_response.csv", # absolute response (absolute_response_test.py *_response.csv), '' = none
        bandwidth_hz=150e6,
        max_power_mW=2.0),
    'HP11982A': dict(
        pd_model='HP11982A_Bias_tee_setup',
        output_ohm=276.0,                        # EFFECTIVE: Hi-Z (0.9749 V/mW) / 50 ohm (0.1496 V/mW) = 6.52 -> 276 ohm.
                                                 # Leaves the HP ~1-1.5 dB high (AM test 2026-10-22)
        max_hiz_V=4.4,                           # clips at 4.4-4.5 V
        tia_hiz_V_A=None,                        # unknown -> no shot-noise line
        cal_HiZ=_PD_DIR + r'\HP11982A\2026-10-22_15-09-37_HP11982A_Bias_tee_setup_1550nm_HiZ.h5',   # through the bias tee
        cal_50ohm=_PD_DIR + r'\HP11982A\2026-10-22_15-47-57_HP11982A_50_Ohm_to_scope_1550nm_50ohm.h5',
        response_cal= r'C:\Users\Group Login\Documents\Jeppe_Surrow\Characterization\Detector_AM_response\absolute_AM_response_HP11982A_full_bw\2026-11-04_11-46-33_response.csv', # r'C:\\Users\\Group Login\\Documents\\Jeppe_Surrow\\Characterization\\Detector_AM_response\\Legacy\\absolute_AM_response_HP11982A\\2026-10-27_14-59-07_response.csv', # absolute response (absolute_response_test.py *_response.csv), '' = none
        bandwidth_hz=15e9,                       # None = unknown: absolute_response_test.py asks
        max_power_mW=3.3),                       # characterized range (data sheet: 1.5 mW operating peak)
    'PDA10D2_SM1FCA2': dict(                     # the same detector with the two fibre adapters it was characterized with
        pd_model='PDA10D2_SM1FCA2',
        output_ohm=50.0,                         # Thevenin output resistance (data sheet)
        max_hiz_V=10.0,                          # saturation into Hi-Z (V_max 10.2 V in the characterization)
        tia_hiz_V_A=10e3,                        # transimpedance into Hi-Z (TIA_GAIN of the characterization)
        cal_HiZ=_PD_DIR + r'\PDA10D2\2026-11-03_09-27-54_PDA10D2_SM1FCA2_1550nm_HiZ.h5',   # 7.38 V/mW, 1 % compression at 0.62 mW
        cal_50ohm='',                            # none: on a 50 ohm input the Hi-Z one is scaled by 50 / (50 + R)
        response_cal=r"C:\Users\Group Login\Documents\Jeppe_Surrow\Characterization\Detector_AM_response\absolute_AM_response_PDA10D2_SM1FCA2_full_bw\2026-11-03_12-48-29_response.csv",                         # not calibrated yet (absolute_response_test.py *_response.csv)
        bandwidth_hz=25e6,                       # data sheet: the absolute response test keeps its tones below it
        max_power_mW=1.5),                       # characterized range
    'PDA10D2_S120-APC': dict(
        pd_model='PDA10D2_S120-APC',
        output_ohm=50.0,
        max_hiz_V=10.0,                          # V_max 10.3 V in the characterization
        tia_hiz_V_A=10e3,
        cal_HiZ=_PD_DIR + r'\PDA10D2\2026-11-03_09-33-50_PDA10D2_S120-APC_1550nm_HiZ.h5',   # 5.63 V/mW, 1 % compression at 0.82 mW
        cal_50ohm='',
        response_cal=r"C:\Users\Group Login\Documents\Jeppe_Surrow\Characterization\Detector_AM_response\absolute_AM_response_PDA10D2_S120-APC_full_bw\2026-11-04_13-41-58_response.csv",                         # not calibrated yet
        bandwidth_hz=25e6,
        max_power_mW=2.7),
    'VIGO_LabM-I-10.6': dict(                    # HgCdTe 2.0 - 12.0 um: PVMI-4TE-10.6-1x1 + PIP-UC-HS preamp (SN 444161227, label
        pd_model='VIGO_LabM-I-10.6',             # read off a photo). Values: LabM-I-10.6 data sheet V4.0, DEFAULT module settings
        output_ohm=50.0,                         # data sheet: output impedance 50 ohm
        max_hiz_V=2.0,                           # data sheet: swing +-1 V into 50 ohm = +-2 V on the Keithley (Hi-Z), ASSUMING the
                                                 # 50 ohm is a series output resistor. Linear range not specified: stay well below
        tia_hiz_V_A=None,                        # programmable gain (40 dB range), value unknown -> no shot-noise line
        cal_HiZ='',                              # not characterized: no optical power (RIN does not need it). Selectable in this
                                                 # script's start window and in rin_measurement_parallel.py (not in the 1550 nm tests)
        cal_50ohm='',
        response_cal='',                         # no response at 1550 nm: cannot be measured with the modulator -> not corrected
        bandwidth_hz=120e6,                      # 'high' bandwidth (default; min 75 MHz). 15 MHz / 1.5 MHz are selectable
        max_power_mW=0.5),                       # about 2e3 V/W at 2.1 um (data sheet curve, 50 ohm load, default gain) -> 1 V at 0.5 mW.
                                                 # Smart Manager: coupling DC (default), offset / gain / bandwidth unchanged in a session.
                                                 # CLOSE the SmartTEC GUI while measuring: open, it raised the background 22 dB at
                                                 # 0.5 - 3 kHz and 6 dB at 3 - 30 kHz (spurs at 2.7 / 4.5 / 7.2 kHz), 2026-11-11.
                                                 # Damage: 2.5 W/cm2 CW is a power DENSITY - do not focus to a small spot
                                                 # (Gaussian peak: 0.5 mW needs > 0.23 mm 1/e2 diameter). 2026-11-12: fibre -> C037TME-E
                                                 # lens in SM1FCA + SM1L05 + SM1T1 -> VIGO, no SM1L03 tube (beam not collimated: 1.15 V, 0.3 V
                                                 # with it); put the setup in the run label.
                                                 # Own noise: data sheet max 500 nV/rtHz; measured 2026-11-11 (gain 10 V/V + 85, 1st stage LOW,
                                                 # laser blocked): -122 dBm/Hz flat 30 kHz - 10 MHz on the FSW (~170 nV/rtHz into 50 ohm)
                                                 # = RIN floor -130 dBc/Hz at 1.15 V on the Keithley: 21 dB below the laser at
                                                 # 30 kHz - 1 MHz, only ~5 dB at 1.2 - 10 MHz
    'PDA10A2': dict(                             # Si 200 - 1100 nm, free space, Ø1 mm: the THG (~698 nm) of the conversion module.
        pd_model='PDA10A2',                      # Thorlabs Specs tab (checked 2026-11-13): 0.44 A/W peak at 730 nm, NEP 29.2 pW/rtHz
        output_ohm=50.0,                         # data sheet: 50 ohm in series with the amplifier output
        max_hiz_V=10.0,                          # data sheet: 0 - 10 V into Hi-Z
        tia_hiz_V_A=10e3,                        # data sheet: 10 kV/A into Hi-Z (5 kV/A into 50 ohm) -> shot-noise line
        cal_HiZ='',                              # not characterized: no optical power (RIN does not need it)
        cal_50ohm='',
        response_cal='',                         # Si: no response at 1550 nm, cannot be measured with the modulator -> not corrected
        bandwidth_hz=150e6,                      # data sheet: DC - 150 MHz
        max_power_mW=2.0),                       # 10 V / 10 kV/A = 1 mA ~ 2.3 mW at 0.44 A/W (saturation, not a measured linear limit).
                                                 # Own noise from the NEP: ~13 pA/rtHz = 130 nV/rtHz into Hi-Z -> RIN floor about
                                                 # -130 dBc/Hz at 90 uW THG (0.4 V on the Keithley), every 2x power lowers it 6 dB
}

# --- bias tee in the chain: 'ask' = buttons at the start (same window as the detector), or a key of BIAS_TEES ---
BIAS_TEE = 'ask'                                 # None = BIAS_TEE_CAL below
_BT_DIR = r'C:\Users\Group Login\Documents\Jeppe_Surrow\Characterization\Bias_tee'
BIAS_TEES = {   # characterization folder of each bias tee (newest stage 2 = AC loss, newest stage 3 = DC reading)
    'No1': dict(cal=_BT_DIR + r'\bias_tee_no_1\No1_Characterization_100Hz_90MHz_AC_inc_DC', note='100 Hz - 90 MHz, 2026-11-02'),
    'No2': dict(cal=_BT_DIR + r'\bias_tee_no_2\No2_Characterization_100Hz_90MHz_AC_inc_DC', note='100 Hz - 90 MHz, 2026-10-30'),
    'No3': dict(cal=_BT_DIR + r'\bias_tee_no_3\No3_Characterization_100Hz_90MHz_AC_inc_DC', note='100 Hz - 90 MHz, 2026-10-30'),
}
BIAS_TEE_CAL = BIAS_TEES['No1']['cal']           # only where nothing is chosen: pop-up preselect (DETECTOR None)

# --- instruments: CHANNELS (and CHAINS of rin_measurement_parallel.py) name them, the addresses come from here.
# Also used by rin_comparison_test.py and absolute_response_test.py ---
ESA_ADDRESSES = {
    'FSW50': '192.168.1.7',                      # R&S FSW50
    'FSV30': '192.168.0.2',                      # R&S FSV30 (subnet mask 255.255.0.0 set on the instrument). At most 32001 points per
                                                 # sweep: longer ESA_SEGMENTS are split into sweeps with the same point spacing
    'SSA3021X': '',                              # Siglent SSA3021X, untested: set its IP to use it
}
KEITHLEY_ADDRESSES = {
    '2450': dict(keithley_ip='192.168.1.151'),                   # LAN
    '2401': dict(keithley_port='COM14', keithley_baud=57600),    # RS-232 via the USB adapter: the COM number follows the adapter / USB port
}

# --- channels: one detector + bias tee + ESA + Keithley each. With DETECTOR set, the detector entries of the first
# channel and both calibrations come from DETECTORS / BIAS_TEES ---
CHANNELS = [
    dict(name='PD1',
         esa='FSW50',                            # a key of ESA_ADDRESSES (esa_ip='...' here would override the address)
         keithley='2450',                        # a key of KEITHLEY_ADDRESSES (keithley_ip / keithley_port here would override it)
         pd_model='', wavelength_nm=None,        # wavelength_nm is set from WAVELENGTH_NM when a DETECTOR is chosen
         pd_cal='ask',                           # 'ask' = pop-up, a path, or None
         pd_cal_preselect='',
         responsivity_A_W=None, transimpedance_V_A=None,   # only without pd_cal
         pd_output_ohm=50.0, pd_max_hiz_V=10.0,
         dark_offset_V=0.0,                      # only with BACKGROUND = 'none'
         bias_tee_cal='ask', bias_tee_cal_preselect=BIAS_TEE_CAL,
         ac_path_loss_db=0.0,                    # only without bias_tee_cal
         noise_bw_factor=1.065),                 # Gaussian RBW filter
]

# --- saving ---
SAVE_FOLDER = r'C:\Users\Group Login\Documents\Jeppe_Surrow\Measurements\RIN'
DEFAULT_SAVE_LABEL = ''
PD_CAL_FOLDER = _PD_DIR                          # where the pop-ups open (DETECTOR = None)
BIAS_TEE_CAL_FOLDER = r'C:\Users\Group Login\Documents\Jeppe_Surrow\Characterization\Bias_tee'
SAVE_SCREENSHOTS = True
SHOW_PLOTS = True
VERBOSE = False                                  # True: print every detail (they are always in the log / h5)
PROMPT_SOUND = True                              # beep when a sweep has finished and the script waits for you (silent until
                                                 # the first sweep ends); also for rin_comparison_test.py, absolute_response_test.py

# --- series ---
N_MEASUREMENTS = 20                               # taken in a row without questions
PAUSE_BETWEEN_S = 0.0

# --- session (a NEW session always asks the DC-block question and measures the background) ---
ASK_DC_BLOCK_EVERY_START = False
BACKGROUND_EVERY_START = False
SESSION_TIMEOUT_H = 8
RESET_KEITHLEY_EVERY_START = False               # otherwise reset only when it is not a high-Z voltmeter

# --- measurement range from the detector's calibration (absolute_response_test.py response table) ---
RANGE_FROM_CALIBRATION = True                    # False: ESA_SEGMENTS below exactly as written
RANGE_START_HZ = 500                             # lowest frequency (the first ESA segment starts here)
RANGE_STOP_CHOICES_HZ = (10e6, 30e6)             # stop = the smallest of these that reaches the highest frequency of the response
                                                 # table (8 MHz -> 10 MHz, 29.7 MHz -> 30 MHz); at most the bias tee characterization
RANGE_EXTRA_RBW_HZ = 1000                        # RBW of the segment added above the last ESA_SEGMENTS stop (VBW 10 x)

# --- ESA: (start Hz, stop Hz, RBW Hz, VBW Hz, points); RMS detector, power average ---
ESA_SEGMENTS = [(1e3, 1e5, 10, 100, 9901),       # RBW 10 Hz: keeps the 0 Hz (LO) peak out, low scatter at 1-10 kHz
                (1e5, 1e7, 100, 1e3, 99001)]
ESA_POINTS = 100001                              # for segments without their own points (FSW maximum; split on the FSV)
ESA_AVERAGES = 20
ESA_REF_LEVEL_DBM = -10                          # above the total input power; lower = lower noise floor
ESA_ATTEN_DB = None                              # None = auto (lab rule: set the reference level instead)
ESA_SWEEP_TYPE = 'AUTO'
ESA_INPUT_OHM = 50.0
ESA_TIMEOUT_MS = 1800000
BINS_PER_DECADE = 50                             # log bins for the plot / _binned.csv
ESA_AC_COUPLED_AT_EXIT = True
DC_BLOCK_NAME = 'Thorlabs EF500 DC block'

# --- splitter: power at this detector / power in the other arm (only for the printed power of the other arm) ---
SPLIT_RATIO = 0.1285                             # 2026-10-17; measure again when the splitter or fibres change

# --- HighFinesse on the other arm, captured from Python while the ESA sweeps (GUI: RIN mode, Averaging OFF) ---
COMPARE_HIGHFINESSE = True                       # switched off automatically when WAVELENGTH_NM is not HIGHFINESSE_NM
HIGHFINESSE_NM = 1550                            # the LWA-1k works at 1550 nm only
HIGHFINESSE_SOURCE = 'python'                   # 'file': you save its export yourself (dB-averaged, corrected below)
HF_AVERAGES = None                               # None = ESA_AVERAGES
HF_WRITE_GUI_TXT = True
HF_SAVE_CAPTURES = True
HF_DATASETS = ('noise', 'lineshape')
HF_CAPTURE_TIMEOUT_S = 60
HIGHFINESSE_FOLDER = 'HighFinesse'               # 'file' only
HIGHFINESSE_DB_AVERAGING_CORRECTION = True       # 'file' only: GUI averages in dB (-2.17 dB at 10, -2.33 dB at 20)

# --- background (laser blocked) ---
BACKGROUND = 'measure'                           # 'measure', 'none', or an earlier *_rin_data.h5
MIN_ABOVE_BACKGROUND_DB = 3.0

# --- Keithley (2450 or 2401, CHANNELS) on the DC port ---
KEITHLEY_VLIM_V = 20
KEITHLEY_NPLC = 1
KEITHLEY_NREAD = 10
KEITHLEY_STORE_POWER_ON = False
DC_PORT_SERIES_R_OHM = 0.0                       # series resistor at the DC port (100e3 makes a reset harmless)
INDUCTOR_MAX_A = 9e-3                            # weakest bias tee inductor
DC_DRIFT_WARN_FRAC = 0.01
MIN_SIGNAL_V = 5e-3                              # abort below this above dark (no light)


# =============================================================================
def bias_tee_path(bias_tees, key):
    """Characterization folder of BIAS_TEES[key]; error if it is not characterized."""
    if key not in bias_tees:
        raise ValueError('BIAS_TEE = %r is not in BIAS_TEES (%s)' % (key, ', '.join(bias_tees)))
    path = bias_tees[key].get('cal') or ''
    if not path or not os.path.isdir(path):
        raise ValueError('Bias tee %s has no characterization folder (%r)' % (key, path))
    return path


def choose_setup(detectors, bias_tees, detector='ask', bias_tee='ask', title='RIN measurement', allow_uncharacterized=False):
    """One window: bias tee (first) and detector buttons; only what is 'ask' is asked. -> (detector key or None, bias
    tee key). Bias tees without a characterization folder and detectors without a characterization are greyed out;
    allow_uncharacterized: detectors with cal_HiZ='' (none on purpose, e.g. the VIGO) can be chosen (RIN only)."""
    ask_det, ask_tee = detector == 'ask', bias_tee == 'ask'
    if not (ask_det or ask_tee):
        return detector, bias_tee
    tee_ok = {k: bool(v.get('cal')) and os.path.isdir(v['cal']) for k, v in bias_tees.items()}
    has_cal = {k: bool(d.get('cal_HiZ')) and os.path.isfile(d['cal_HiZ']) for k, d in detectors.items()}
    det_ok = {k: has_cal[k] or (allow_uncharacterized and not d.get('cal_HiZ')) for k, d in detectors.items()}
    choice = {'det': None if ask_det else detector, 'tee': None if ask_tee else bias_tee, 'done': False}
    try:
        import tkinter as tk
        root = tk.Tk()
        root.title(title)
        root.attributes('-topmost', True)
        bold = ('Segoe UI', 11, 'bold')
        det_buttons = []
        if ask_tee:
            tk.Label(root, text='Bias tee in the chain', font=bold).pack(padx=16, pady=(12, 4))
            row = tk.Frame(root)
            row.pack(padx=16, pady=3)
            var = tk.StringVar(value='')
            info = tk.Label(root, text='choose the bias tee first' if ask_det else '', fg='gray')

            def pick(k):
                choice['tee'] = k
                if not ask_det:
                    choice['done'] = True
                    root.destroy()
                    return
                info.config(text=os.path.basename(bias_tees[k]['cal']), fg='black')
                for b, ok in det_buttons:
                    b.config(state='normal' if ok else 'disabled')

            for k, v in bias_tees.items():
                tk.Radiobutton(row, text='%s\n%s' % (k, v.get('note', '') if tee_ok[k] else 'not characterized'),
                               variable=var, value=k, indicatoron=0, width=22, pady=4,
                               state='normal' if tee_ok[k] else 'disabled',
                               command=lambda k=k: pick(k)).pack(side='left', padx=3)
            info.pack(padx=16, pady=(2, 4))
        if ask_det:
            tk.Label(root, text='Detector on the bias tee + ESA chain', font=bold).pack(padx=16, pady=(12, 4))
            for name, d in detectors.items():
                rc = d.get('response_cal') or ''
                text = '%s   (R = %g ohm%s)\n%s\nresponse: %s' % (
                    name, d['output_ohm'], (', BW %s' % rin._hz(d['bandwidth_hz'])) if d.get('bandwidth_hz') else '',
                    os.path.basename(d['cal_HiZ']) if has_cal[name] else
                    ('not characterized: RIN only, no optical power' if det_ok[name] else
                     'characterization file not found' if d.get('cal_HiZ') else 'not characterized'),
                    os.path.basename(rc) if rc and os.path.isfile(rc) else ('NOT FOUND: ' + rc if rc else 'not calibrated'))
                b = tk.Button(root, text=text, width=70, justify='left',
                              state='normal' if det_ok[name] and not ask_tee else 'disabled',
                              command=lambda n=name: (choice.update(det=n, done=True), root.destroy()))
                b.pack(padx=16, pady=3)
                det_buttons.append((b, det_ok[name]))
            b = tk.Button(root, text='None: settings and pop-ups as in CHANNELS', width=70,
                          state='disabled' if ask_tee else 'normal',
                          command=lambda: (choice.update(det=None, done=True), root.destroy()))
            b.pack(padx=16, pady=3)
            det_buttons.append((b, True))
            if not ask_tee:
                tk.Label(root, text='Bias tee: %s' % bias_tee, fg='gray').pack(padx=16, pady=(4, 12))
            else:
                tk.Label(root, text='').pack()
        root.mainloop()
    except Exception:                                    # no display / no tkinter: console
        if ask_tee:
            keys = [k for k in bias_tees if tee_ok[k]]
            ans = rin.bt.prompt('Bias tee (%s): ' % ', '.join('%d = %s' % (i + 1, k) for i, k in enumerate(keys))).strip()
            if not (ans.isdigit() and 0 < int(ans) <= len(keys)):
                raise SystemExit('No bias tee chosen, aborted.')
            choice['tee'] = keys[int(ans) - 1]
        if ask_det:
            names = [k for k in detectors if det_ok[k]] + ['None']
            ans = rin.bt.prompt('Detector (%s): ' % ', '.join('%d = %s' % (i + 1, n) for i, n in enumerate(names))).strip()
            if not (ans.isdigit() and 0 < int(ans) <= len(names)):
                raise SystemExit('No detector chosen, aborted.')
            choice['det'] = None if names[int(ans) - 1] == 'None' else names[int(ans) - 1]
        choice['done'] = True
    if not choice['done']:
        raise SystemExit('Window closed, aborted.')
    return choice['det'], choice['tee']


def _by_nm(table, wavelength_nm):
    """The entry of a {nm: value} dict within 1 nm of wavelength_nm, else None."""
    for nm, v in (table or {}).items():
        if wavelength_nm and abs(float(nm) - float(wavelength_nm)) <= 1:
            return v
    return None


def detector_channel(d, wavelength_nm, bias_tee_cal):
    """Channel settings (entries for CHANNELS) set by one DETECTORS entry, the laser wavelength and a bias tee
    characterization folder. Shared with rin_measurement_parallel.py."""
    cal = _by_nm(d.get('cal_HiZ_by_nm'), wavelength_nm) or d['cal_HiZ']
    return dict(pd_model=d['pd_model'], pd_cal=cal, pd_cal_preselect=cal,
                pd_output_ohm=float(d['output_ohm']), pd_max_hiz_V=float(d['max_hiz_V']),
                transimpedance_V_A=d.get('tia_hiz_V_A'), responsivity_A_W=None, bias_tee_cal=bias_tee_cal,
                bias_tee_cal_preselect=bias_tee_cal, response_cal=d.get('response_cal') or '',
                response_cal_nm=float(d.get('response_cal_nm', 1550.0)), wavelength_nm=wavelength_nm,
                responsivity_ratio=_by_nm(d.get('responsivity_ratio'), wavelength_nm))


def apply_detector(g, name, tee=None):
    """The bias tee's characterization folder, and the detector's entries and calibration files -> the first
    CHANNELS entry (a copy). The HighFinesse comparison is switched off away from HIGHFINESSE_NM."""
    g = dict(g, DETECTOR=name)
    wl = g.get('WAVELENGTH_NM')
    if g.get('COMPARE_HIGHFINESSE') and wl and abs(wl - g['HIGHFINESSE_NM']) > 1:
        print('NOTE: laser at %g nm, the HighFinesse LWA-1k works at %g nm: no HighFinesse comparison.' % (wl, g['HIGHFINESSE_NM']))
        g['COMPARE_HIGHFINESSE'] = False
    if tee:
        g.update(BIAS_TEE=tee, BIAS_TEE_CAL=bias_tee_path(g['BIAS_TEES'], tee))
    chans = [dict(c) for c in g['CHANNELS']]
    if not name:                                         # pop-ups as in CHANNELS; the chosen bias tee is preselected
        for c in chans:
            c['bias_tee_cal_preselect'] = g['BIAS_TEE_CAL']
            if wl and c.get('wavelength_nm') is None:
                c['wavelength_nm'] = wl
        g['CHANNELS'] = chans
        return g
    chans[0].update(detector_channel(g['DETECTORS'][name], wl, g['BIAS_TEE_CAL']))
    g['CHANNELS'] = chans
    return g


def main():
    name, tee = choose_setup(DETECTORS, BIAS_TEES, DETECTOR, BIAS_TEE, allow_uncharacterized=True)
    cfg = rin.config_from_globals(apply_detector(globals(), name, tee))
    rin.validate_config(cfg)
    rin.bt.VERBOSE = cfg.VERBOSE
    c = cfg.CHANNELS[0]
    print('Bias tee: %s (%s)' % (tee, cfg.BIAS_TEE_CAL) if name else 'Bias tee: pop-up (preselected %s)' % cfg.BIAS_TEE_CAL)
    print('Detector [%s]: %s, output R %g ohm (ESA voltage x %.3f), laser %s'
          % (c['name'], name or 'as in CHANNELS', c['pd_output_ohm'], (cfg.ESA_INPUT_OHM + c['pd_output_ohm']) / cfg.ESA_INPUT_OHM,
             ('%g nm' % c['wavelength_nm']) if c.get('wavelength_nm') else 'wavelength not set'))

    label = rin.bt.safe_name(rin.bt.ask_label(cfg.SAVE_FOLDER, cfg.DEFAULT_SAVE_LABEL, title='RIN measurement')) or 'unlabelled'
    print('Label: %s   (saved in %s)' % (label, os.path.join(cfg.SAVE_FOLDER, label)))
    rin.prepare_label_folder(cfg, label)

    R = rin.RinSetup(cfg, range_from_calibration=cfg.RANGE_FROM_CALIBRATION)   # connects, prints the calibration files used
                                                         # and the calibrated / NOT calibrated bands of the range
    try:
        R.prepare_dc_monitors()                          # Keithley: reset only if not a high-Z voltmeter
        R.confirm_dc_block()                             # ESA: DC coupling only after 'yes'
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
                rin.run_measurement(R, label, background)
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
