#!/usr/bin/env python3
"""Self-test for tools/parakeet_encoder_islands.py — CPU paths.

cpu_matmul transpose flags, cpu_c_pv_noisy's three measured
accumulator bands (sub-2^-17 zero, mid-band 2^-16 grid, fp16 rounding),
make_router's baseline/cpv-noise-cpu/unknown variants, detokenize
piece joining, and wer's edit distance. Host-run (numpy only).
"""
import importlib.util
import sys
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "pei", REPO / "tools/parakeet_encoder_islands.py")
pei = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pei)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    # cpu_matmul
    x = np.array([[1.0, 2.0], [3.0, 4.0]])
    y = np.array([[5.0, 6.0], [7.0, 8.0]])
    check("matmul", np.allclose(pei.cpu_matmul(x, y, False, False),
                                x @ y))
    check("matmul tx", np.allclose(pei.cpu_matmul(x, y, True, False),
                                   x.T @ y))
    check("matmul ty", np.allclose(pei.cpu_matmul(x, y, False, True),
                                   x @ y.T))

    # cpu_c_pv_noisy bands (1x1 matmul -> dot = a*b)
    def noisy(v):
        return pei.cpu_c_pv_noisy(np.array([[v]]), np.array([[1.0]]),
                                  False, False)[0, 0]

    check("below 2^-17 -> 0", noisy(1e-6) == 0.0)
    # mid band: quantized to a 2^-16 grid
    v = 3.0e-4
    want = np.round(v / 2.0 ** -16) * 2.0 ** -16
    check("mid band grid", noisy(v) == want)
    check("grid boundary", noisy(2.0 ** -17) ==
          np.round(2.0 ** -17 / 2.0 ** -16) * 2.0 ** -16)
    # big: fp16 rounding of the fp32 result
    check("big fp16", noisy(0.1) ==
          np.float32(np.float16(0.1)))
    check("big exact", noisy(0.5) == 0.5)
    # negatives keep sign
    check("neg small", noisy(-1e-6) == 0.0)
    check("neg big", noisy(-0.5) == -0.5)

    # make_router: baseline
    r = pei.make_router("baseline", None)
    ops = {5: np.array([1.0, 2.0], np.float16),
           6: np.array([9.0, 8.0], np.float16),
           7: np.array([1, 0], np.uint8)}
    check("router select", np.array_equal(
        r(0, "b-select", ops), np.array([9.0, 2.0], np.float16)))
    ops_mm = {5: y, 6: x}
    check("router mm", np.allclose(r(0, "c-pv", ops_mm), x @ y))

    # cpv-noise-cpu routes only c-pv to the noisy model
    r = pei.make_router("cpv-noise-cpu", None)
    check("cpv noisy route",
          r(0, "c-pv", {5: np.array([[1e-6]]),
                        6: np.array([[1.0]])})[0, 0] == 0.0)
    check("cpv noisy other",
          np.allclose(r(0, "a-kt", ops_mm), x @ y))
    check("cpv noisy select", np.array_equal(
        r(0, "b-select", ops), np.array([9.0, 2.0], np.float16)))
    try:
        pei.make_router("nope", None)
        fails.append("unknown variant not refused")
    except ValueError:
        pass

    # detokenize: pieces joined, Metaspace -> space, specials skipped
    pieces = ["▁Hello", "▁world", "<unk>"]
    tok = (pieces, {2})
    check("detok", pei.detokenize([0, 1], tok) == "Hello world")
    check("detok special", pei.detokenize([0, 2, 1], tok) == "Hello world")
    check("detok oob", pei.detokenize([99], tok) == "")
    check("detok empty", pei.detokenize([], tok) == "")

    # wer
    check("wer equal", pei.wer("a b c", "a b c") == 0.0)
    check("wer sub", abs(pei.wer("a b c", "a x c") - 1 / 3) < 1e-9)
    check("wer del", abs(pei.wer("a b c", "a c") - 1 / 3) < 1e-9)
    check("wer ins", abs(pei.wer("a c", "a b c") - 0.5) < 1e-9)
    check("wer empty ref", pei.wer("", "x") == 1.0)
    check("wer both empty", pei.wer("", "") == 0.0)

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
