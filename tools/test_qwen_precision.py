#!/usr/bin/env python3
"""Self-test for tools/qwen_precision.py pure functions.

fp16 round trip, the t6021 accumulator grid (2^-16 multiples below 2^-6,
ties away from zero, plain fp16 above), the ROUND rounding-policy table
including the grid's "y const" carve-out, rel, poisson_binomial vs an
independent recurrence, and load_dump/read on a staged dump.
"""
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("qwen_precision", REPO / "tools/qwen_precision.py")
qp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qp)

f16 = np.float16
GRID = qp.GRID
GRID_TOP = qp.GRID_TOP


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)
            print("FAIL", name)
        else:
            print("ok  ", name)

    check("fp16 round trip", np.array_equal(qp.fp16([0.1, -2.5]), np.array([0.1, -2.5]).astype(f16).astype(np.float64)))

    # grid: exact multiple, tie away, above top falls back to fp16
    check("grid exact multiple", qp.t6021_grid(np.array([4 * GRID]))[0] == 4 * GRID)
    check("grid rounds to nearest", qp.t6021_grid(np.array([4.3 * GRID]))[0] == 4 * GRID)
    tie = 4.5 * GRID
    check("grid tie away from zero +", qp.t6021_grid(np.array([tie]))[0] == 5 * GRID)
    check("grid tie away from zero -", qp.t6021_grid(np.array([-tie]))[0] == -5 * GRID)
    check("grid boundary just below top", qp.t6021_grid(np.array([GRID_TOP - GRID]))[0] ==
          np.sign(GRID_TOP - GRID) * np.floor(np.abs(GRID_TOP - GRID) / GRID + 0.5) * GRID)
    check("above top is fp16", qp.t6021_grid(np.array([GRID_TOP * 2]))[0] == np.float64(np.float16(GRID_TOP * 2)))
    check("grid at 0 stays 0", qp.t6021_grid(np.array([0.0]))[0] == 0.0)

    check("ROUND none is None", qp.ROUND["none"] is None)
    check("ROUND fp16", qp.ROUND["fp16"]("matmul", 0.6, {}) == np.float64(np.float16(0.6)))
    # fp16-grid-bmm applies the grid only to matmul with no 'y' const
    v = 4.3 * GRID
    check("grid-bmm on matmul no-y", qp.ROUND["fp16-grid-bmm"]("matmul", np.array([v]), {})[0] == 4 * GRID)
    check("grid-bmm skips matmul with y", qp.ROUND["fp16-grid-bmm"]("matmul", np.array([v]), {"y": 1})[0] ==
          np.float64(np.float16(v)))
    check("grid-bmm skips non-matmul", qp.ROUND["fp16-grid-bmm"]("add", np.array([v]), {})[0] ==
          np.float64(np.float16(v)))
    check("grid-matmul hits every matmul", qp.ROUND["fp16-grid-matmul"]("matmul", np.array([v]), {"y": 1})[0] == 4 * GRID)
    check("grid-matmul skips non-matmul", qp.ROUND["fp16-grid-matmul"]("add", np.array([v]), {})[0] ==
          np.float64(np.float16(v)))

    check("rel identical = 0", qp.rel([1, 2], [1, 2]) == 0.0)
    check("rel value", abs(qp.rel([1, 2], [1, 3]) - 1.0 / np.linalg.norm([1, 3])) < 1e-12)

    # poisson_binomial vs independent recurrence
    ps = [0.1, 0.5, 0.9, 0.2]
    dist = qp.poisson_binomial(ps)
    brute = np.zeros(len(ps) + 1); brute[0] = 1.0
    for p in ps:
        nxt = np.zeros(len(brute))
        for k in range(len(brute)):
            nxt[k] += brute[k] * (1 - p)
            if k + 1 < len(nxt):
                nxt[k + 1] += brute[k] * p
        brute = nxt
    check("poisson_binomial distribution", np.allclose(dist, brute))
    check("poisson_binomial sums to 1", abs(dist.sum() - 1.0) < 1e-12)
    check("poisson_binomial empty", qp.poisson_binomial([]).tolist() == [1.0])

    with tempfile.TemporaryDirectory() as tmp:
        idx = {"executions": [
            {"step": 0, "program": 0, "file": "a.f16", "inputs": [], "outputs": []},
            {"step": 2, "program": 1, "file": "b.f16", "inputs": [], "outputs": []}]}
        Path(tmp, "index.json").write_text(json.dumps(idx))
        np.arange(8, dtype=f16).tofile(Path(tmp, "a.f16"))
        np.full(4, -1.5, dtype=f16).tofile(Path(tmp, "b.f16"))
        dump = qp.load_dump(tmp)
        check("load_dump keys", set(dump) == {(0, 0), (2, 1)})
        check("read returns float64", qp.read(tmp, dump[0, 0]).dtype == np.float64)
        check("read values", np.array_equal(qp.read(tmp, dump[2, 1]), np.full(4, -1.5)))

    if fails:
        print(f"{len(fails)} FAILURES")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
