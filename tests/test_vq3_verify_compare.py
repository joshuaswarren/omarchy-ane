#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""tools/vq3_ane_verify.py compare(): a golden lane that is not finite is
refused by name. np.frexp(inf) returns exponent 0, so an fp16-overflowed
golden used to get a degenerate 2**-11 band around an infinite value and the
verdict was a meaningless ANE-FAIL (or, through the exact-side clause, a
pass with max_abs_error inf) -- the accumulator refuses >= 65520 for the
same reason. Pure numpy; no engine, no hardware."""

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import vq3_ane_verify as vv


def _case(w_rows, x_row, got):
    w = np.array(w_rows, dtype=np.float64)
    x = np.array(x_row, dtype=np.float64)
    got = np.asarray(got, dtype=np.float64)
    return vv.compare(got, x, w)


def test_an_overflowing_golden_is_refused_by_name():
    # 8 lanes of 600*600 = the fp64 exact 2 880 000 overflows fp16
    w = [[600.0] * 8]
    x = [600.0] * 8
    with pytest.raises(ValueError, match="golden lane 0 is not finite"):
        _case(w, x, [1.0])
    # and equally for a correctly-infinite engine answer: still refused, named
    with pytest.raises(ValueError, match="does not fit fp16"):
        _case(w, x, [float("inf")])


def test_a_nan_weight_row_is_refused_by_name():
    w = [[float("nan")] * 8]
    with pytest.raises(ValueError, match="a weight or input is NaN"):
        _case(w, [600.0] * 8, [0.0])


def test_a_partial_overflow_names_the_first_bad_lane():
    # w is rows-of-lanes: lanes 0-6 sum to 4800 (fits fp16), lane 7 sums
    # 8 * 360000 (does not), so lane 7 is the first non-finite golden.
    w = [[1.0] * 8 for _ in range(7)] + [[600.0] * 8]
    x = [600.0] * 8
    with pytest.raises(ValueError, match=r"golden lane 7 is not finite"):
        _case(w, x, [1.0] * 8)  # one result per lane: 8 rows, 8 results


def test_a_finite_golden_still_passes_and_reports_finite_error():
    # the pinned shape: four one-term lanes, engine answer exactly golden
    w = [[1.0], [2.0], [3.0], [4.0]]
    x = [1.0]
    got = [1.0, 2.0, 3.0, 4.0]
    r = _case(w, x, got)
    assert r["pass"] is True
    assert r["lanes_in_band"] == r["lanes"] == 4
    assert np.isfinite(r["max_abs_error"])


def test_a_wrong_engine_answer_still_fails_a_finite_golden():
    # one four-term lane, so the engine answer is a single value: golden 10
    w = [[1.0, 2.0, 3.0, 4.0]]
    x = [1.0, 1.0, 1.0, 1.0]
    r = _case(w, x, [3.0])
    assert r["pass"] is False
    assert r["lanes_in_band"] == 0
