import numpy as np
import scipy.special as sp
import matplotlib.pyplot as plt



SNR_req = [10.5,17.2,23.1]  # SNR in dB required for FEC limit for QPSK, 16-QAM, and 64-QAM in dB, see Link_budget_SNR_limit_for_FEC.py

SNR_AWG = 35  # SNR in dB of the AWG (DACs), to be measured
SNR_driver = 28  # SNR in dB of the driver, based on other drivers, conservative, ask Exail

NF = 7  # Noise figure of the driver, to be measured
Gain = 30  # Gain of the driver, to be measured
Bandwidth_per_channel = 2e9  # Bandwidth of the system
Bandwidth = Bandwidth_per_channel * 2  # Total bandwidth of the system
thermal_noise = -174  # Noise floor of the system
driver_signal_power = 10*np.log10((0.25*5*np.sqrt(5)/3)**2 /50*1e3)  # Signal power in dBm, to be measured. 0.25*V_pi drive, RMS is sq(5)/3 into 50Ohm

Driver_additive_SNR = driver_signal_power - (thermal_noise + NF + Gain + 10*np.log10(Bandwidth_per_channel))  #NF 7, gain 30dB


Laser_RIN_SNR = -(-145)-10*np.log10(Bandwidth)  #integrated Laser RIN in dB, -145dBc/Hz, integrated over the bandwidth of the system

Bias_drift_SNR = 35 #dB guess

Opt_power_into_mod = 0  # Optical power in dBm at the input of the modulator
Opt_power_into_EDFA = -7  # Optical power in dBm at the input of the EDFA
NF_EDFA = 5.3 #NF of EDFA
EDFA_OSNR = Opt_power_into_EDFA - (-58) - NF_EDFA  # OSNR in dB at the output of the EDFA, -58dBm/0.1nm is the noise of an ideal EDFA in 0.1nm bandwidth

EDFA_SNR = EDFA_OSNR + 10*np.log10(12.5e9/Bandwidth) + 3 # 

def add_SNRs(*SNRs_dB):
    """Combine independent noise contributions: 1/SNR_tot = sum(1/SNR_i).

    Parameters:
    *SNRs_dB (float): Variable number of SNR values in dB.

    Returns:
    float: The combined SNR in dB.
    """

    inv = sum(10**(-s/10) for s in SNRs_dB) 

    return 10*np.log10(1/inv)

SNR_transmitter = add_SNRs(SNR_AWG, SNR_driver, Driver_additive_SNR, Laser_RIN_SNR, Bias_drift_SNR, EDFA_SNR)

stages = ['AWG', 'Driver noise', 'Driver + \n mod.\ndistortion', 'Bias', 'Laser RIN', 'EDFA']
vals   = [SNR_AWG, Driver_additive_SNR, SNR_driver, Bias_drift_SNR, Laser_RIN_SNR, EDFA_SNR]

inv_cum = np.cumsum([10**(-s/10) for s in vals])   # noise accumulates
SNR_cum = -10*np.log10(inv_cum)                     # SNR after each stage

plt.figure()
plt.plot(stages, SNR_cum, 'o-')
for fmt, s in zip(['QPSK', '16-QAM', '64-QAM'], SNR_req):
    plt.axhline(s, ls='--', color='gray')
    plt.text(len(stages)-1, s+0.3, fmt, ha='right')
plt.ylabel('Accumulated SNR (dB)'); plt.ylim(5, 40); plt.grid()
plt.show()
