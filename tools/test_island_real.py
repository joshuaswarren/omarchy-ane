#!/usr/bin/env python3
"""Self-test for tools/island_real.py pure functions (no M2, no ane-run).

Covers capture_record/load_tensor manifest resolution (wrong counts, shape/
dtype mismatch, path escape refusal), pack_surface's padded-row layout vs an
independent write, magnitude, reference_bmm einsum + abs-term companion,
compare_to_capture's finite/signed-inf/mismatched lanes, and bmm_metrics'
2^-11 cond-unit bound.
"""
import importlib.util
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("island_real", REPO / "tools/island_real.py")
irl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(irl)

f16 = np.float16
DESC = dict(role="x", dtype="fp16", N=1, C=2, H=3, W=4, row_bytes=16)
BDESC = dict(role="cond", dtype="bool", N=1, C=2, H=2, W=3, row_bytes=4)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)
            print("FAIL", name)
        else:
            print("ok  ", name)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        rec = {"layer": 0, "island": "a-kt", "tensors": [
            {"name": "q_v", "path": "q.npy", "shape": [1, 2, 3, 4], "dtype": "float16"}]}
        arr = np.arange(24, dtype=f16).reshape(1, 2, 3, 4)
        np.save(root / "q.npy", arr)
        got = irl.capture_record([rec], 0, "a-kt", "q_v")
        check("capture_record resolves", got["path"] == "q.npy")
        for bad_records, tag in [
            ([{**rec, "tensors": []}], "no matching tensor fails"),
            ([{**rec, "layer": 9}], "no matching layer fails"),
        ]:
            try:
                irl.capture_record(bad_records, 0, "a-kt", "q_v")
                check(tag, False)
            except SystemExit:
                check(tag, True)
        try:
            irl.capture_record([rec, dict(rec)], 0, "a-kt", "q_v")
            check("duplicate record fails", False)
        except SystemExit:
            check("duplicate record fails", True)
        got2 = irl.load_tensor(root, [rec], 0, "a-kt", "q_v", DESC)
        check("load_tensor loads npy", np.array_equal(got2, arr))
        escape = {"layer": 0, "island": "a-kt", "tensors": [
            {"name": "q_v", "path": "../out.npy", "shape": [1, 2, 3, 4], "dtype": "float16"}]}
        try:
            irl.load_tensor(root, [escape], 0, "a-kt", "q_v", DESC)
            check("path escape refused", False)
        except SystemExit:
            check("path escape refused", True)
        bad_desc = dict(DESC, W=5)
        try:
            irl.load_tensor(root, [rec], 0, "a-kt", "q_v", bad_desc)
            check("shape mismatch refused", False)
        except SystemExit:
            check("shape mismatch refused", True)

        sp = root / "packed.surf"
        irl.pack_surface(str(sp), arr, DESC)
        flat = np.fromfile(sp, dtype=f16)
        want_flat = np.zeros(len(flat), dtype=f16)
        for ni in range(1):
            for ci in range(2):
                for hi in range(3):
                    base = ((ni * 2 + ci) * 3 + hi) * 8
                    want_flat[base:base + 4] = arr[ni, ci, hi]
        check("pack_surface layout", np.array_equal(flat, want_flat))
        check("pack_surface size = alloc", sp.stat().st_size == irl.alloc_for_ch(DESC))
        bp = root / "packed.bsurf"
        barr = np.array([[[1, 0, 1], [0, 1, 0]], [[0, 0, 1], [1, 1, 0]]], dtype=np.uint8).reshape(1, 2, 2, 3)
        irl.pack_surface(str(bp), barr, BDESC)
        bflat = np.fromfile(bp, dtype=np.uint8)
        bwant = np.zeros(len(bflat), dtype=np.uint8)
        for ni in range(1):
            for ci in range(2):
                for hi in range(2):
                    b0 = ((ni * 2 + ci) * 2 + hi) * 4
                    bwant[b0:b0 + 3] = barr[ni, ci, hi]
        check("bool pack_surface layout", np.array_equal(bflat, bwant))

        m = irl.magnitude(np.array([[-2.0, 0.5], [1.0, -1.5]], dtype=f16))
        check("magnitude stats", m["min"] == 0.5 and m["max"] == 2.0 and abs(m["mean"] - 1.25) < 1e-6)

        x = np.arange(24, dtype=f16).reshape(1, 2, 3, 4).astype(np.float64) / 8
        w = (np.arange(24, dtype=f16).reshape(1, 2, 4, 3).astype(np.float64) + 1) / 16
        exact, sat = irl.reference_bmm({6: x.astype(f16), 5: w.astype(f16)})
        check("reference_bmm einsum", np.allclose(exact, np.einsum("bcmk,bckn->bcmn", x, w)))
        check("reference_bmm abs terms", np.allclose(sat, np.einsum("bcmk,bckn->bcmn", np.abs(x), np.abs(w))))

        a = np.array([[1.0, np.inf], [np.nan, -np.inf]])
        e = np.array([[1.0, np.inf], [0.5, np.inf]])
        cmp_ = irl.compare_to_capture(a, e)
        check("compare finite lane", cmp_["rel_l2_finite_lanes"] == 0.0 and cmp_["finite_comparison_lanes"] == 1)
        check("compare signed-inf lane", cmp_["matching_signed_infinity_lanes"] == 1)
        check("compare mismatched lanes", cmp_["mismatched_nonfinite_lanes"] == 2)
        same = irl.compare_to_capture(a, a.copy())
        # identical: the NaN lane still counts mismatched (NaN!=NaN); only
        # equal-sign inf lanes match
        check("identical arrays zero error", same["rel_l2_finite_lanes"] == 0.0
              and same["matching_signed_infinity_lanes"] == 2
              and same["mismatched_nonfinite_lanes"] == 1)

        actual = np.zeros((1, 2, 3, 4), dtype=f16)
        exact2 = np.zeros((1, 2, 3, 4))
        sat2 = np.ones((1, 2, 3, 4))
        mm = irl.bmm_metrics(actual, exact2, sat2)
        check("bmm_metrics all-in-bound PASS", mm["exact_product"] == "PASS" and mm["lanes_out_of_bound"] == 0)
        actual[0, 0, 0, 0] = np.float16(3e-3)   # error 3e-3 > 2^-11 * 1
        mm2 = irl.bmm_metrics(actual, exact2, sat2)
        check("bmm_metrics one lane fails", mm2["exact_product"] == "FAIL" and mm2["lanes_out_of_bound"] == 1)
        check("bmm_metrics worst ratio", abs(mm2["worst_error_over_2^-11_sum_abs_terms"] - 3e-3 / 2 ** -11) < 0.05)
        check("bmm_metrics per-head axis", len(mm2["per_head_worst_ratio"]) == 2)

        fc = irl.finite_counts(np.array([0.0, np.nan, np.inf, 1.0]))
        check("finite_counts", fc == {"nan": 1, "inf": 1})

    if fails:
        print(f"{len(fails)} FAILURES")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
