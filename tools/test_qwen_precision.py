#!/usr/bin/env python3
"""Self-test for tools/qwen_precision.py — the rounding models.

fp16(), t6021_grid() (2^-16 grid below 2^-6, ties away from zero,
plain fp16 above), rel() relative norm, and the ROUND dispatch
table. Host-run.
"""
import importlib.util
import sys
from pathlib import Path

import numpy as np

spec = importlib.util.spec_from_file_location(
    "qp", Path(__file__).resolve().parent / "qwen_precision.py")
sys.path.insert(0, str(Path(__file__).resolve().parent))
qp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qp)

GRID, TOP = 2.0**-16, 2.0**-6


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    # fp16: quantizes to fp16 exactly
    for v in (0.1, -3.7, 1.0 / 3):
        got = qp.fp16(v)
        check(f"fp16 {v}", got == np.asarray(v, np.float16).astype(np.float64))

    # t6021_grid below the threshold: nearest multiple of GRID,
    # ties away from zero
    cases = (
        (0.0, 0.0),
        (GRID * 2.4, GRID * 2),
        (GRID * 2.5, GRID * 3),        # tie -> away from zero
        (-GRID * 2.5, -GRID * 3),
        (GRID * 0.4, 0.0),
        (TOP - GRID * 0.1, GRID * 1024),  # just below -> grid
    )
    for v, want in cases:
        got = qp.t6021_grid(v)
        check(f"grid {v} -> {want}", got == want)
    # at/above threshold it must be plain fp16, not grid
    big = TOP * 1.3
    check("grid above top", qp.t6021_grid(big) == qp.fp16(big))
    check("grid above not on grid",
          abs(qp.t6021_grid(big) - big) < GRID / 4 or
          qp.t6021_grid(big) % GRID != 0)

    # rel(): relative l2 norm
    a = np.array([1.0, 2.0, 3.0])
    b = np.array([1.1, 2.0, 3.0])
    check("rel", abs(qp.rel(a, b) -
                     (0.1 / np.linalg.norm(b))) < 1e-12)
    check("rel same", qp.rel(a, a) == 0.0)

    # ROUND dispatch
    check("none", qp.ROUND["none"] is None)
    v = np.array([GRID * 2.4, TOP * 1.3])
    # fp16 applies to everything
    check("fp16 any op",
          np.allclose(qp.ROUND["fp16"]("matmul", v, {}), qp.fp16(v)))
    # grid-bmm: matmul quantizes to grid unless "y" is a const
    g = qp.ROUND["fp16-grid-bmm"]
    check("grid-bmm matmul", g("matmul", v, {})[0] == GRID * 2)
    check("grid-bmm y-const",
          g("matmul", v, {"y": True})[0] == qp.fp16(v)[0])
    check("grid-bmm other op", g("add", v, {})[0] == qp.fp16(v)[0])
    # grid-matmul: any matmul gets the grid
    gm = qp.ROUND["fp16-grid-matmul"]
    check("grid-matmul", gm("matmul", v, {"y": True})[0] == GRID * 2)
    check("grid-matmul other", gm("add", v, {})[0] == qp.fp16(v)[0])

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
