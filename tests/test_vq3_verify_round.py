#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""tools/vq3_ane_verify.py half_away(): the vectorized golden rounding must
emit identical fp16 bits as the per-lane to_half_away scalar loop it
replaced -- exact hits, midpoint ties (away from zero), subnormal edges,
signed zero, overflow, and NaN all included. Bits are compared, not values:
np.float16 NaN != NaN, and -0.0 == 0.0."""

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import vq3_ane_verify as vv


def _scalar_oracle(d64):
    return np.array([vv.to_half_away(float(v)) for v in np.asarray(d64)], dtype="<f2")


def _bits(h):
    return np.asarray(h, dtype="<f2").view(np.uint16)


def _assert_same_bits(d64):
    want, got = _scalar_oracle(d64), vv.half_away(d64)
    assert np.array_equal(_bits(want), _bits(got)), "half_away diverged from the scalar oracle"


def test_ties_round_away_from_zero():
    # midpoints of the [1.0, next) and [0, 2**-24) fp16 intervals
    for d in (1.00048828125, -1.00048828125, 2.0 ** -25, -(2.0 ** -25)):
        want = vv.to_half_away(d)
        got = vv.half_away([d])[0]
        assert _bits(got) == _bits(np.array([want]))[0]
        assert float(got) != float(np.float16(d))  # RN-even would pick the other side
    _assert_same_bits([1.00048828125, -1.00048828125, 2.0 ** -25, -(2.0 ** -25)])


def test_edge_values_bit_for_bit():
    d64 = np.array([
        0.0, -0.0, 1.0, -2.0, 0.5, 65504.0, -65504.0,  # exact fp16
        65519.0, 65520.0, -65520.0, 70000.0, -70000.0,  # overflow band + beyond
        1e300, -1e300, float("inf"), float("-inf"), float("nan"),
        2.0 ** -24, -(2.0 ** -24), 2.0 ** -14, -(2.0 ** -14),  # subnormal/normal edges
        3.14159, -1e-8, 5.5e-8,
    ])
    _assert_same_bits(d64)


def test_exact_fp16_max_lanes_take_no_step():
    # A masked step, not np.where: exact fp16-max lanes must not evaluate
    # nextafter past 65504, or over='raise' turns them into FloatingPointError.
    d64 = np.array([65504.0, -65504.0, 65472.0, -65472.0, 1.0, -2.0, 0.0])
    with np.errstate(over="raise"):
        got = vv.half_away(d64)
    want = _scalar_oracle(d64)
    assert np.array_equal(_bits(want), _bits(got))


def test_perturbed_midpoints():
    # a midpoint +/- one fp64 ulp must not take the tie branch
    mids = np.array([1.00048828125, -1.00048828125, 2.0 ** -25, -(2.0 ** -25),
                     65504.0 * 0.999999, 0.0])
    d64 = np.concatenate([
        mids, np.nextafter(mids, np.inf), np.nextafter(mids, -np.inf)])
    _assert_same_bits(d64)


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_random_sweep_bit_for_bit(seed):
    rng = np.random.default_rng(seed)
    # generic fp64 across the fp16 range, plus exact-fp16 values, plus raw
    # bit patterns (hits every nan/inf/subnormal corner)
    spread = rng.uniform(-70000, 70000, 40000)
    spread[::7] = rng.standard_normal(len(spread[::7])) * rng.choice(
        [1e-8, 1e-3, 1.0, 1e4], len(spread[::7]))
    exacts = (rng.integers(0, 0xFC00, 8000).astype(np.uint16).view(np.float16)
              .astype(np.float64))
    bits = rng.integers(0, 2**64, 8000, dtype=np.uint64).view(np.float64)
    _assert_same_bits(np.concatenate([spread, exacts, bits]))


def test_compare_verdict_uses_the_same_rounding():
    # a lane whose exact product sits on an fp16 midpoint: want rounds away
    # from zero, and the ulp band follows the rounded value -- identical
    # verdict whether want came from the scalar loop or the vector path.
    w = np.array([[2.0 ** -25, 0.0], [1.0, 0.0]])
    x = np.array([1.0, 1.0])
    want_vec = vv.half_away((w * x).sum(axis=1))
    want_ref = _scalar_oracle((w * x).sum(axis=1))
    assert np.array_equal(_bits(want_vec), _bits(want_ref))
    for got in ([2.0 ** -24, 1.0], [0.0, 1.0]):
        r = vv.compare(np.asarray(got, dtype=np.float64), x, w)
        assert r["pass"] is True
        assert r["lanes_in_band"] == 2
