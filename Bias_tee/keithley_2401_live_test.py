#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Live test of the Keithley 2401 (RS-232) as DC monitor, with exactly the code the absolute response test uses
(rin_utils.Keithley2401 / DcMonitor). Run with  py -3 keithley_2401_live_test.py  and send Claude the printout.

Before you start: the 2401 is NOT connected to any bias tee. As test source on its FRONT HI / LO terminals (when
asked) use a banana short HI-LO (reads ~0 V) or a 1.5 V battery (reads its voltage). The 2401 sources 0 A, so
neither is loaded. Safe to run while bias_tee_characterization.py runs (that one uses the 2450, not the 2401).
At the end the 2401 is left as a 0 A / high-Z voltmeter with its output on, as the RIN scripts leave it.
"""

import time
import types

import rin_utils as rin

# =============================================================================
# Settings
# =============================================================================
PORT = 'COM11'     # e.g. 'COM3'; '' = ask (lists the serial ports VISA sees)
BAUD = 57600       # as set on the 2401 (MENU -> COMMUNICATION -> RS-232); the other rates are tried as well
N_READ = 5
NPLC = 1


# =============================================================================
def errors(instr):
    """All entries of the 2401's error queue (empties it)."""
    out = []
    for _ in range(20):
        e = instr.query(':SYST:ERR?').strip()
        if e.lstrip('+-').startswith('0'):
            break
        out.append(e)
    return out


def show(title, d):
    print(title)
    for k, v in d.items():
        print('    %-24s %s' % (k, v))


def main():
    cfg = types.SimpleNamespace(KEITHLEY_VLIM_V=20, KEITHLEY_NPLC=NPLC, KEITHLEY_NREAD=N_READ,
                                KEITHLEY_STORE_POWER_ON=False, DC_PORT_SERIES_R_OHM=0.0, INDUCTOR_MAX_A=9e-3)
    spec = dict(rin.CHANNEL_DEFAULTS, name='2401test', keithley='2401', keithley_port=PORT, keithley_baud=BAUD)
    rin.bt.ask('Keithley 2401 live test.\n'
               '  The 2401 must NOT be connected to a bias tee. Nothing on its terminals for now.\n'
               '  Later, when the script says RECONNECT, put the test source on the FRONT HI / LO terminals instead:\n'
               '  a banana short HI-LO, or a 1.5 V battery.')

    print('\n1) Connect')
    t0 = time.time()
    dc = rin.DcMonitor(cfg, spec)
    k = dc.k
    print('    IDN          %s\n    port         %s\n    baud         %d\n    line ending  %r\n    connect time %.1f s'
          % (dc.idn, k.resource, k.baud, k.instr.write_termination, time.time() - t0))

    show('\n2) State as found', dc.snapshot())
    print('    error queue: %s' % (errors(dc.instr) or 'empty'))
    bad = dc.highz_problems()
    print('    high-Z problems: %s' % ('none' if not bad else '\n      - ' + '\n      - '.join(bad)))

    print('\n3) Prepare (reset only if the state above is not 0 A / high-Z; then the unplug / reconnect prompts)')
    dc.prepare()
    print('    reset done: %s' % dc.was_reset)
    print('    error queue after the setup: %s' % (errors(dc.instr) or 'empty'))
    show('\n4) State now', dc.snapshot())

    print('\n5) Readings (%d x, NPLC %g)' % (N_READ, NPLC))
    for i in range(N_READ):
        t = time.time()
        v = k.GetMeas()
        print('    %d: %+.6f V   (%.2f s per reading)' % (i + 1, v, time.time() - t))
    print('    error queue: %s' % (errors(dc.instr) or 'empty'))

    print('\n6) Second start: a new connection must find it high-Z and NOT reset')
    k.CloseConnection()
    spec.update(keithley_port=k.resource, keithley_baud=k.baud)      # no second port question
    dc2 = rin.DcMonitor(cfg, spec)
    bad = dc2.highz_problems()
    print('    high-Z problems: %s' % ('none' if not bad else bad))
    dc2.prepare()
    print('    reset done: %s   (must be False)' % dc2.was_reset)
    print('    reading: %+.6f V' % dc2.k.GetMeas())
    dc2.k.CloseConnection()
    print('\nDone. The 2401 is a 0 A / high-Z voltmeter with its output on. Send Claude everything above.')


if __name__ == '__main__':
    main()
