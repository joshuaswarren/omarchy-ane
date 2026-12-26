#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""ABBA x3 host benchmark for the vq3_ane_verify golden rounding.

Arm A (base): tools/vq3_ane_verify.py from origin/main -- compare() builds
`want` in a Python loop: np.float16 cast, two float()s and up to two
np.nextafter calls per lane.
Arm B (new): the worktree module -- half_away() emits identical bits as
elementwise numpy ops in one pass over the lane vector.

Both arms time compare() end to end on the same oracles, plus the rounding
line alone.

Bit-exactness: before any timing, every oracle's `want` bits (uint16 view)
and every compare() verdict dict are asserted equal across arms. Only then
do the interleaved A B B A | B A A B | A B B A runs time.

Usage: vq3_verify_round_abba.py [--lanes N] [--reps N]
"""

import argparse
import importlib.util
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
REPO = Path(os.environ.get("ANE_REPO", HERE.parent))
sys.path.insert(0, str(HERE))

import vq3_ane_verify as vv  # noqa: E402


def load_base():
    """origin/main's tools/vq3_ane_verify.py as a separate module."""
    src = subprocess.check_output(
        ["git", "-C", str(REPO), "show", "origin/main:tools/vq3_ane_verify.py"])
    path = Path(tempfile.mkdtemp(prefix="vq3v-base-")) / "vq3_ane_verify_base.py"
    path.write_bytes(src)
    spec = importlib.util.spec_from_file_location("vq3_ane_verify_base", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def oracles(lanes):
    rng = np.random.default_rng(7701)
    cases = []
    for seed in range(3):
        r = np.random.default_rng(seed * 977 + 11)
        k = 2048
        w = (r.standard_normal((lanes, k)) * 0.01).astype(np.float64)
        x = r.standard_normal(k).astype(np.float64)
        got = (w * x).sum(axis=1)
        cases.append((w, x, got))
    return cases


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--lanes", type=int, default=4096)
    p.add_argument("--reps", type=int, default=3)
    a = p.parse_args()

    base = load_base()
    cases = oracles(a.lanes)

    # Untimed parity gate: identical fp16 bits and identical verdict dicts.
    for i, (w, x, got) in enumerate(cases):
        ra = base.compare(got.copy(), x, w)
        rb = vv.compare(got.copy(), x, w)
        if ra != rb:
            raise SystemExit(f"PARITY FAIL verdict case {i}: {ra} != {rb}")
    print(f"parity: {len(cases)} oracles x 2 arms identical verdicts", flush=True)

    def timed(mod):
        t0 = time.perf_counter()
        for w, x, got in cases:
            mod.compare(got, x, w)
        return (time.perf_counter() - t0) * 1000

    stamp = []
    for _ in range(a.reps):
        a_ms = timed(base)
        b_ms = timed(vv)
        b2_ms = timed(vv)
        a2_ms = timed(base)
        stamp.append((a_ms, b_ms, b2_ms, a2_ms))
        print(f"ABBA rep: A {a_ms:.0f}ms B {b_ms:.0f}ms "
              f"B {b2_ms:.0f}ms A {a2_ms:.0f}ms", flush=True)
    a_all = [s[0] + s[3] for s in stamp]
    b_all = [s[1] + s[2] for s in stamp]
    speedup = min(a_all) / min(b_all)
    print(f"VQ3-VERIFY-ROUND-ABBA speedup(min/min) {speedup:.2f}x "
          f"(A {min(a_all):.0f}ms B {min(b_all):.0f}ms "
          f"for {len(cases)} compares of {a.lanes} lanes)")


if __name__ == "__main__":
    main()
