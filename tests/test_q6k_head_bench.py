#!/usr/bin/env python3
"""Host checks for tools/q6k_head_bench.py: the exit-code verdict over
the per-thread error table. The Q6KHead timing path needs the shared
library and is not exercised."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import q6k_head_bench as qb


def per_thread(err):
    return {str(n): {"max_abs_err_first256": err} for n in (1, 4, 8)}


def test_verdict_pass():
    rc, bad = qb.verdict(per_thread(1e-4), tolerance=1e-3)
    assert rc == 0 and bad == []


def test_verdict_over_tolerance():
    rc, bad = qb.verdict(per_thread(1e-2), tolerance=1e-3)
    assert rc == 3 and len(bad) == 3
    assert "error" in bad[0]


def test_verdict_nonfinite():
    for err in (float("nan"), float("inf")):
        rc, bad = qb.verdict(per_thread(err), tolerance=1e-3)
        assert rc == 3 and len(bad) == 3


def test_verdict_partial():
    pt = {"1": {"max_abs_err_first256": 1e-4},
          "4": {"max_abs_err_first256": 9.9},
          "8": {"max_abs_err_first256": 1e-4}}
    rc, bad = qb.verdict(pt, tolerance=1e-3)
    assert rc == 3 and len(bad) == 1 and "4" in bad[0]
