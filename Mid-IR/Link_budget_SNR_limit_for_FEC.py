import numpy as np
import scipy.special as sp
import matplotlib.pyplot as plt


#Bit error rate for M-QAM modulation

def Q(x):

    return sp.erfc(x / np.sqrt(2))/2



def BER_MQAM_approx(M, SNR):

    """
    Calculate the approximate bit error rate (BER) for M-QAM modulation given the modulation order M and the signal-to-noise ratio (SNR).

    Parameters:
    M (int): Modulation order (e.g., 4 for QPSK, 16 for 16-QAM, etc.)
    SNR (float): Signal-to-noise ratio (linear scale)

    Returns:
    float: The bit error rate (BER) for the given M-QAM modulation and SNR.
    """

    gamma_b_avg = SNR / np.log2(M) #Average SNR per bit. Log2(M) is the number of bits per symbol for M-QAM modulation

    return 4/np.log2(M) * Q(np.sqrt(3 * gamma_b_avg * np.log2(M) / (M - 1)) )


def BER_MQAM(M, SNR):

    """
    Calculate the bit error rate (BER) for M-QAM modulation given the modulation order M and the signal-to-noise ratio (SNR).

    Parameters:
    M (int): Modulation order (e.g., 4 for QPSK, 16 for 16-QAM, etc.)
    SNR (float): Signal-to-noise ratio (linear scale)

    Returns:
    float: The bit error rate (BER) for the given M-QAM modulation and SNR.
    """

    gamma_b_avg = SNR / np.log2(M) #Average SNR per bit. Log2(M) is the number of bits per symbol for M-QAM modulation

    return (1 - ( 1 - 2*(np.sqrt(M)-1) / np.sqrt(M) * Q(np.sqrt(3 * gamma_b_avg * np.log2(M) / (M - 1)) ) )**2)   / np.log2(M)







Constellation_points = [4, 16, 64]  # Modulation orders for QPSK, 16-QAM, and 64-QAM

SNR_dB= np.linspace(0,30, 1000)  # SNR values in dB

SNR = 10**(SNR_dB/10)  # Convert SNR from dB to linear scale

FEC_lim = 3.8e-3  # FEC limit for BER

BERs = []
BERs_approx = []
SNR_per_bit_list = []
SNR_per_bit_dB_list = []
BER_FEC_limits = []
SNR_FEC_limits = []

for M in Constellation_points:
    BER = BER_MQAM(M, SNR)
    BERs.append(BER)

    BER_approx = BER_MQAM_approx(M, SNR)
    BERs_approx.append(BER_approx)

    SNR_per_bit = SNR / np.log2(M)  # Average SNR per bit 
    SNR_per_bit_list.append(SNR_per_bit)

    SNR_per_bit_dB = 10 * np.log10(SNR_per_bit)  # Convert to dB scale
    SNR_per_bit_dB_list.append(SNR_per_bit_dB)

    BER_FEC_limit  = BER[FEC_lim <= BER][-1]  # Find the SNR value where BER crosses the FEC limit
    BER_FEC_limits.append(BER_FEC_limit)

    SNR_FEC_limit = SNR_dB[FEC_lim <= BER][-1]  # Find the corresponding SNR per bit in dB
    SNR_FEC_limits.append(SNR_FEC_limit)





plt.figure()
plt.xlabel('SNR per bit (dB)')
plt.ylabel('BER')

for i, M in enumerate(Constellation_points):
    if i ==0:
        plt.plot(SNR_per_bit_dB_list[i], BERs[i], label=f'QPSK')
        # plt.plot(SNR_per_bit_dB_list[i], BERs_approx[i], '--', label=f'QPSK (approx)')

    else:
        plt.plot(SNR_per_bit_dB_list[i], BERs[i], label=f'{M}-QAM')
        # plt.plot(SNR_per_bit_dB_list[i], BERs_approx[i], '--', label=f'{M}-QAM (approx)')
# plt.plot(SNR_per_bit_dB_list, BER_MQAM(4,SNR), label='QPSK')
# plt.plot(SNR_dB, BER_MQAM(16,SNR), label='16-QAM')
# plt.plot(SNR_dB, BER_MQAM(64,SNR), label='64-QAM')
plt.hlines(FEC_lim, xmin=0, xmax=25, color='k', linestyle='--', label='Target BER = 3.8 x 10^-3')
plt.yscale('log')
plt.legend()
plt.ylim(1e-5,1)
plt.xlim(0,25)
plt.grid()
plt.show()


margin_dB = 2.0   # implementation margin (assumed)

print(f"{'Format':<8}{'SNR at FEC (dB)':>17}{'+ margin (dB)':>15}")
for M, snr in zip(Constellation_points, SNR_FEC_limits):
    name = 'QPSK' if M == 4 else f'{M}-QAM'
    print(f"{name:<8}{snr:>17.1f}{snr + margin_dB:>15.1f}")


