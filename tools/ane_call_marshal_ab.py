#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""ABBA x3 host benchmark for the batched CALL-payload marshal.

Arm A (base): the origin/main ResidentSession.call marshal -- per input
port a fresh np.zeros surface, a ctypes pack, a .tobytes() copy and a
b"".join across ports (a zeroed alloc + three copies per port per call).
Arm B (new): the worktree _payload -- one persistent bytearray, each port
packed straight into its memoryview slice (zero copies past the C pack).

The statistic is median wall to build the CALL payload for a realistic
three-input program (text-in ~128KB, a wide state ~1MB, a small cond).
Runs interleave A B B A | B A A B | A B B A (12 runs). Parity gate: the
payload bytes of both arms must be identical, or the bench refuses to
report a speedup. Host-only: no ane-session, no device.

Usage: ane_call_marshal_ab.py [--laps N]
"""
import argparse
import statistics
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import qwen_prog_run as qpr

# Realistic ports: (name, shape, strides, tile_bytes). Strides satisfy
# check_strides; all shapes are n=1 so the ctypes fast path applies.
PORTS = [
    ("t0", {"shape": [1, 8, 64, 128], "strides": [262144, 32768, 256, 2],
            "tile_bytes": 1 << 20}),
    ("t1", {"shape": [1, 1, 64, 128], "strides": [32768, 32768, 256, 2],
            "tile_bytes": 1 << 17}),
    ("t2", {"shape": [1, 1, 8, 375], "strides": [6144, 6144, 768, 2],
            "tile_bytes": 8192}),
]


def arm_a(ins, arrays):
    """The origin/main marshal, verbatim."""
    return b"".join(
        qpr.pack_surface(arrays[n].reshape(p["shape"]), p["strides"],
                         p["tile_bytes"]).tobytes() for n, p in ins)


def make_session():
    s = qpr.ResidentSession.__new__(qpr.ResidentSession)
    s._plans = {}
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--laps", type=int, default=12)
    args = ap.parse_args()
    if qpr._fast_pack() is None:
        print("SKIP: surface_pack .so unavailable (needs cc)", file=sys.stderr)
        return 0
    ins = [(n, dict(p, direction="input")) for n, p in PORTS]
    rng = np.random.default_rng(1)
    arrays = {n: rng.uniform(-1, 1, int(np.prod(p["shape"]))).astype(np.float16)
              .reshape(p["shape"]) for n, p in PORTS}
    seq = list(("ABBA" + "BAAB" + "ABBA")[:args.laps])
    times = {"A": [], "B": []}
    for who in seq:
        sess = make_session()
        sess._payload("prog", ins, arrays)  # warm the plan cache once
        t0 = time.perf_counter()
        out = sess._payload("prog", ins, arrays) if who == "B" else arm_a(ins, arrays)
        times[who].append(time.perf_counter() - t0)
    assert bytes(sess._payload("prog", ins, arrays)) == arm_a(ins, arrays), \
        "payload bytes differ between arms"
    ma, mb = statistics.median(times["A"]), statistics.median(times["B"])
    print(f"ports={len(ins)} payload={sum(p['tile_bytes'] for _, p in ins)} B "
          f"laps={args.laps}")
    print(f"A per-port join      median {ma * 1e3:.3f} ms")
    print(f"B one-buffer slices  median {mb * 1e3:.3f} ms")
    print(f"speedup {ma / mb:.2f}x")
    return 0


if __name__ == "__main__":
    sys.exit(main())
