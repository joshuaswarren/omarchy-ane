#!/usr/bin/env python3
"""Self-test for tools/qwen_m2_decode.py pure functions.

top2 tie order, first_divergence, manifest_at shape substitution,
load_order largest-first, rope_tables/ctx_vals values and shapes,
reference_blas map detection, Q6K wrapper delegation, task_masks and
sched_getcpu host reads. Host-run (numpy).
"""
import importlib.util
import os
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("qwen_m2_decode", REPO / "tools/qwen_m2_decode.py")
dec = importlib.util.module_from_spec(spec)
sys.modules["qwen_m2_decode"] = dec
spec.loader.exec_module(dec)

f16 = np.float16


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)
            print("FAIL", name)
        else:
            print("ok  ", name)

    check("top2 order", dec.top2(np.array([0.1, 3.0, 2.0, 1.0], np.float32)) == (1, 3.0, 2, 2.0))
    check("top2 tie keeps lowest id", dec.top2(np.array([2.0, 2.0, 1.0], np.float32)) == (0, 2.0, 1, 2.0))
    check("top2 does not mutate input", dec.top2(np.array([1.0, 0.5], np.float32)) == (0, 1.0, 1, 0.5))

    check("first_divergence equal", dec.first_divergence([1, 2, 3], [1, 2, 3]) is None)
    check("first_divergence index", dec.first_divergence([1, 9, 3], [1, 2, 3]) == 1)
    check("first_divergence short gen", dec.first_divergence([1, 2], [1, 2, 3]) == 2)
    check("first_divergence short want", dec.first_divergence([1, 2, 3], [1, 2]) == 2)

    manifest = {"max_len": 8, "programs": [
        {"srcs": [{"shape": [8, 4]}, {"shape": [2, 2]}],
         "dsts": [{"shape": [8, 1]}],
         "states": [{"in_shape": [8, 8], "out_shape": [8, 8]}]}]}
    m4 = dec.manifest_at(manifest, 4)
    check("manifest_at max_len", m4["max_len"] == 4)
    check("manifest_at dims", m4["programs"][0]["srcs"][0]["shape"] == [4, 4]
          and m4["programs"][0]["srcs"][1]["shape"] == [2, 2]
          and m4["programs"][0]["dsts"][0]["shape"] == [4, 1]
          and m4["programs"][0]["states"][0]["in_shape"] == [4, 4])
    check("manifest_at original untouched", manifest["programs"][0]["srcs"][0]["shape"] == [8, 4])

    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for i, size in enumerate((10, 500, 300, 500)):
            p = Path(tmp) / f"f{i}"
            p.write_bytes(b"x" * size)
            paths.append((str(p), None))
        check("load_order largest first, ties by index",
              dec.load_order(paths) == [1, 3, 2, 0])

    check("rope_tables shape", dec.rope_tables(8, 4, 4, 10000.0)[0].shape == (8, 4))
    c, s = dec.rope_tables(8, 6, 4, 10000.0)
    check("rope partial rotary pads", c.shape == (8, 6) and c.dtype == f16
          and np.all(np.asarray(c[:, 4:6], np.float64) == 1.0)
          and np.all(np.asarray(s[:, 4:6], np.float64) == 0.0))
    inv0 = 1.0 / (10000.0 ** (np.array([0.0, 2.0]) / 4))
    check("rope values", abs(float(c[3, 0]) - np.cos(3 * inv0[0])) < 1e-3
          and abs(float(s[3, 1]) - np.sin(3 * inv0[1])) < 1e-3)

    cv = dec.ctx_vals(3, 8, c, s)
    check("ctx one-hot", cv["oh"][0, 3, 0] == 1.0 and cv["oh"].sum() == 1.0)
    check("ctx inv", cv["inv"][0, 3, 0] == 0.0 and cv["inv"].sum() == 7.0)
    check("ctx mask causal", cv["mask"][0, 0, 3] == 0.0 and cv["mask"][0, 0, 4] == -1e4)
    check("ctx rope rows", np.array_equal(cv["cosp"][0], c[3]) and np.array_equal(cv["sinp"][0], s[3]))

    check("reference_blas openblas", dec.reference_blas("/x/libopenblas.so.0\n/x/libcblas.so.3") is False)
    check("reference_blas libcblas", dec.reference_blas("/x/libcblas.so.3\n/lib/libc.so.6") is True)
    check("reference_blas libblas", dec.reference_blas("/x/libblas.so.3") is True)
    check("reference_blas neither", dec.reference_blas("/x/libfoo.so") is False)

    class FakeHead:
        def logits(self, h):
            return np.asarray(h) * 2

        def embed_row(self, t):
            return np.full(4, t, np.float32)

    check("Q6KMatrix matmul", np.array_equal(dec.Q6KMatrix(FakeHead()) @ np.ones(3), np.full(3, 2.0)))
    e = dec.Q6KEmbed(FakeHead())[5]
    check("Q6KEmbed fp16 row", e.dtype == f16 and np.array_equal(e.astype(np.float32), np.full(4, 5, np.float32)))

    check("head_threads positive", dec.head_threads() >= 1)
    check("sched_getcpu int", isinstance(dec.sched_getcpu(), int))
    masks = dec.task_masks(os.getpid())
    check("task_masks self", isinstance(masks, list) and len(masks) >= 1 and masks == sorted(set(masks)))
    check("task_masks dead pid", dec.task_masks(2 ** 22 + 7) == [])

    if fails:
        print(f"{len(fails)} FAILURES")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
