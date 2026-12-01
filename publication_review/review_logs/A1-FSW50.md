# Review log: A1, ESA_RS_FSW50 (R&S FSW50 driver)

Reviewer: Jeppe Surrow. Reviewed on the interactive review page 2026-11-19 to 2026-11-20; written into the repo 2026-11-20.
Source: `as_run/rin_measurement/Lab_control.py` (sha256 95f2941631dae7934dce3af0cbf6a1500830a56913abf81f9a5a9e4b7a08303a), lines 1559-1731. The class is identical in the Lab_control.py used by the bias tee runs (1a79b0).
Reviewed copy: `review_rin_measurement/Lab_control.py`, the reviewer's notes added as `# REVIEW (J. Surrow, 2026-11-20)` comments. `check_only_comments_changed.py`: same code, only comments differ.

## Open points

- Block 3, reference level offset: resolved. The FSW50 screenshot of the 2026-11-15 12:41:54 run shows Ref Level -10.00 dBm with no Offset, transducer or preamplifier entry in the channel bar, so the offset is 0 dB (the reference level itself, -10 dBm, is set by the script and stored in the h5).
- Block 5 (ReadPeakPower, needs follow-up): whether taking the maximum of Nread sweeps is right for the tone-to-noise ratio of the bias tee runs. To be settled in B1.
- Not yet reviewed in A1: ESA_RS_FSV30, DC_KEITHLEY_2450, PM100USB, datetimestring.

| # | Block | As-run lines | Verdict | Checks |
| --- | --- | --- | --- | --- |
| 1 | Class line and VISA connection | 1559-1592 | Reviewed, agree | 4 of 4 |
| 2 | Stored default spectrum settings | 1593-1599 | Reviewed, agree | 2 of 2 |
| 3 | Commands sent at connection | 1600-1605 | Reviewed, agree | 7 of 8 (offset: resolved from screenshot) |
| 4 | SetSpectrumParameters, SetSpectrum, ReadSpectrum, ReadDisplay | 1606-1652 | Reviewed, agree | 2 of 2 |
| 5 | ReadPeakPower | 1653-1674 | Needs follow-up | 1 of 2 |
| 6 | ReadSpectrumPN | 1675-1691 | Reviewed, agree | 1 of 1 |
| 7 | SetCoupling and GetCoupling | 1692-1702 | Reviewed, agree | 4 of 4 |
| 8 | ContDisplay | 1703-1705 | Reviewed, agree | 1 of 1 |
| 9 | saveScreenshotToPC | 1706-1729 | Reviewed, agree | 3 of 3 |
| 10 | CloseConnection | 1730-1731 | Reviewed, agree | 1 of 1 |

## 1. Class line and VISA connection (lines 1559-1592)

Verdict: Reviewed, agree

- [x] 192.168.1.7 is the FSW50: the *IDN? stored in an h5 file (esa_settings group of the FSW50 channel) names the FSW and its serial number
- [x] The resource string format TCPIP0::<ip>::inst0::INSTR matches the FSW manual's remote-control chapter (LAN, VXI-11)
- [x] Sending *IDN? before setting the terminators is harmless (pyvisa ends the read on the instrument's END flag)
- [x] The 10 s timeout is overridden by rin_utils (see the excerpt); the RIN timeout is in the h5 config

Notes: timeout is 1800s, set by RIN_measurement. Transferred to RIN_utils by cfg. cfg is set by all the globals in the script that it is called in, mostly rin_measurements. Then it is passed to rin utils. Based on the channels and ESA selected, it will open the corresponding ESA class. This in turn connects to the ESA using lab_control.py

## 2. Stored default spectrum settings (lines 1593-1599)

Verdict: Reviewed, agree

- [x] Nothing in these lines writes to the instrument
- [x] The RIN code (rin_utils EsaFSW) does not use spanFreq / centerFreq / resolutionBW / videoBW / dataPointsInSweep / sweepCount

Notes: The mentioned settings in the lab_control ESA class is only used if calling SetSpectrum, which isn't done in the RIN utils.

## 3. Commands sent at connection (lines 1600-1605)

Verdict: Reviewed, agree

- [x] SYSTem:DISPlay:UPDate ON — display updates in remote mode, no effect on the trace data (FSW manual)
- [x] INITiate:CONTinuous OFF — single-sweep mode (FSW manual)
- [x] [SENSe:]BANDwidth[:RESolution]:AUTO OFF and [SENSe:]BANDwidth:VIDeo:AUTO OFF — RBW/VBW no longer follow the span (FSW manual)
- [ ] Reference level offset is 0 dB on the FSW50 (DISP:TRAC:Y:RLEV:OFFS? or channel bar on a saved screenshot)
- [x] No transducer factor active (CORR:TRAN:STAT? or 'TDF' on the screenshot)
- [x] Preamplifier off (INP:GAIN:STAT?)
- [x] Noise cancellation off ([SENSe:]POWer:NCORrection? — check the exact command name in the manual)
- [x] Input impedance 50 Ω (INP:IMP?)

Notes: Reference level is set to -10dBm on both ESAs (FSW50 + FSV30). The offset is 0 dB on the FSW50 and -10dB on the FSV30. [Written into the file as: input attenuation (auto) 0 dB on the FSW50, 10 dB on the FSV30; reference level offset 0 dB on both, as the screenshots show.]

## 4. SetSpectrumParameters, SetSpectrum, ReadSpectrum, ReadDisplay (lines 1606-1652)

Verdict: Reviewed, agree

- [x] A search of the as-run scripts finds no call to SetSpectrum, ReadSpectrum or ReadDisplay
- [x] SetSpectrumParameters only assigns attributes (nothing sent)

Notes: (none)

## 5. ReadPeakPower (lines 1653-1674)

Verdict: Needs follow-up

- [x] Units match the caller: centre and span in MHz, RBW and VBW in MHz (VBW sent ×1000 as kHz)
- [ ] The 'max of Nread sweeps' is appropriate for the tone-to-noise ratio in the bias tee runs (check in B1)

Notes: (none)

## 6. ReadSpectrumPN (lines 1675-1691)

Verdict: Reviewed, agree

- [x] Not called by any as-run script

Notes: (none)

## 7. SetCoupling and GetCoupling (lines 1692-1702)

Verdict: Reviewed, agree

- [x] INPut:COUPling AC|DC in the FSW manual
- [x] FSW50 data sheet: lowest usable frequency with AC coupling, and maximum DC voltage at the input with DC coupling
- [x] Every RIN h5 file stores INP:COUP? = DC for the FSW50 channel
- [x] The bias tee DC block is in place in every run (the DC-block question at session start)

Notes: DC: 2Hz-50GHz, AC: 10MHz - 50 GHz. 0V DC when DC coupled.

## 8. ContDisplay (lines 1703-1705)

Verdict: Reviewed, agree

- [x] Not called by any as-run script

Notes: (none)

## 9. saveScreenshotToPC (lines 1706-1729)

Verdict: Reviewed, agree

- [x] HCOPy:DEVice:LANGuage PNG, MMEMory:NAME, HCOPy[:IMMediate], MMEMory:DATA?, MMEMory:DELete:IMMediate in the FSW manual
- [x] None of these commands changes a measurement setting
- [x] rin_utils writes the h5 (line 2687) before the screenshot (line 2694)

Notes: (none)

## 10. CloseConnection (lines 1730-1731)

Verdict: Reviewed, agree

- [x] Called once per channel at the end of the run (excerpt)

Notes: (none)
