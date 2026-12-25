#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Self-test for qwen_m2_decode.ref_row_record (the per-step reference
comparison stats in the conformance receipt).

The relative error of a reference row with a zero or non-finite norm
(dead row, or a fully masked row carrying -inf) used to be recorded as a
bare 0/0 or inf/inf NaN, which looks like a measured value in
results.jsonl; it must be None. The checks also pin the exact finite-row
math the decoder has always reported: max-abs delta, L2 ratio, and the
gap to the reference's own top-1 logit.
"""

import importlib.util
import sys
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("qwen_m2_decode", REPO / "tools/qwen_m2_decode.py")
dec = importlib.util.module_from_spec(spec)
sys.modules["qwen_m2_decode"] = dec
spec.loader.exec_module(dec)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)
            print("FAIL", name)
        else:
            print("ok  ", name)

    # finite row: the exact stats the decoder has always reported
    logits = np.array([1.0, 3.0, -2.0], np.float32)
    ref = np.array([1.0, 2.0, -2.0], np.float32)
    rec = dec.ref_row_record(logits, ref, v1=3.0, ref_top1=1)
    check("normal row max_abs", np.isclose(rec["logit_max_abs"], 1.0))
    check("normal row rel_l2", np.isclose(rec["logit_rel_l2"], 1.0 / np.linalg.norm(ref)))
    check("normal row gap to ref top1", np.isclose(rec["gap_to_ref_top1"], 0.0))

    # zero-norm reference row: rel_l2 is None, not a bare 0/0 NaN
    rec = dec.ref_row_record(np.array([1.0, -1.0], np.float32), np.zeros(2, np.float32),
                             v1=1.0, ref_top1=0)
    check("zero row rel_l2 is None", rec["logit_rel_l2"] is None)
    check("zero row max_abs still reports", np.isclose(rec["logit_max_abs"], 1.0))
    check("zero row gap to ref top1", np.isclose(rec["gap_to_ref_top1"], 0.0))

    # masked reference row (-inf): the norm is inf, so rel_l2 is None, not inf/inf NaN
    rec = dec.ref_row_record(np.array([1.0, -1.0], np.float32),
                             np.array([-np.inf, 0.0], np.float32), v1=1.0, ref_top1=0)
    check("masked row rel_l2 is None", rec["logit_rel_l2"] is None)

    # identical rows: zero error on every stat
    row = np.array([0.5, -0.25, 2.0], np.float32)
    rec = dec.ref_row_record(row, row, v1=2.0, ref_top1=2)
    check("identical rows max_abs", rec["logit_max_abs"] == 0.0)
    check("identical rows rel_l2", rec["logit_rel_l2"] == 0.0)
    check("identical rows gap", rec["gap_to_ref_top1"] == 0.0)

    if fails:
        print(f"{len(fails)} FAILURES")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
