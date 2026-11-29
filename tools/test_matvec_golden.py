#!/usr/bin/env python3
"""Self-test for tools/matvec_golden.py — the y = x @ W convention.

gen_x determinism + sequential-RNG streams, load_weight K x N reshape,
golden/check_output tolerance, orientation_delta's exact signature,
and transposed_view's wrong-convention reshape. Host-run (numpy only).
"""
import importlib.util
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "mg", REPO / "tools/matvec_golden.py")
mg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mg)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    # gen_x: deterministic, right shape, fp16, centered range
    x1, x2 = mg.gen_x(8, seed=7), mg.gen_x(8, seed=7)
    check("gen_x deterministic", np.array_equal(x1, x2))
    check("gen_x shape/dtype", x1.shape == (8, mg.K) and
          x1.dtype == np.float16)
    check("gen_x range", x1.min() >= -0.5 and x1.max() <= 0.5)

    # gen_x_stream: one sequential rng -> the r8 prefix differs from a
    # fresh gen_x(8) with the same seed (stream consumed arm order)
    seq = list(mg.gen_x_stream((8, 16)))
    check("stream rows", [r for r, _ in seq] == [8, 16])
    check("stream shapes", seq[0][1].shape == (8, mg.K) and
          seq[1][1].shape == (16, mg.K))
    check("stream arm0 = fresh gen_x", np.array_equal(
        seq[0][1], mg.gen_x(8)))
    check("stream arm1 differs", not np.array_equal(
        seq[1][1][:8], mg.gen_x(16)[:8]))

    # load_weight: K x N fp16 -> fp32
    with tempfile.NamedTemporaryFile(suffix=".f16") as f:
        w16 = np.arange(8, dtype=np.float16).reshape(4, 2) * 0.5
        w16.tofile(f.name)
        w = mg.load_weight(f.name, k=4, n=2)
    check("weight shape/dtype", w.shape == (4, 2) and
          w.dtype == np.float32)
    check("weight values", np.allclose(w, w16.astype(np.float32)))

    # golden + check_output
    x = np.array([[1.0, 0.5]], dtype=np.float16)
    w = np.array([[1.0, 2.0], [4.0, 8.0]], dtype=np.float32)
    check("golden", np.allclose(mg.golden(x, w), [[3.0, 6.0]]))
    m, ok = mg.check_output(np.array([[3.01, 6.0]], dtype=np.float16),
                            x, w)
    check("check pass", ok and m < mg.TOL)
    m, ok = mg.check_output(np.array([[5.0, 6.0]], dtype=np.float16),
                            x, w)
    check("check fail", not ok and abs(m - 2.0) < 1e-3)

    # orientation_delta: zero on a symmetric weight, positive otherwise
    ws = np.array([[1.0, 2.0], [2.0, 4.0]], dtype=np.float32)
    check("delta symmetric", mg.orientation_delta(x, ws) == 0.0)
    check("delta general", mg.orientation_delta(x, w) > 0.0)

    # transposed_view: (rows x n) flat -> n x rows -> transposed
    y = np.arange(12, dtype=np.float32).reshape(3, 4)
    tv = mg.transposed_view(y, 3, n=4)
    check("transposed_view shape", tv.shape == (3, 4))
    check("transposed_view != direct", not np.array_equal(tv, y))
    flat = y.astype(np.float32).tobytes()
    check("transposed_view is flip", np.array_equal(
        tv, np.frombuffer(flat, np.float32)[:12].reshape(4, 3).T))

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
