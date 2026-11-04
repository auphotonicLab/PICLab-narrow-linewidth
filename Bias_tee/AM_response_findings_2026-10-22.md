# AM response test: findings (2026-10-22)

**Question:** why does RIN measured with bias tee + ESA differ from the HighFinesse LWA-1k, and not by a constant offset?

**Answer:** the bias tee + ESA chain is right to about 0.2 dB. The differences come from the detectors and from the
HighFinesse itself. Between 10 kHz and 1 MHz, instruments and detectors agree within about ±1 dB. Above 1 MHz, trust
the ESA chain over the HighFinesse.

## Setup

- **Laser and modulation:** NKT, 10 mW, EDFA 1090 mA. MZI amplitude modulator biased at quadrature (1.95 V), driven
  with a 20 mVpp sine from the SDG6022X. This gives m ≈ 0.7–0.8 %, a tone near −45 dBc. The splitter sends the same
  modulation to every instrument.
- **ESA chain:** detector → bias tee no. 1 → EF500 DC block → R&S FSW50. The bias tee DC port goes to the Keithley 2450
  as a 0 A high-Z voltmeter.
- **Scope:** Siglent SDS2352X-E. The same channel is switched between A50 (tone) and D50 (DC level).
- **HighFinesse:** captured from Python with power averaging. This avoids the GUI's dB-averaging bias.
- **Script:** `am_response_test.py`. Detectors are swapped with `ESA_DETECTOR` / `SCOPE_DETECTOR`, and their settings
  are in `DETECTORS`.

## Findings

### 1. Bias tee + ESA chain: validated

- **Tone test, detectors swapped between runs (11:13 and 16:20):** the chain read the same as the scope within
  ±0.1 dB up to 3 MHz. The 204 kHz and 295 kHz tones scatter by ±0.25 dB. At 4.9 and 8.1 MHz the chain reads +0.3 and
  +0.5 dB high, most likely the scope rolling off.
- **Bias-tee loss with the real detector as source** (HP11982A, `bias_tee_insertion_test.py`, run 17:15): measured
  0.31–0.55 dB for the bias tee alone (the EF500 is in both wirings of that test), against 0.25–0.33 dB for the bias
  tee alone in the stage 2 calibration (50 Ω generator). So with the HP the bias tee loses about 0.15 dB *more*. The
  scripts then under-correct the HP slightly, which makes it read about 0.15 dB low, not high.
  - The scripts correct with the stage 2 loss of bias tee + EF500 together (0.50–0.64 dB). The EF500's share (about
    0.25 dB) was not re-tested with the HP.
- **Earlier checks:**
  - Shot noise: the ESA reads 2qI within −0.2 dB (0.3–2 MHz) and −0.4 dB (2–8 MHz).
  - Electrical tone test, ESA vs scope: +0.03 to +0.08 dB.

### 2. HighFinesse LWA-1k

- **GUI averaging is biased:**
  - RIN is averaged in dB: −2.17 dB at n = 10, −2.33 dB at n = 20.
  - FN is averaged as amplitude: −0.93 dB at n = 10, −0.99 dB at n = 20.

  The Python capture with power averaging avoids this (see `HighFinesse_LWA/README.md`).
- **It rolls off above about 1 MHz.** HighFinesse − scope:

  | Frequency | HighFinesse − scope |
  |---|---|
  | below 1 MHz | +0.2 … +0.6 dB |
  | 3 MHz | ≈ 0 dB |
  | 4.9 MHz | −1.2 … −1.9 dB |
  | 8.1 MHz | −3.3 … −3.6 dB |

  This is seen in every run, with either detector on the scope.

### 3. PDA05CF2 (DET1 + SM1FCA2): response step

- **About −0.9 dB between 50 kHz and 300 kHz**, relative to 10–49 kHz, then flat to 3 MHz.
- **It belongs to the detector.** When the detectors are swapped between the ESA and the scope, the step changes sign.
  The HP and the HighFinesse agree in shape.
- **It is the cause of the original ~1 dB mid-band gap** between the ESA RIN and the HighFinesse.

### 4. HP11982A: DC level depends on the load

- **Characterizations (same split 0.3499):**

  | Load | V/mW | File |
  |---|---|---|
  | Through the bias tee into the Keithley (Hi-Z) | 0.9749 | `2026-10-22_15-09-37` |
  | Into the scope's 50 Ω input | 0.1496 | `2026-10-22_15-47-57` |

  - The ratio is 6.52 and constant within about 2 % from 0.2 to 3.3 mW (3 % including 0.1 mW). That gives an effective output resistance of
    50 × (6.52 − 1) = **276 Ω**, now the HP's output-resistance setting in `DETECTORS`.
  - The "1 % compression at 1.1 mW" printed for the 50 Ω run is scatter: V/P stays 0.147–0.151 V/mW up to 3.3 mW.
- **Do not use the 2026-10-20 HP "50 ohm" files.** Their 0.93 V/mW shows there was no real 50 Ω load. The 2026-10-20
  Hi-Z files agree with today's Hi-Z characterization within 2 %.
- **Results:**
  - With 1 Ω (the wrong assumption) the ESA chain read 14.6–15.2 dB low.
  - With 276 Ω, ESA (HP) − HighFinesse is +0.9 … +1.2 dB from 10 to 700 kHz.
  - With the HP itself on the scope (50 Ω for both AC and DC), HighFinesse − scope is +0.4 … +0.6 dB. So the HP alone
    reads 0.4–0.6 dB below the HighFinesse, while on the ESA chain it reads about 1 dB above it.
- **What this means:** the DC-derived scaling (6.52) is about 1–1.5 dB too large for the AC signal, which matches an
  effective resistance of about 225–235 Ω instead of 276 Ω. This is the main remaining uncertainty for the HP on the
  ESA chain.
- **Data sheet:** 300 V/W nominal (> 200 V/W warranted) into a 50 Ω output, 1.5 mW operating peak input, 10 mW safe
  average input.

## Conclusion

| Item | Uncertainty |
|---|---|
| Bias tee + ESA chain | ≈ 0.2 dB (validated; bias tee correction within ≈ 0.15 dB with the HP) |
| PDA05CF2 frequency response | −0.9 dB step, 50–300 kHz |
| HP11982A absolute level on the ESA chain | about +1 dB, flat |
| HighFinesse above 1 MHz | rolls off: −0.5 dB at 2 MHz, −3.3 dB at 8 MHz |
| **Overall, 10 kHz – 1 MHz** | **±1 dB between instruments and detectors** |

**For RIN measurements:**
- Use the ESA chain.
- With the PDA05CF2, keep its −0.9 dB mid-band step in mind.
- With the HP, set the output resistance to 276 Ω and use the bias-tee Hi-Z calibration file. Expect the level to be
  about +1 dB uncertain.
- Compare with the HighFinesse only below about 1 MHz.

**Open:** the HP's AC behaviour into 50 Ω versus its DC behaviour (225–235 Ω effective at AC versus 276 Ω at DC), and
where the PDA05CF2 step comes from.

**Checking it yourself:** `am_response_findings.ipynb` in this folder re-derives every number above from the saved
files.

## Data (`C:\Users\Group Login\Documents\Jeppe_Surrow\`)

- **`AM_response\NKT_10mW_EDFA1090mA_ESA_Keithley_bias_tee_PDA05CF2_Scope_HP11982A_HF_Python\2026-10-22_11-13-25`:**
  PDA on the ESA chain, HP on the scope.
- **`AM_response\NKT_10mW_EDFA1090mA_ESA_Keithley_bias_tee_HP11982A_Scope_PDA05CF2_HF_Python\`:**
  HP on the ESA chain, PDA on the scope.
  - `2026-10-22_14-24-19`: HP output resistance at the old 1 Ω setting, so the ESA values are **16.11 dB low**.
  - `2026-10-22_16-20-31`: 276 Ω, valid.
- **`AM_response\bias_tee_no_1_insertion_loss_HP11982A\`:** bias-tee loss tests.
  - `2026-10-22_16-58-36`: **invalid**. The light on the HP dropped by 12 % during the run.
  - `2026-10-22_17-15-50`: valid, about 1 % drift.
- **`Photodetector\`:** HP characterizations `2026-10-22_15-09-37_HP11982A_Bias_tee_setup_1550nm_HiZ.h5` and
  `2026-10-22_15-47-57_HP11982A_50_Ohm_to_scope_1550nm_50ohm.h5`.
- **`Bias_tee\Bias_tee_no_1_full_charac_inc_DC\`:** bias tee calibration. Stage 2, AC loss 0.37–0.64 dB, measured
  with the 50 Ω SDG.

## Scripts (`Bias_tee\` and `Photodetector\` in the repo)

- **`am_response_test.py`:** `DETECTORS` table. HP: output resistance 276 Ω and the 2026-10-22 calibration files.
- **`bias_tee_insertion_test.py`:** bias-tee loss with the real detector as source (tee → direct → tee). It compares
  with the calibrated loss of the bias tee alone (stage 2 'ref EF500' − 'tee+EF500'). With
  `DIRECT_KEITHLEY_ON_T = True`, each tone is referred to the detector's own DC level in every pass. Use a BNC T at the
  detector output in the direct pass.
- **`photodetector_characterization.py`:** no Keithley reset when it is already a 0 A high-Z voltmeter. Otherwise it
  warns you to unplug before the reset and to reconnect after it.
