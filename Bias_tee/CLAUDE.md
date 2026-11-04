# Bias_tee - RIN measurement chain (context for Claude Code)

The repository-wide conventions are in `../CLAUDE.md` (HDF5, linear-power averaging, `py -3`). This file covers
the bias tee / RIN project. The current state and next steps are in the newest `HANDOFF_*.md` here: read it first.
The detailed physics and results are in `README.md`.

## What the project does
Measures laser RIN (relative intensity noise) with:
photodetector -> custom **bias tee** -> AC port -> **EF500 DC block** -> **R&S FSW50 ESA**; the bias tee DC port ->
**Keithley as a 0 A / high-Z voltmeter**. RIN = S_voc / V_dc^2, with S_voc from the ESA corrected for the bias tee +
EF500 loss, the detector output resistance R (factor ((50 + R)/50)^2) and the detector's measured AC response.
It is checked against a HighFinesse LWA-1k on the other arm of a splitter (read from Python, power-averaged).

## Scripts (settings block of UPPERCASE constants at the top; run `py -3 <script>.py` in this folder)
| Script | Does |
|---|---|
| `bias_tee_characterization.py` + `bias_tee_utils.py` | Bias tee calibration, SDG CH1 + scope + Keithley 2450. Stage 1 references, stage 2 bias tee AC loss at 7 DC levels, stage 3 DC reading through the tee vs direct. Options `FINE_SWEEP` (2-10 MHz, 0 V only), `LOW_SWEEP` (100-1000 Hz, every DC level). |
| `bias_tee_model.py`, `bias_tee_model_run.py` | Circuit model of the tee (design values only, no fits - the user's decision). |
| `bias_tee_reprocess.py` | Re-makes the plots of a characterization run from its h5. |
| `rin_measurement.py` + `rin_utils.py` | The RIN measurement. Start window: bias tee (`BIAS_TEES`) and detector (`DETECTORS`). |
| `rin_comparison_test.py` | AM tones through the ESA chain vs HighFinesse / scope (settings from `rin_measurement.py`). |
| `absolute_response_test.py` | Absolute detector AC response by the modulator-harmonic method (H3/H1 -> beta); writes `_response.csv` = `DETECTORS[...]['response_cal']`. Uses SDG **CH2** and the **Keithley 2401**, but it must NOT run while the characterization uses the SDG (two connections to the SDG mix up the replies, see rule 5). |
| `keithley_2401_live_test.py` | Step-by-step live test of the 2401 driver (see the handoff). |
| `rin_compare_highfinesse.py`, `live_test_bias_tee.py` | Small helpers. |

Old, to be removed by the user with `git rm`: `am_response_test.py`, `am_harmonic_calibration.py`,
`bias_tee_insertion_test.py`, `bias_tee.ipynb`, `am_response_findings.ipynb`.

Instrument drivers: `../lab-control/Lab_control.py` (shared with other projects - change it only if asked). The
2401 driver (`Keithley2401`) and the per-model Keithley handling (`DC_METERS`, `DcMonitor`) are in `rin_utils.py`.

## Instruments
| Instrument | Address | Used by |
|---|---|---|
| Siglent SDG6022X generator | 192.168.1.101 | CH1: characterization; CH2: absolute response test (`AFG_CH = 2`) |
| Siglent SDS2352X-E scope | 192.168.1.52 | characterization (DC50) |
| R&S FSW50 ESA | 192.168.1.7 | RIN scripts |
| Keithley 2450 | 192.168.1.151 | characterization, `rin_measurement.py` |
| Keithley 2401 | RS-232 via USB adapter (CH340, driver from WCH): COM11, 57600 baud, CR terminator (2026-10-30; the COM number follows the adapter / USB port) | absolute response test (`KEITHLEY = '2401'`), `Photodetector/photodetector_characterization.py` |
| Siglent SPD3303X (modulator bias) | 192.168.1.31 | AM tests |
| HighFinesse LWA-1k | GUI on this PC, `../HighFinesse_LWA/lwa_utils.py` | RIN scripts |

## Safety rules - never break these
1. **Bias tee DC port: never a low impedance, never a voltage source.** The 100 mH inductor is rated 9 mA. Only a
   Keithley as 0 A current source / voltmeter with the **high-Z output-off state** (2450: `:OUTP:CURR:SMOD HIMP`,
   2401: `:OUTP:SMOD HIMP`) may be on it.
2. **A Keithley reset (`*RST`) is a near short** (default output-off state NORMAL = 0 V source). Reset only after the
   user has unplugged it from the bias tee, confirmed with ENTER. Never reset otherwise.
3. **Never answer a prompt on the user's behalf** (no piping ENTER / 'yes' into a script). The scripts' prompts are
   wiring and safety confirmations that the user must do physically. Your shell cannot answer `input()` prompts,
   so for live tests write small non-interactive checks, and ask the user in chat before any step that needs
   re-wiring, switches an output on, or touches anything connected to a bias tee.
4. **EF500 DC block always at the ESA input** when the ESA is DC-coupled; leave the ESA AC-coupled.
5. **Do not touch an instrument a running script uses.** Ask what is running first. In particular never connect to
   the 2450 (192.168.1.151) or the SDG (192.168.1.101, **either channel**, not even read-only) while
   `bias_tee_characterization.py` runs. Tested 2026-10-30: a second LAN connection to the SDG6022X made the replies cross
   (a `C2:BSWV?` got the answer to the other script's `C1:OUTP?`), and the characterization's stage 3-B timed out.

## How the user works (follow this)
- **Verify every write**: re-read a changed file and compare before saying it is done. Never claim a change you
  did not check.
- **No backup files** - the folder is a git repo. Do not commit unless asked.
- The user edits settings in these files: always start from the current file, merge, never overwrite their edits.
- Read values from files (h5 / csv) rather than hard-coding them. Short, meaningful comments.
- Terminal output: clear, blank lines / bars around prompts; ENTER prompts for actions, the typed word `yes` only
  for safety checks. Prompts beep (`PROMPT_SOUND`) and ignore keys typed while the script was busy.
- ESA: attenuation auto, set the reference level (lab rule).
- Bias tee characterization uses the scope. No fancy fits: the calibration is the measured data.
- Explain in plain terms; test new code (simulated instruments are fine) before handing it over, and say what
  was not tested on the hardware.
