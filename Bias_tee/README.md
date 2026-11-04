# Bias tee characterization

Characterizes the custom bias tee (1 kHz – 10 MHz) while mimicking a Thorlabs amplified photodetector
(PDA05CF2, PDA10A2, ...). A Siglent SDG6022X supplies AC + DC, the receiver is the Siglent SDS2352X-E scope
(raw time data → flat-top FFT), the R&S FSW50 or the Siglent SSA3021X, and a Keithley 2450 monitors the DC port.

| File | Role |
|---|---|
| `bias_tee_characterization.py` | Settings + `STAGES_TO_RUN`. Edit, then run this one. |
| `bias_tee_utils.py` | Instrument handling, safety checks, analysis, plots, saving. |
| `../lab-control/Lab_control.py` | Instrument classes (SDG, Keithley 2450, FSW50, SSA, SDS scope). |

---

## 1. Loads and impedances – what the script assumes and does

Everything below is about **which impedance each instrument sees**, because it decides what the numbers mean.

### 1.1 Signal generator (SDG6022X)
* Output impedance 50 Ω. The SDG shows/uses amplitude and offset **as seen by a 50 Ω load**; into a high-impedance
  load the real voltage is **twice** the typed value.
* The script forces the load setting to 50 Ω (`C1:OUTP LOAD,50`) *before* setting amplitude/offset, and **reads
  `C1:OUTP?` back at every frequency point** – it stops if the load is not 50 Ω.
* Amplitude, offset and frequency are also read back (`C1:BSWV?`) and compared with what was asked for, before the
  output is switched on. The SDG output is forced OFF while configuring, at every re-wiring prompt and at exit.
* Typed `VPP = 0.5` therefore means 0.5 Vpp across 50 Ω = 0.25 V peak = **−2.04 dBm**, which is drawn as the dotted
  "ideal" line in the report.

### 1.2 Thorlabs PD emulation (DC levels)
* A Thorlabs PD has a 50 Ω series resistor: **0–5 V into 50 Ω = 0–10 V into Hi-Z**.
* `PD_DC_LEVELS_V` are "PD output **into 50 Ω**" values, typed directly as the SDG offset (SDG in 50 Ω mode).
* In the bias tee the AC path ends in 50 Ω (receiver) but the DC path is (almost) open, so the DC voltage at the DC
  port – what the Keithley reads – is the open-circuit value: **`DC_AT_TEE_FACTOR` (= 2) × typed offset**
  (offset 4.5 V → Keithley ≈ 9 V; PD limit into Hi-Z is 10 V).
* This relies on **no DC current flowing**, i.e. the DC block (EF500) / AC-coupling in front of the receiver. If DC
  could leak into the 50 Ω receiver the Keithley would read ≈ 1 × offset instead – the script flags that
  (deviation > `DC_TOL_FRAC`/`DC_TOL_ABS_V` from the expected value).
* `DC + VPP/2` must stay ≤ `PD_MAX_50OHM_V` (5 V). Hence the top level is **4.5 V**, not 5 V (4.5 + 0.25 = 4.75 V);
  `validate_config` warns if you set more. (Whether the SDG accepts ±5 V offset into 50 Ω is **not verified**.)

### 1.3 Receivers
| Receiver | Input as used | How the power is obtained |
|---|---|---|
| **FSW50 / SSA3021X** | 50 Ω | Peak of the trace, dBm directly (SSA starts at 9 kHz; lower points are skipped). |
| **SDS2352X-E scope** | **1 MΩ** input → needs an **external 50 Ω feed-through terminator** on the BNC | Raw 8-bit record → flat-top FFT → `P = Vpk²/(2·50 Ω)` (dBm into 50 Ω). Coupling `D1M`/`A1M`. |

* The scope's 1 MΩ input is *not* a 50 Ω load; without the feed-through the AC path would see a ~open end and the
  numbers (and the PD/bias-tee behaviour) would be wrong. The scope's own input capacitance is in parallel with the
  terminator; it is the same in reference and measurement. The channel menu of your scope may offer a 50 Ω input
  (`D50`/`A50`; the guide says "varies by model") – not checked, not used.
* **Receiver load errors cancel in the comparisons:** every result is "sample − reference" measured with the *same*
  receiver and cables/adapters (stage 1: EF500 vs. direct; stage 2A: tee+EF500 vs. EF500; stage 2B: tee-only vs. direct).
  Absolute dBm values are only as good as the 50 Ω assumption.
* **DC-coupled ESA = risk.** The FSW manual requires you to protect a DC-coupled input from DC. The script therefore
  forces the SDG off, verifies offset = 0 V by read-back before the output is switched on, and refuses any offset while
  an ESA is DC-coupled. The scope's 1 MΩ DC coupling tolerates DC and is not treated as dangerous.
* AC coupling of a receiver acts as a high-pass at low frequency – stage 1-C (EF500, receiver AC-coupled, pure AC)
  isolates that effect from the DC block.
* SSA3021X: no coupling command is used; **its maximum DC input rating is not in the files I have – check before using
  it with DC** (stage 3).

### 1.4 DC block (EF500) and bias tee
* EF500: BNC feed-through in a 50 Ω system; its insertion loss is stage 1. Use the same BNC–SMA adapters in the
  reference and the measurement.
* Bias tee: AC path terminated by the receiver (through the EF500); DC port goes **only** to the Keithley. Nothing else
  may be connected to the DC port.

### 1.5 DC monitor (Keithley 2450) – high impedance, why it matters
* **Why:** the DC path (inductor, 100 mH rated 9 mA according to the slides) sees the SDG's open-circuit voltage
  (2 × offset) behind 50 Ω. Any low-resistance load on the DC port draws `I ≈ 2·offset / 50 Ω`: an offset of only
  **0.225 V already gives 9 mA**, 4.5 V gives ~180 mA. The Keithley must never present a short (or source voltage).
* **How it is configured** (`SetHighZVoltmeter`): `*RST`, **source 0 A**, voltage limit 20 V, **measure voltage, 2-wire**,
  and the **output-off state set to HIGH-IMPEDANCE** (`:OUTP:CURR:SMOD HIMP`, and also `:OUTP:VOLT:SMOD HIMP`). The 2450
  reference manual states that the default (normal) output-off state is a 0 V source – i.e. a near short – and that
  the current source must use the high-impedance off state.
* **Input resistance:** Keithley's own specification (SPEC-2450C, August 2020): voltage-measurement **input resistance
  > 10 GΩ on all ranges** (page 2) and sense input impedance > 10 GΩ (page 4). So at 9 V the current is < 1 nA – a
  factor > 10⁶ below 9 mA; the exact number does not matter, only that it is not a source/short. *(This value is from
  the datasheet, not from the reference manual, and I read it through a web summary – please glance at page 2.)*
  Source: <https://download.tek.com/document/SPEC-2450C_August_2020.pdf>
* **Checks while running:**
  * `AssertHighZ()`: function = CURR, source = 0 A, off-state = HIMP – before the signal is switched on and at every DC reading.
  * The voltage limit (20 V) is above the largest DC at the tee (9 V); the manual warns that an external voltage above
    the limit makes the 2450 draw excessive current.
  * The Keithley must be **disconnected during its `*RST`** (the off-state is briefly "normal" until HIMP is set); the
    script says so and waits for you.
  * It prints/logs which terminals are used (reset selects **FRONT**; connect to the front HI/LO).
  * Reading outside **25 %–150 %** of 2 × offset (`DC_ABORT_LOW_FRAC`/`HIGH_FRAC`) → SDG off, stage aborted, partial
    data saved (`_PARTIAL_*`) – means "not connected / wrong terminals / wrong SDG load".
  * Reading > `PD_MAX_HIZ_V` + 1 V → abort.
* NPLC = 1 (20 ms at 50 Hz mains) averages most of the small AC that leaks through the inductors at ≥ 1 kHz.

### 1.6 Protection against a short on the DC port
A short at the DC port is the one thing that can hurt the inductors (offset 0.225 V → 9 mA; 4.5 V → ~180 mA). What is done:

| Layer | What | Covers |
|---|---|---|
| **Hardware (recommended)** | **100 kΩ resistor in series with the Keithley HI line, mounted at the bias tee DC connector** (e.g. inside a BNC/SMA-to-banana adapter), LO direct. Then `DC_PORT_SERIES_R_OHM = 100e3`. | Any short downstream of the resistor (cable, banana plugs, Keithley in the wrong mode): ≤ 9 V / 100 kΩ = 90 µA, independent of software. |
| Software pre-check | Each DC sweep first applies only `DC_PRECHECK_OFFSET_V` (0.1 V → ≤ 4 mA into a dead short) and requires the Keithley to read ≈ 2× that; otherwise the SDG is switched off and the real level is **never applied**. | Keithley not connected, wrong terminals, short / wrong load on the DC port, wrong SDG load. |
| Software, every point | Keithley must read 25 %–150 % of 2 × offset or the stage aborts (SDG off, partial data saved). | A short or disconnection appearing during the sweep (detected within one point, ≈ SETTLE_S). |
| Software, before output ON | `AssertHighZ()` (0 A, high-Z off-state) and **voltage limit > 1.2 × expected DC + 1 V**. | Keithley left in voltage mode / normal off-state / too low a limit (the 2450 would then sink current). |
| Config check | `validate_config` rejects a pre-check offset whose short current exceeds half the rating; the wiring prompt warns when the highest DC level would exceed the rating into a short and no series resistor is declared. | Mis-set levels. |

*The series resistor does not disturb the DC reading:* the Keithley draws ~0 A, so there is no voltage drop; the divider with the
> 10 GΩ input gives an error of R/(R + 10 GΩ) ≈ 1·10⁻⁵ (90 µV at 9 V for 100 kΩ). Cable capacitance × 100 kΩ is ~10–100 µs –
irrelevant against `SETTLE_S`. It must sit **at the bias tee end**: a resistor at the Keithley end would leave the cable
itself unprotected. It does not protect against a fault inside the bias tee or between SDG and tee. If you want to confirm it:
read the same DC level (SDG straight into the Keithley) with and without the resistor – the readings should agree to ≪ 0.1 %.

---

## 2. Running

1. In `bias_tee_characterization.py` set `MEASUREMENT` (`'scope'`, `'fsw'`, `'ssa'`), the IP addresses (**`SCOPE_IP`
   is empty**), `SAVE_FOLDER` (defaults to a `data` folder next to the script) and `STAGES_TO_RUN`.
2. Run the script. A pop-up asks for the label; data go to `SAVE_FOLDER/<label>/`.
3. Follow the on-screen wiring prompts (the SDG output is off while you re-wire).
4. For the scope's own FFT in the screenshots: enable Math → FFT (Flat Top) on the scope screen first.
5. When the script waits for you it beeps (2 beeps; 3 for a safety check that needs 'yes'; `PROMPT_SOUND`), and
   keys pressed while it was busy are thrown away: a stray ENTER cannot answer the next prompt.

All main measurements use **DC50** on the scope (receiver DC-coupled). AC50 is only an optional *extra*
(`STAGE1_ALSO_AC_COUPLED`). Run `STAGES_TO_RUN = [1, 2]` in one go: stage 2 takes its references from stage 1.

Optional extra points:
* `FINE_SWEEP`: 2-10 MHz in 0.1 MHz steps (look for a narrow resonance), in the **0 V sweeps only**: above 1 kHz the
  loss does not depend on the DC level (no DC through the inductors; measured within a few 0.01 dB).
* `LOW_SWEEP`: `LOW_SWEEP_HZ` = 100-900 Hz (scope only), below the design range, at **every DC level**: here the AC
  capacitor (3 x 4.7 uF X7R) sets the loss, and X7R loses capacitance with DC bias (up to 7 V at the node). Model
  with the nominal C: 3.6 dB at 100 Hz, 0.6 dB at 300 Hz (50 ohm SDG); 10-20 % less C gives 4.1-4.8 dB and
  0.7-0.9 dB. The `_dcresponse` plot then also shows 100 and 300 Hz. Below ~300 Hz this loss depends
  strongly on the source impedance (model at 100 Hz: 0.5 dB for the HP11982A's 276 ohm), so the calibration there is
  right for 50 ohm detectors only. The AC also reaches the DC port at these frequencies; the frequencies are multiples
  of 50 Hz (checked), so the Keithley's 20 ms reading (1 PLC) averages whole periods of it. No risk to the inductors:
  the 33 nF feedthrough closes the DC side, the inductor current is a few uA.
Pass/fail (`PASS_TOL_DB`) is judged between `DESIGN_MIN_HZ` (1 kHz) and `DESIGN_MAX_HZ` (10 MHz) only.

| Stage | Wiring | Result |
|---|---|---|
| 1 | **No bias tee, no Keithley.** A: SDG → receiver (direct). B: SDG → EF500 → receiver. Both at 0 V (pure AC) and every level in `PD_DC_LEVELS_V` (scope only; an ESA only does 0 V). The EF500 then stays on the receiver. | DC block insertion loss; no-tee response vs DC level (all references) |
| 2A | SDG → bias tee (AC out → EF500 → receiver, DC out → Keithley), all DC levels. Reference = stage 1 B at the same DC level. | Bias tee insertion loss vs DC level |
| 2B | EF500 removed: tee AC port → scope directly, all DC levels. Reference = stage 1 A at the same DC level. *(scope only)* | DC isolation of the AC port; tee-only insertion loss |
| 3 | DC only (pure DC from the SDG, receiver not measured). A: SDG → bias tee, DC port → Keithley, AC port as in stage 2 (nothing to change after stage 2). B: SDG → Keithley directly (same cable). All levels in `PD_DC_LEVELS_V`. (Before 2026-10-30 the order was the other way round: A = direct, B = through the tee.) | Keithley vs 2 × SDG offset (the SDG's own DC error) and **tee − direct** per level = effect of the bias tee on the DC reading, with the RIN error it causes (`_dc.csv`, `_report.pdf`) |

## 3. Output files (per stage, `<timestamp>_stage<N>_…`)

Raw data and figures are saved next to the h5. Figures are also collected in a `figures/` subfolder after reprocessing.

| File | Contents |
|---|---|
| `_data.h5` | All waveforms, spectra, settings, instrument read-backs, script sources |
| `_summary.csv` | One row per frequency point per sweep |
| `_report.pdf/.svg` | Power vs frequency, delta (insertion loss), DC monitor, harmonics |
| `_spectra.pdf/.svg` | FFT spectra at selected frequencies |
| `_fftcheck.pdf/.svg` | Scope screenshot vs computed FFT (scope only) |
| `_allspectra.pdf/.svg` | All FFT spectra overlaid |
| `_dcresponse.pdf/.svg` | AC power change vs DC bias level (stages 1 and 2) |
| `_screenshots/*.png` | Scope screen grabs |
| `_log.txt` | Console log |

An aborted stage saves `_PARTIAL_data.h5` / `_PARTIAL_summary.csv`. Regenerate all plots from any h5 with `bias_tee_reprocess.py`.

---

## 5. Measurement results and interpretation

### 5.1 Why the Keithley reads 2 × the SDG offset

The SDG is in **50 Ω load mode**: the typed offset is the voltage across a 50 Ω load. The SDG's Thévenin
open-circuit voltage is therefore **2 × typed offset** (the 50 Ω source resistance drops the other half into a 50 Ω load).

The bias tee DC port terminates in the Keithley's > 10 GΩ input resistance — effectively an open circuit. Because no DC
current flows through the 50 Ω source impedance, the full open-circuit voltage appears at the DC port:

> **V_Keithley ≈ 2 × SDG offset**   (e.g. typed 3.50 V → 6.989 V measured, < 0.2 % error)

The factor of 2 also matches the Thorlabs PD convention: a PD with a 50 Ω series resistor produces 0–5 V into a 50 Ω
load = 0–10 V open-circuit. The bias tee DC port sees exactly that open-circuit voltage.

### 5.2 Why the insertion loss is ~0.14–0.33 dB (peak near 100 kHz)

First characterization (bias tee no. 1, Oct 2026, scope + SDG6022X, 1 kHz – 10 MHz):

| Measurement | 1 kHz | 10 kHz | 100 kHz | 1 MHz | 10 MHz |
|---|---|---|---|---|---|
| tee + EF500 vs EF500 only (stage 2A) | −0.14 dB | −0.24 dB | −0.26 dB | −0.25 dB | −0.14 dB |
| tee only vs direct (stage 2B) | −0.18 dB | −0.31 dB | −0.32 dB | −0.30 dB | −0.19 dB |

Values are essentially **independent of DC bias** (variation < 0.01 dB over 0–3.5 V SDG offset, i.e. 0–7 V at the DC port).
All 14 sweep comparisons **PASS** the 1.0 dB tolerance. Worst case: **0.33 dB**.

**Physical origin of the frequency shape** (`bias_tee_model.py`, run `bias_tee_model_run.py`; replaces `bias_tee.ipynb`):

The loss comes from the DC path loading the common node, not from the AC capacitor (3 × 4.7 µF, < 0.06 dB above 1 kHz).
Above ~5 kHz the 100 mH inductor is so large that its **1 kΩ damping resistor** sets the DC path impedance. 1 kΩ across
the 50 Ω source and 50 Ω load gives the ~0.2 dB plateau. Below ~5 kHz the 33 nF feedthrough capacitor is in series and
the loss drops (the dip near 2 kHz). The 100 mH self-resonance (90 kHz) does not show, because the 1 kΩ damps it.

Against the 30 MHz characterization (`bias_tee_no1_full_charac_inc_DC_fine_sweep`, 2026-10-27, scope, tee only vs
direct; the part values in `bias_tee_model.CIRCUIT` are the data-sheet values of the parts bought):
* below 1 MHz the model gives the shape (the dip near 2 kHz, the plateau from ~5 kHz), the measured loss is 0.07-0.13 dB
  higher (0.16 dB at 1 kHz, 0.29-0.30 dB at 10-100 kHz, 0.32 dB at 1 MHz);
* above 1 MHz the model predicts the loss to vanish (the 100 uH isolates the DC path); measured it falls only slowly,
  0.28 dB at 2 MHz to 0.17 dB at 10 MHz, and is 0.46 dB at 20 and 30 MHz;
* the fine sweep (0.1 MHz steps, 2-10 MHz) is smooth: no resonance.
The model is a simple design prediction; the RIN scripts use the measured loss (this run is `BIAS_TEES['No1']` in
`rin_measurement.py`). Predicted plateau for other sources: 0.20 dB at 50 ohm (SDG, PDA05CF2), 0.34 dB at 276 ohm (HP11982A),
0.40 dB for an ideal current source - the stage 2 calibration (SDG) can under-correct a high-impedance detector, which
the absolute response test includes. Stage 2 reports now show the model
prediction (`MODEL_PREDICTION`, `MODEL_CIRCUIT` in `bias_tee_characterization.py`).

**DC isolation at the AC port (`v_scope_dc`):** the scope channel is DC-coupled (DC50), so its mean voltage is a direct
read of any DC leaking through the bias tee capacitor to the AC output port. Measured value: **−4.4 mV at every DC
level** (0–3.5 V SDG offset, i.e. 0–7 V at the DC port) — identical to the 0 V case and consistent with the scope's
own offset error. The bias tee capacitor blocks DC essentially perfectly across the full 1 kHz – 10 MHz band.
`v_scope_dc` is stored per frequency point in the h5 and plotted in `_report.pdf` (bottom panel).

---

## 6. RIN measurement and RIN comparison test: HighFinesse read from Python

**Bias tee and detector at the start:** `rin_measurement.py` opens one window: first the bias tee (`BIAS_TEES`:
No1, No2, No3 with their characterization folders; one without a folder is greyed out), then the detector
(`DETECTORS`). The detector buttons stay greyed out until a bias tee is chosen. `BIAS_TEE` / `DETECTOR` set to a key
skip that question. `rin_comparison_test.py` asks only the bias tee, `absolute_response_test.py` both. A new bias tee
characterization: put its folder into `BIAS_TEES` (newest `*_stage2_data.h5` = AC loss, newest `*_stage3_data.h5` =
DC reading). The detectors' `response_cal` was measured with bias tee No1; it is valid with the others as the bias tee
calibration removes each tee's own loss (No2 is within 0.03 dB of No1 to 30 MHz).

`rin_measurement.py` and `rin_comparison_test.py` (formerly `am_response_test.py`) read the HighFinesse LWA directly from its running GUI
(`HIGHFINESSE_SOURCE = 'python'`, the default) through `../HighFinesse_LWA/lwa_utils.py`. There is no export
and no prompt, and every single capture is kept in the h5.

* **Averaging as the ESA:** while the ESA sweeps, `HF_AVERAGES` single captures are taken (`None` = as many as the
  ESA averages, `ESA_AVERAGES` = 20). They are averaged in **linear power**, like the ESA's RMS detector + power
  average, so **no dB-averaging correction** is applied (0 dB). The GUI's own averaging (in dB, −2.17 dB at n = 10)
  is not used.
* **HighFinesse GUI:** Noise mode **RIN** (checked at the start; FN stops the script) and Digitizer
  **Averaging Off** (cannot be read remotely). Do not click in the GUI while a measurement runs.
* `rin_measurement.py` only: `HIGHFINESSE_SOURCE = 'file'` restores the old way: you save "raw data" exports, which are corrected for the dB
  averaging from their *Av count*. A `.txt` written by Python (`HF_WRITE_GUI_TXT`) says
  `Python power average` in its header and is never corrected, also not by `rin_compare_highfinesse.py`.

**RIN comparison test** (Python only; any other averaging, e.g. n = 1 or the GUI's dB average, can be computed afterwards
from the captures saved in the h5), **per tone:**

1. ESA zoom around the tone (`TONE_*`).
2. Scope, if `SCOPE_ENABLE`.
3. **Full-span RIN measurement**, if `FULL_SPAN_RIN`. It is taken exactly as `rin_measurement.py` takes it:
   * the same `ESA_SEGMENTS`, i.e. two sweeps, 1–100 kHz at RBW 10 Hz / VBW 100 Hz and 0.1–10 MHz at RBW 100 Hz /
     VBW 1 kHz;
   * the same `ESA_AVERAGES` and reference level;
   * a full-span background (laser blocked).

   The HighFinesse is captured **during** these sweeps.
4. ESA zoom again, for the drift.

New results per tone:
* the tone as a RIN measurement sees it: integrated over ±5 RBW of its trace (~0.2 dB uncertain with one point per
  RBW). A tone on the 100 kHz boundary of the two sweeps is only partly in either trace and is flagged as `edge`;
* the noise next to it;
* the whole RIN compared with the HighFinesse in the same bins. The median over all bins is reported, plus the
  per-decade values without the bins of the tone.

**Tone placement:** `TONES_HZ` are at the centres of the log bins (10^((k + 0.5)/50), rounded to 100 Hz), e.g.
10.2 kHz instead of 10 kHz, and 107.2 kHz instead of 100 kHz. Round values sit exactly on bin edges, where the ESA and the
HighFinesse put the tone into neighbouring bins. 100 kHz is also the boundary of the two full-span sweeps. At the start,
`check_tones` warns about any tone near a bin edge or the sweep boundary and suggests a better value.

Outputs: `_am_full_span.pdf` (ESA − HighFinesse per bin for every tone), `_am_full_span/` (the RIN-measurement plot
per tone), and new `full_span_*` columns in `_am_summary.csv`.

---

## 7. Absolute response test (`absolute_response_test.py`, formerly `am_harmonic_calibration.py`)

The modulator's own harmonics give the true modulation depth at every tone. At quadrature H3/H1 = J3(β)/J1(β) depends
on β only, so no V_pi, drive voltage, modulator response or second detector is needed. The detector error =
measured H1 (ESA chain, all corrections) − 20 log10(m/√2).

Steps: SDG → EF500 → ESA at every tone (the SDG's own H3 becomes an uncertainty per tone), one bias sweep (visibility),
then per tone the H2 null (exact quadrature) and H1/H2/H3. The response at 3f enters β and is corrected iteratively.
Tones go up to a third of the highest bias tee calibration frequency (3.3 MHz for 10 MHz, 10 MHz for a 30 MHz
characterization), or `MAX_TONE_HZ`.

**Own instruments, but NOT while `bias_tee_characterization.py` runs** (which uses SDG CH1, the scope and the 2450). The 2401
and the 2450 do not conflict, but two connections to the SDG do: on 2026-10-30 a read-only monitor on SDG CH2 made the
SDG deliver the reply to the characterization's `C1:OUTP?` to the monitor (stage 3-B timed out), so the SDG cannot be shared
between two scripts. SDG channel `AFG_CH = 2` drives the modulator, and the DC monitor is the **Keithley 2401** over RS-232
(`KEITHLEY = '2401'`, `KEITHLEY_2401_PORT` e.g. `'COM3'`, `''` = asked from a list; baud rate and line ending are
found from its `*IDN?` reply). It is handled like the 2450: only when it is not already a 0 A / high-Z voltmeter is it
reset, after the unplug prompt, and the high-Z output-off state (`:OUTP:SMOD HIMP`) is set before the output is
switched on - the 2400's default, NORMAL, is a 0 V source, i.e. a near short on the bias tee DC port. The ESA
channel's `keithley_ip` is cleared, so this test never talks to the 2450. Naming the channel in every SDG command
does NOT make it safe to share the SDG (see above).
`rin_comparison_test.py` has the same `KEITHLEY` settings (default `'2450'`) and `AFG_CH` (default 1).

Output `_response.csv`: put its path into `DETECTORS[...]['response_cal']` in `rin_measurement.py`. Rows with
`use = 1` (uncertainty ≤ `MAX_USE_UNC_DB`, 3f measured) are the calibrated ones; `rin_measurement.py` and
`rin_comparison_test.py` apply all rows (`use = 0` ones as weakly calibrated), interpolated in log f and held constant
outside. With it, ESA − HighFinesse in the comparison test is the
HighFinesse's own error, i.e. a check of the absolute RIN.

**Measurement range and what is calibrated** (`rin_measurement.py`, `RANGE_FROM_CALIBRATION = True`): the ESA range is
`RANGE_START_HZ` (500 Hz) up to the smallest of `RANGE_STOP_CHOICES_HZ` (10 / 30 MHz) that reaches the highest frequency
of the detector's response table (PDA10D2 8.1 MHz → 10 MHz; HP11982A, PDA05CF2 29.7 MHz → 30 MHz), at most the end of the
bias tee characterization; above the last `ESA_SEGMENTS` stop one segment with RBW `RANGE_EXTRA_RBW_HZ` (1 kHz) is added.
Every row of the response table is applied, including the `use = 0` rows. *Calibrated* (1) = inside the `use = 1` rows of
the table (and the bias tee characterization); *weakly calibrated* (0.5) = inside the table but only `use = 0` rows (3f not
measured / large uncertainty: applied, not verified); *not calibrated* (0) = outside the table, the end value is held. The
log (at the start and before every measurement), the summary (`*`), the plots (light / darker grey band) and the CSV / h5
(`response_calibrated`, `response_uncertainty_dB`) say so. The uncertainty is the table's uncertainty column only (nothing
added). A background taken with other `ESA_SEGMENTS` cannot be reused.
