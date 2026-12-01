# Publication review of the RIN measurement code

Goal: every line of code that touched the published data has been read by a person, its instrument
commands checked against the manuals, and its comments written by that person. The code that ran stays
untouched; the reviewed copy differs from it only in comments, and a script proves that.

## Folders

| Folder | What it is | Edit? |
| --- | --- | --- |
| `as_run/rin_measurement/` | the exact sources stored in the RIN h5 files (15 Nov, commit `c614f9cd` + uncommitted changes) | **never** |
| `as_run/bias_tee_characterization_stage2_No1/`, `..._No3/`, `..._stage3_No1/`, `..._No3/` | sources stored in the bias tee stage-2 and stage-3 files (commit `2a50ba37`). All four use the same `bias_tee_utils.py` and `Lab_control.py`; `bias_tee_characterization.py` differs only in `SAVE_FOLDER` and `STAGES_TO_RUN` | never |
| `as_run/esa_comparison/`, `as_run/chain_correction/` | sources stored in the ESA comparison / chain correction files | never |
| `review_rin_measurement/` | copy of `as_run/rin_measurement/` for your comments | **yes: comments and docstrings only** |
| `review_bias_tee/` | copy of the bias tee sources that ran (`bias_tee_utils.py` 291b11, `bias_tee_characterization.py`) for your comments | **comments only** |
| `review_esa_comparison/`, `review_chain_correction/` | copies of `as_run/esa_comparison/`, `as_run/chain_correction/` for your comments | **comments only** |
| `repo_a238022/` | `absolute_response_test.py` and `rin_comparison_test.py` from the lab repository (commit a238022): the response files store no source, see Part C | never |
| `review_absolute_response/` | copy of `repo_a238022/` for your comments | **comments only** |
| `review_logs/` | one log per reviewed section: verdicts, ticked checks, your notes | written from the review page |
| `SHA256SUMS.txt` | checksum of every as-run file and the h5 it was taken from | never |
| `check_only_comments_changed.py` | proves a reviewed copy is the same program as the as-run copy | - |

Check after every session:

    py -3 check_only_comments_changed.py as_run/rin_measurement review_rin_measurement

It compares the Python syntax trees with docstrings removed (comments never reach the tree). `same code` for
every file = only comments and docstrings changed.

For the other folders: `as_run/bias_tee_characterization_stage2_No3 review_bias_tee`, `as_run/esa_comparison review_esa_comparison`,
`as_run/chain_correction review_chain_correction`, `repo_a238022 review_absolute_response`.

## Review page

All sections are on the interactive review page "RIN Code Review" (claude.ai artifact, private): code block by block with
an explanation, a tick-list of checks, your verdict and notes, Ask Claude, a code-unchanged check, and Back / Next between
sections. Your notes are saved with the page; ask Claude in the chat to write a finished section into this folder (notes as
`# REVIEW (name, date)` comments in the review copy, a log in `review_logs/`, the sign-off row below).

## Part C provenance (absolute response test)

The response files store no source. The settings stored in the PDA05CF2 file (2026-11-05_17-05-41) match
`repo_a238022/absolute_response_test.py` exactly. The PDA10D2 file (2026-11-03_12-48-29), which corrects every PDA10D2 RIN
spectrum, was made with an older uncommitted version: it lacks 5 settings of the committed ones (DC_MISMATCH_MAX,
DC_TONE_RETRIES, HARD_DETECTOR_FRACTION, START_STABLE_MAX_S, START_STABLE_PCT). Independent check: recompute that table
from the raw ESA spans in its `_absolute.h5` with the reviewed `analyse_all`.

## How one session works

1. **Walk-through:** what the section does, what goes in and out, each instrument command against the manual,
   what could go wrong.
2. **Read and annotate:** in `review_rin_measurement/`, delete the existing comments and docstrings of that section
   and write your own. Anything you would change in the code: write it as a `# REVIEW:` comment, do not change the
   code (the data were taken with it as it is).
3. **Independent check:** the test listed for the section (below), so the review rests on more than reading.
4. **Check and sign off:** run `check_only_comments_changed.py`, fill in the row in the sign-off table, commit.

## Sections (line numbers in `as_run/rin_measurement/`)

### Part A: RIN measurement

| # | Section | File: lines | Independent check |
| --- | --- | --- | --- |
| A1 | Instrument drivers actually used: `ESA_RS_FSW50` (connect, coupling, screenshot, close), `ESA_RS_FSV30`, `DC_KEITHLEY_2450`, `PM100USB`, `datetimestring` | Lab_control.py: 1559-1731, 1734-1855, 1376-1555, 687-756, 52-58 | every SCPI command against the R&S FSW / FSV and Keithley 2450 manuals; the settings read back in each h5 (`esa_settings`, `keithley_settings`) match what was sent |
| A2 | Instrument layer: ESA setup / configure / acquire / overload, Keithley 2401 over RS-232, high-Z voltmeter logic, power meter | rin_utils.py: 220-232, 246-428 (incl. the Keithley SCPI table `DC_METERS`), 435-670, 677-743 | Keithley 2450 and 2401 read the same known DC source within their specs; trace length = points set |
| A3 | Settings and how the chains are built | rin_measurement.py: 1-251, 254-389; rin_measurement_parallel.py: 1-168; rin_utils.py: 75-186; bias_tee_utils.py: 63-67 | compare `config_json` of a few h5 files with what you intended |
| A4 | Measurement sequence: segments, lockstep sweeps, Keithley before/after, background, one run | rin_utils.py: 1118-1152, 1159-1181, 1227-1576 (core: `measure` 1402-1504), 2634-2709; rin_measurement_parallel.py: 240-298 | timestamps and `busy_s` / `duration_s` in the h5 agree with lockstep; `averages = 20` in every segment |
| A5 | Calibration loading: bias tee AC loss and DC ratio, detector V/W, response table | rin_utils.py: 750-1115 | recompute the stored `ac_path_loss_dB` from the stage-2 file and the response csv |
| A6 | RIN computation and binning; chain ratio | rin_utils.py: 1583-1711; rin_measurement_parallel.py: 175-208 | `read_rin_h5.py` reproduces the stored RIN to < 0.005 dB (done for 4 channels) |
| A7 | Saving: h5 layout, csv, provenance, embedded sources, console log | rin_utils.py: 2376-2382, 2468-2532, 2535-2627; bias_tee_utils.py: 272-300, 1721-1810 | open an h5 and check each stored value against the console log |
| A8 | Parallel script: chains from `CHAINS`, settings that override `rin_measurement.py`, the chain-to-chain ratio | rin_measurement_parallel.py: all (1-302) | the `ratio` group of an h5 = difference of the two stored binned RINs |

Not reviewed line by line, and why (say so in the paper's code statement if needed):
- HighFinesse comparison (rin_utils.py 1785-2306): switched off at 2095 nm (`COMPARE_HIGHFINESSE = False`).
- Plots (2148-2465 and `_style_axes` etc.): do not change stored data.
- Prompts, tkinter windows, session file (189-217, 1184-1224): no run continued a kept session (audit), prompts are logged in `log/prompts`.
- All other instrument classes in Lab_control.py: not used by these scripts. `TLPM.py` is Thorlabs' own driver.

### Part B: bias tee characterization (feeds `ac_path_loss_dB` and the DC ratio)

The receiver of all four runs used for the RIN was the Siglent SDS2352X-E scope (MEASUREMENT = 'scope', D50 input, flat-top
FFT of the records), not the FSW50; B1 therefore includes the scope and SDG drivers in Lab_control.py.

| # | Section | File: lines (stage-3 copy; check against the stage-2 copy) |
| --- | --- | --- |
| B1 | Instrument handling (AFG, scope, ESA, Keithley) | bias_tee_utils.py: `Setup` class |
| B2 | Stage 1 (references) and stage 2 (through the tee + EF500) | bias_tee_utils.py: `stage1`, `stage2`, `write_stage_h5`, `load_stage_result` |
| B3 | Stage 3 (DC reading through the tee vs direct) | bias_tee_utils.py: `_dc_pass`, `stage3`, `dc_table`, `write_dc_h5` |
| B4 | The script that runs it | bias_tee_characterization.py |

Note for B1: the FSW50 driver's `SetSpectrumParameters` / `ReadPeakPower` (Lab_control.py 1606-1673) are used here, not in the RIN runs.

### Part C: absolute AM response test (feeds the PDA10D2 / PDA05CF2 response tables)

`repo_a238022/absolute_response_test.py` and the helpers it uses from `rin_comparison_test.py` (provenance above). Point to check: it removed the bias tee loss **at the detector DC level**
(`ac_path_loss_by_level`), while the RIN code uses the **mean over the DC levels** (`ac_path_loss`). Below about
1 kHz these differ.

### Part D: ESA swap test (SDG sweep) and the corrections built from it - required

| # | Section | File |
| --- | --- | --- |
| D1 | SDG tones and noise into both ESAs, normal and swapped pass (incl. the two-channel run) | as_run/esa_comparison/esa_comparison.py |
| D2 | FSV30 - FSW50 noise correction from those runs | as_run/esa_comparison/esa_comparison_correction.py |
| D3 | Chain correction from the laser 50/50 runs (only if used) | as_run/chain_correction/chain_correction.py |

The SDG drivers (`AFG_Siglent` in Lab_control.py: 903-1030) belong to D1.

## Open points found so far

- [x] `SWE:TYPE AUTO`: the sweep mode each ESA chooses is set by its own AUTO rule (FSV30 / FSW manuals). It is the same in the SDG swap test as in the RIN runs, so the ESA swap correction contains it, provided the correction is used only with the same segments (start, stop, RBW, VBW, points), reference level and attenuation.
- [ ] `noise_bw_factor = 1.065` assumed for both ESAs; confirm for the RBW filters and modes used.
- [ ] Bias tee calibration chosen as the *newest* file in its folder at run time (rin_utils.py 912-924); the files used are recorded in each h5.
- [ ] Response table vs RIN code: level-dependent vs mean bias tee loss (Part C).
- [ ] Output resistance of VIGO and PDA10D2 (the ((50 + R) / 50)^2 factor). For a detector with a response table (PDA10D2,
  PDA05CF2) an error in R_out and in noise_bw_factor cancels on the FSW50 chain, because the response test used the same
  conversion; it does not cancel for the VIGO / PDA10A2 (no table) or on the FSV30 chain.
- [ ] Bias tee AC loss from scope tone powers: if reference and tee sweep used different V/div, the scope's gain accuracy
  between ranges enters the loss (check the stored vdiv per point, mainly below 1 kHz).
- [ ] ESA correction file: a bin where one pass is below the 10 dB criterion keeps that single pass (np.nanmean), i.e. its
  path difference.
- [x] Stored sources are read when the file is written: within each session of the 29 audited files the stored sources are
  identical (no edits during a series).

## Sign-off

| Section | Reviewer | Date | Comments rewritten | Independent check done | Findings |
| --- | --- | --- | --- | --- | --- |
| A1: ESA_RS_FSW50 | Jeppe Surrow | 2026-11-20 | yes: notes added as `# REVIEW` comments; `check_only_comments_changed.py` passes | `*IDN?` and `INP:COUP? = DC` read back in the h5 | reference level offset 0 dB (screenshot); open: ReadPeakPower max-of-sweeps, answered in B1. Log: `review_logs/A1-FSW50.md` |
| A1: FSV30, 2450, PM100USB, datetimestring | | | | | |
| A2 | | | | | |
| A3 | | | | | |
| A4 | | | | | |
| A5 | | | | | |
| A6 | | | | | |
| A7 | | | | | |
| A8 | | | | | |
| B1-B4 | | | | | |
| C | | | | | |
| D1-D3 | | | | | |
