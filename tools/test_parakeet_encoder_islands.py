#!/usr/bin/env python3
"""Self-test for tools/parakeet_encoder_islands.py pure functions.

No M2, no pinned components: cpu_matmul transpose flags, cpu_c_pv_noisy's
three-band accumulator emulation (zeroed |y|<2^-17, 2^-16-grid quantization
in [2^-17,2^-10), fp16 rounding above), the Levenshtein wer, the diff metric
dict, detokenize's Metaspace + special-id handling, and sha256_file.
"""
import hashlib
import importlib.util
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "parakeet_encoder_islands", REPO / "tools/parakeet_encoder_islands.py")
pi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pi)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)
            print("FAIL", name)
        else:
            print("ok  ", name)

    x = np.arange(12, dtype=np.float32).reshape(3, 4)
    y = np.arange(20, dtype=np.float32).reshape(4, 5)
    check("cpu_matmul plain", np.array_equal(pi.cpu_matmul(x, y, False, False), x @ y))
    xt = np.arange(12, dtype=np.float32).reshape(4, 3)
    check("cpu_matmul transpose_x", np.array_equal(pi.cpu_matmul(xt, y, True, False), xt.T @ y))
    yt = np.arange(20, dtype=np.float32).reshape(5, 4)
    check("cpu_matmul transpose_y", np.array_equal(pi.cpu_matmul(x, yt, False, True), x @ yt.T))
    check("cpu_matmul both", np.array_equal(pi.cpu_matmul(xt, yt, True, True), xt.T @ yt.T))

    # the accumulator bands of cpu_c_pv_noisy
    v = np.array([[1e-9, 3e-6, 0.25]])
    unit = np.eye(3, dtype=np.float32)
    out = pi.cpu_c_pv_noisy(v, unit, False, False)
    check("noisy |y|<2^-17 zeroed", out[0, 0] == 0.0)
    q = np.round(3e-6 / 2.0 ** -16) * 2.0 ** -16
    check("noisy mid band on 2^-16 grid", out[0, 1] == np.float32(q) and q != np.float32(3e-6))
    check("noisy >=2^-10 fp16-rounded", out[0, 2] == np.float32(np.float16(0.25)))
    edge = pi.cpu_c_pv_noisy(np.array([[2.0 ** -17, 0, 0]]), unit, False, False)
    check("boundary 2^-17 enters mid band", edge[0, 0] == np.round(2.0 ** -17 / 2.0 ** -16) * 2.0 ** -16)
    below = pi.cpu_c_pv_noisy(np.array([[np.nextafter(np.float32(2.0 ** -17), np.float32(0)), 0, 0]]), unit, False, False)
    check("below 2^-17 zeroed", below[0, 0] == 0.0)

    check("wer identical", pi.wer("the cat sat", "the cat sat") == 0.0)
    check("wer empty ref non-empty hyp", pi.wer("", "hello") == 1.0)
    check("wer empty both", pi.wer("", "") == 0.0)
    check("wer substitution", pi.wer("a b c", "a x c") == 1 / 3)
    check("wer deletion", pi.wer("a b c d", "a c d") == 1 / 4)
    check("wer insertion", pi.wer("a c", "a b c") == 1 / 2)

    a = np.array([1.0, 2.0, np.nan, np.inf], dtype=np.float32)
    b = np.array([1.0, 2.5, 0.0, np.inf], dtype=np.float32)
    d = pi.diff(a, b)
    check("diff fields", set(d) == {"max_abs", "mean_abs", "rel_l2", "nan", "inf", "bit_exact"})
    check("diff counts", d["nan"] == 1 and d["inf"] == 2 and not d["bit_exact"])
    check("diff max_abs includes nan gap", np.isnan(d["max_abs"]) or d["max_abs"] >= 0.5)
    b2 = np.array([1.0, 2.5, 0.0, 4.0], dtype=np.float32)   # finite: inf-inf makes NaN in delta
    d2 = pi.diff(b2, b2.copy())
    check("diff identical is bit_exact", d2["bit_exact"] and d2["rel_l2"] == 0.0)
    d3 = pi.diff(np.zeros(3), np.zeros(3))
    check("diff zero-denominator rel_l2=0", d3["rel_l2"] == 0.0)

    tok = (["▁hello", "▁world", "!", "<unk>", "▁again"], {3})
    check("detokenize metaspace", pi.detokenize([0, 1], tok) == "hello world")
    check("detokenize skips special ids", pi.detokenize([0, 3, 1], tok) == "hello world")
    check("detokenize strips leading space only", pi.detokenize([1, 4], tok) == "world again")
    check("detokenize drops out-of-range ids", pi.detokenize([0, 999, 1], tok) == "hello world")

    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp, "blob.bin")
        payload = b"parakeet" * 4000
        p.write_bytes(payload)
        check("sha256_file", pi.sha256_file(p) == hashlib.sha256(payload).hexdigest())

    if fails:
        print(f"{len(fails)} FAILURES")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
