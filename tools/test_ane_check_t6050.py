#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""omarchy-ane-check accepts the T6050 (M5 Pro/Max) ANE.

Regression for the live M5 Max audit finding: the check reported FAILED while
/dev/accel/accel0 was bound to ane_t6021, because t6050 was in neither the
ane_t6021 module map nor the supported-SoC list, and the firmware step refused
on a chip with no pinned firmware. Run from anywhere:

  python3 tools/test_ane_check_t6050.py
"""
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / 'packaging/omarchy-ane-check'


def fake(node=True):
    t = Path(tempfile.mkdtemp())
    dt = t / 'sys/firmware/devicetree/base'
    dt.mkdir(parents=True)
    (dt / 'compatible').write_bytes(b'apple,j716c\0apple,t6050\0')
    if node:
        ane = dt / 'ane@26bc04000'
        ane.mkdir()
        (ane / 'compatible').write_bytes(b'apple,t6050-ane\0')
        (ane / 'status').write_bytes(b'okay\0')
    return t


def run(root):
    return subprocess.run([str(CHECK), '--root', str(root)], capture_output=True, text=True)


# With an ANE node present: t6050 is a supported SoC (no UNTESTED refusal), the
# module map picks ane_t6021, and the missing firmware pin is a note not a FAIL.
p = run(fake())
out = p.stdout
assert 'UNTESTED SoC' not in out and 'no omarchy-ane driver supports' not in out, out
assert 'ane_t6021' in out, out
assert 'no pinned ANE firmware' in out and 'note' in out, out
assert 'FAIL' not in next(l for l in out.splitlines() if 'firmware' in l.lower()), out
# The t6050-ANE device-tree node is accepted.
assert 'ANE device-tree node' in out and 'no ANE node' not in out, out
# Without a node it still fails honestly on the node, not on the SoC.
p = run(fake(node=False))
out = p.stdout
assert 'UNTESTED SoC' not in out, out
assert 'no ANE node' in out and 't6050' not in out.split('no ANE node')[0].splitlines()[-1], out

print('omarchy-ane-check t6050: ok')
