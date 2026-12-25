#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Unit checks for qwen_m2_decode.ref_row_record (the per-step reference
comparison stats in the conformance receipt).

The relative error of a zero-norm reference row used to be recorded as a
bare 0/0 NaN, which looks like a measured value in results.jsonl; it must
be None. The record also pins the exact finite-row math the decoder has
always reported: max-abs delta, L2 ratio, and the gap to the reference's
own top-1 logit.
"""

import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import qwen_m2_decode as qd


def test_normal_row_reports_exact_stats():
    logits = np.array([1.0, 3.0, -2.0], np.float32)
    ref = np.array([1.0, 2.0, -2.0], np.float32)
    rec = qd.ref_row_record(logits, ref, v1=3.0, ref_top1=1)
    assert rec["logit_max_abs"] == pytest.approx(1.0)
    assert rec["logit_rel_l2"] == pytest.approx(1.0 / np.linalg.norm(ref))
    assert rec["gap_to_ref_top1"] == pytest.approx(3.0 - 2.0)


def test_zero_norm_reference_row_is_none_not_nan():
    logits = np.array([1.0, -1.0], np.float32)
    rec = qd.ref_row_record(logits, np.zeros(2, np.float32), v1=1.0, ref_top1=0)
    assert rec["logit_rel_l2"] is None
    assert not np.isnan(rec["logit_max_abs"])
    assert rec["logit_max_abs"] == pytest.approx(1.0)
    assert rec["gap_to_ref_top1"] == pytest.approx(1.0)


def test_identical_rows_have_zero_error():
    row = np.array([0.5, -0.25, 2.0], np.float32)
    rec = qd.ref_row_record(row, row, v1=2.0, ref_top1=2)
    assert rec["logit_max_abs"] == 0.0
    assert rec["logit_rel_l2"] == 0.0
    assert rec["gap_to_ref_top1"] == 0.0
