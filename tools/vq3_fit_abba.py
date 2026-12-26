#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""ABBA x3 host benchmark for the vq3 Lloyd-fit scatter.

Arm A (base): tools/vq3.py from origin/main -- every Lloyd iteration runs
np.add.at over the full (N,2) pair array twice (centroid numerators and
counts) for all `iters` rounds.
Arm B (new): the worktree tools/vq3.py -- fp64 numerator accumulation runs
np.bincount's weight path (the same sequential index-order sums it ran,
vectorized), counts come from a plain bincount, and the loop exits at the
first repeated assignment instead of running `iters` no-op rounds.

Both arms call pack() on the same matrices, which runs fit_codebook, and
time fit_codebook directly as well.

Bit-exactness: before any timing, a full untimed pass asserts (idx, lut,
scales) are np.array_equal across arms for every matrix. Only then do the
interleaved A B B A | B A A B | A B B A runs time.

Usage: vq3_fit_abba.py [--cout N] [--cin N] [--mats N] [--iters N] [--reps N]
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

import vq3  # noqa: E402


def load_base():
    """origin/main's tools/vq3.py as a separate module."""
    src = subprocess.check_output(
        ["git", "-C", str(REPO), "show", "origin/main:tools/vq3.py"])
    path = Path(tempfile.mkdtemp(prefix="vq3-base-")) / "vq3_base.py"
    path.write_bytes(src)
    spec = importlib.util.spec_from_file_location("vq3_base", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cout", type=int, default=1024)
    p.add_argument("--cin", type=int, default=2048)
    p.add_argument("--mats", type=int, default=3)
    p.add_argument("--iters", type=int, default=40)
    p.add_argument("--reps", type=int, default=3)
    a = p.parse_args()

    base = load_base()
    rng = np.random.default_rng(8827)
    mats = [(rng.standard_normal((a.cout, a.cin))
             * rng.uniform(0.2, 3.0, (a.cout, 1))).astype(np.float32)
            for _ in range(a.mats)]

    def fit(mod, w):
        return mod.fit_codebook(
            (w / mod.row_scales(w)[:, None])
            .reshape(a.cout // 2, 2, a.cin).transpose(0, 2, 1).reshape(-1, 2),
            iters=a.iters, seed=7)

    def pack(mod, w):
        return mod.pack(w, iters=a.iters, seed=7)

    # Untimed parity gate: fit and pack results identical across arms.
    for i, w in enumerate(mats):
        la, lb = fit(base, w), fit(vq3, w)
        if not np.array_equal(la, lb):
            raise SystemExit(f"PARITY FAIL lut mat {i}")
        pa, pb = pack(base, w), pack(vq3, w)
        for name, va, vb in zip(("idx", "lut", "scales"), pa, pb):
            if not np.array_equal(va, vb):
                raise SystemExit(f"PARITY FAIL {name} mat {i}")
    print(f"parity: {a.mats} mats x 2 arms identical (lut + full pack)",
          flush=True)

    def timed(mod):
        t0 = time.perf_counter()
        for w in mats:
            pack(mod, w)
        return (time.perf_counter() - t0) * 1000

    stamp = []
    for _ in range(a.reps):
        a_ms = timed(base)
        b_ms = timed(vq3)
        b2_ms = timed(vq3)
        a2_ms = timed(base)
        stamp.append((a_ms, b_ms, b2_ms, a2_ms))
        print(f"ABBA rep: A {a_ms:.0f}ms B {b_ms:.0f}ms "
              f"B {b2_ms:.0f}ms A {a2_ms:.0f}ms", flush=True)
    a_all = [s[0] + s[3] for s in stamp]
    b_all = [s[1] + s[2] for s in stamp]
    speedup = min(a_all) / min(b_all)
    print(f"VQ3-FIT-ABBA speedup(min/min) {speedup:.2f}x "
          f"(A {min(a_all):.0f}ms B {min(b_all):.0f}ms "
          f"for {a.mats} packs of {a.cout}x{a.cin})")


if __name__ == "__main__":
    main()
