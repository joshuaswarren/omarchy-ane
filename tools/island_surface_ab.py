#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""ABBA x3 host benchmark for the vectorized island surface packing.

Arm A (base): the per-row Python loops from origin/main -- one slice
assignment per (n, c, h) row for pack, unpack, pad-check and the
driver's valid-mask / dev_full decode.
Arm B (new): the worktree island_ref.py -- one reshape + strided slice
per surface via _pack_rows / _unpack_rows.

The statistic is median wall per full pack+unpack+pad-check round on a
lane-realistic island surface set (N*C*H ~ 3000 rows, W=128, row_bytes=256).
Runs interleave A B B A | B A A B | A B B A (12 runs). Parity gate:
arm A's packed bytes and unpacked lanes must be identical to arm B's on
every shape, and the pad-check verdicts must agree, or the bench refuses
to report a speedup.

Usage: island_surface_ab.py [--laps N]
"""
import argparse
import statistics
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import island_ref as ir

# (N, C, H, W, row_bytes) -- shapes swept by the real islands: deep layers
# (8x375 rows of 128 lanes, 256B rows), a narrow channel (375 wide, 768B),
# and a small many-batch case.
SHAPES = [
    (1, 8, 375, 128, 256),
    (1, 1, 64, 375, 768),
    (2, 4, 64, 96, 256),
]


def arm_a(n_rows, width, W):
    """The origin/main per-row loops: pack, unpack, pad-check."""
    rng = np.random.default_rng(7)
    src = rng.uniform(-1.0, 1.0, n_rows * W).astype(np.float16).reshape(n_rows, W)
    alloc = n_rows * width + 512
    arr = np.zeros(alloc, dtype=np.float16)
    for r in range(n_rows):
        base = r * width
        arr[base:base + W] = src[r]
    out = np.zeros((n_rows, W), dtype=np.float16)
    for r in range(n_rows):
        out[r] = arr[r * width:r * width + W]
    pad_ok = True
    for r in range(n_rows):
        pads = arr[r * width + W:r * width + width]
        if pads.size and (pads != 0).any():
            pad_ok = False
            break
    return arr, out, pad_ok


def arm_b(n_rows, width, W):
    """The vectorized helpers."""
    rng = np.random.default_rng(7)
    src = rng.uniform(-1.0, 1.0, n_rows * W).astype(np.float16).reshape(n_rows, W)
    alloc = n_rows * width + 512
    arr = ir._pack_rows(src, alloc, width, np.float16)
    out = ir._unpack_rows(arr, n_rows, width, W)
    span = n_rows * width
    rows = arr[:span]
    pads = rows.reshape(n_rows, width)[:, W:]
    pad_ok = not bool((pads != 0).any())
    return arr, out, pad_ok


def timed(arm, n_rows, width, W):
    t0 = time.perf_counter()
    res = arm(n_rows, width, W)
    return time.perf_counter() - t0, res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--laps", type=int, default=12)
    args = ap.parse_args()
    seq = list(("ABBA" + "BAAB" + "ABBA")[:args.laps])
    times = {"A": [], "B": []}
    for (n, c, h, w, rb) in SHAPES:
        n_rows = n * c * h
        width = rb // 2
        # parity gate first
        _, a_out, a_pad = arm_a(n_rows, width, w)
        _, b_out, b_pad = arm_b(n_rows, width, w)
        a_arr, b_arr = arm_a(n_rows, width, w)[0], arm_b(n_rows, width, w)[0]
        assert np.array_equal(a_arr.view(np.uint8), b_arr.view(np.uint8)), "pack bytes differ"
        assert np.array_equal(a_out, b_out), "unpacked lanes differ"
        assert a_pad == b_pad, "pad verdicts differ"
        for who in seq:
            dt, _ = timed(arm_a if who == "A" else arm_b, n_rows, width, w)
            times[who].append(dt)
    ma = statistics.median(times["A"])
    mb = statistics.median(times["B"])
    print(f"shapes={len(SHAPES)} laps_per_shape={args.laps}")
    print(f"A scalar   median {ma * 1e3:.2f} ms")
    print(f"B vectorized median {mb * 1e3:.2f} ms")
    print(f"speedup {ma / mb:.1f}x")
    return 0


if __name__ == "__main__":
    sys.exit(main())
