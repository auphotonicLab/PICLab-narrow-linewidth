#!/usr/bin/env python3
"""
Audit of the parallel RIN data set: one row per *_rin_data.h5, read ONLY from what the instruments and the script
stored in the file (not from the hand-typed folder label), then compared with the label.

Run:   py -3 audit_rin_files.py "C:\\...\\Measurements\\RIN\\Parallel"
Output: rin_audit.csv next to this script + a printed list of problems.

What is checked per file
  * which detector (channel name), ESA (*IDN?), Keithley (*IDN?) and bias tee (calibration folder) each chain used
  * does the label put the same ESA / Keithley after the same detector?  (label = text you typed, h5 = what was connected)
  * ESA settings that differ between the chains (input attenuation, sweep type) - these do not cancel in a comparison
  * background: when it was taken, and whether it came from this session or an earlier one
  * the exact script version (sha256 of the stored source files, git commit, uncommitted changes yes/no)
Nothing is recalculated here; this only reads metadata.
"""

import csv
import glob
import os
import re
import sys

import h5py
import numpy as np

DETECTOR_TOKENS = ['PDA10D2', 'PDA05CF2', 'PD05CF2', 'PDA10A2', 'VIGO']     # PD05CF2 = typo for PDA05CF2 in some labels
ALIASES = {'PD05CF2': 'PDA05CF2'}


def text(x):
    """h5 attribute -> str."""
    if isinstance(x, bytes):
        return x.decode(errors='replace')
    return str(x)


def esa_model(idn):
    return 'FSW50' if 'FSW' in idn else 'FSV30' if 'FSV' in idn else idn


def keithley_model(idn):
    m = re.search(r'MODEL (\d{4})', idn)
    return m.group(1) if m else idn


def tee_name(path):
    m = re.search(r'bias_tee_no_(\d)', path)
    return 'No%s' % m.group(1) if m else (os.path.basename(path.rstrip('\\/')) or 'none')


def parse_label(label):
    """The label's own statement: [(detector, ESA, Keithley), ...] in the order they appear.
    The i-th detector is paired with the i-th 'ESA_xxx' and the i-th 'Keithley_xxxx' after it."""
    out = []
    pattern = r'(%s)|ESA_(FSW50|FSV30)|Keithley_(\d{4})' % '|'.join(DETECTOR_TOKENS)
    for m in re.finditer(pattern, label):
        det, esa, kei = m.groups()
        if det:
            out.append([ALIASES.get(det, det), None, None])
        elif out and esa and out[-1][1] is None:
            out[-1][1] = esa
        elif out and kei and out[-1][2] is None:
            out[-1][2] = kei
    return [tuple(x) for x in out]


def seg_attr(ch, which, key):
    """One attribute of every stored ESA segment ('laser' or 'background') -> list."""
    if which not in ch:
        return []
    return [ch[which][s]['esa_settings'].attrs.get(key, '') if key.endswith('?') else ch[which][s].attrs.get(key, '')
            for s in sorted(ch[which])]


def audit_file(path):
    rows, problems = [], []
    with h5py.File(path, 'r') as h:
        label = text(h.attrs.get('label', ''))
        stated = {d: (e, k) for d, e, k in parse_label(label)}
        env = h['environment'].attrs if 'environment' in h else {}
        scripts = {k: text(h['script'][k].attrs.get('sha256', ''))[:12] for k in h['script']} if 'script' in h else {}
        common = dict(
            file=os.path.relpath(path),
            label=label,
            laser_t_start=text(h.attrs.get('laser_t_start', '')),
            background_t_start=text(h.attrs.get('background_t_start', '')),
            background_source=text(h.attrs.get('background_source', '')),
            session_opened=text(h.attrs.get('session_opened', '')),
            session_continued=text(h.attrs.get('session_continued_from_earlier_start', '')),
            git_commit=text(env.get('git_commit', ''))[:10],
            git_dirty=text(env.get('git_dirty', '')),
            sha_rin_utils=scripts.get('rin_utils.py', ''),
            sha_rin_measurement=scripts.get('rin_measurement.py', ''),
            sha_parallel=scripts.get('rin_measurement_parallel.py', ''),
            harmonic_order=text(h['ratio'].attrs.get('harmonic_order', '')) if 'ratio' in h else '',
        )
        for name in h['channels']:
            ch = h['channels'][name]
            a = ch.attrs
            esa, kei = esa_model(text(a.get('esa_idn', ''))), keithley_model(text(a.get('keithley_idn', '')))
            att = sorted(set(text(x) for x in seg_attr(ch, 'laser', 'INP:ATT?')))
            swe = sorted(set(text(x) for x in seg_attr(ch, 'laser', 'SWE:TYPE?')))
            rbw = sorted(set(float(x) for x in seg_attr(ch, 'laser', 'rbw_hz')))
            ovl = [int(x) for x in seg_attr(ch, 'laser', 'overload') if str(x) not in ('', 'None')]
            vb, va = np.array(seg_attr(ch, 'laser', 'v_before'), float), np.array(seg_attr(ch, 'laser', 'v_after'), float)
            drift = float(np.max(np.abs(va - vb) / np.abs(0.5 * (va + vb)))) if len(vb) else np.nan
            row = dict(common, channel=name, pd_model=text(a.get('setting_pd_model', '')),
                       esa=esa, keithley=kei, bias_tee=tee_name(text(a.get('cal_bias_tee_source', ''))),
                       stage2=os.path.basename(text(a.get('cal_stage2_file', ''))),
                       stage3=os.path.basename(text(a.get('cal_stage3_file', ''))),
                       response_cal=os.path.basename(text(a.get('cal_response_file', ''))),
                       output_ohm=text(a.get('setting_pd_output_ohm', '')),
                       noise_bw_factor=text(a.get('setting_noise_bw_factor', '')),
                       esa_atten_dB='/'.join(att), sweep_type='/'.join(swe), rbw_Hz='/'.join('%g' % r for r in rbw),
                       v_dc=a.get('v_dc_mean', np.nan), v_dark=a.get('v_dark', np.nan),
                       max_dc_drift_frac=drift, overload_segments=sum(1 for o in ovl if o),
                       valid_fraction=a.get('valid_fraction', np.nan), rin_rms=a.get('rin_rms', np.nan),
                       label_esa=stated.get(name, (None, None))[0] or '', label_keithley=stated.get(name, (None, None))[1] or '')
            if name not in stated:
                problems.append('%s: channel %s is not named in the label' % (os.path.basename(path), name))
            else:
                if stated[name][0] and stated[name][0] != esa:
                    problems.append('%s: label says %s on ESA %s, the file says %s' % (path, name, stated[name][0], esa))
                if stated[name][1] and stated[name][1] != kei:
                    problems.append('%s: label says %s on Keithley %s, the file says %s' % (path, name, stated[name][1], kei))
            if row['overload_segments']:
                problems.append('%s: %s ESA overload in %d segment(s)' % (path, name, row['overload_segments']))
            rows.append(row)
        atts = {r['esa_atten_dB'] for r in rows}
        if len(atts) > 1:
            problems.append('%s: the chains ran with different ESA input attenuation (%s)' % (
                os.path.basename(path), ', '.join('%s %s dB' % (r['channel'], r['esa_atten_dB']) for r in rows)))
    return rows, problems


def main(root):
    files = sorted(glob.glob(os.path.join(root, '**', '*_rin_data.h5'), recursive=True))
    print('%d files under %s' % (len(files), root))
    rows, problems = [], []
    for f in files:
        try:
            r, p = audit_file(f)
            rows += r
            problems += p
        except Exception as e:
            problems.append('%s: could not be read (%s)' % (f, e))
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'rin_audit.csv')
    if rows:
        with open(out, 'w', newline='', encoding='utf-8') as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        print('written: %s (%d rows)' % (out, len(rows)))
    # same script version everywhere?
    for key in ('sha_rin_utils', 'sha_rin_measurement', 'sha_parallel', 'git_commit', 'git_dirty'):
        vals = sorted({r[key] for r in rows})
        print('%-20s %s' % (key, ', '.join(vals)))
    # attenuation never mentioned in labels: a summary per ESA
    for esa in sorted({r['esa'] for r in rows}):
        print('ESA %-6s input attenuation used: %s' % (esa, ', '.join(sorted({r['esa_atten_dB'] for r in rows if r['esa'] == esa}))))
    print('\n%d problem(s):' % len(problems))
    for p in dict.fromkeys(problems):               # unique, in order
        print('  - ' + p)


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else '.')
