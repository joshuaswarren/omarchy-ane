#!/usr/bin/env python3
"""Host checks for tools/ane_accumulator.py: the order of the K products, sums that cancel, the overflow
limit, and the single-product grid measured on the M2 Max. No device."""

import itertools
import math
import random
import sys
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_accumulator as acc
import ane_td_ne as ne
from qwen_precision import GRID, t6021_grid


def every_order(products, b):
    return {acc.accumulate(order, b) for order in itertools.permutations(products)}


def test_the_step_of_the_matvec_fixture_is_the_grid_measured_on_the_m2_max():
    rows = ne.load(str(ROOT / "fixtures/h14-anec/matvec/program-0.anec"), "h14")
    assert {ne.binary_point(row["written"]["MacCfg"], "h14") for row in rows} == {16}
    assert 2.0 ** -16 == GRID


def test_one_product_gives_the_measured_grid_for_every_fp16_value_below_the_limit():
    """receipts/2026-09-30-t6021-accumulator, probe 3, had products up to 2^14."""
    for sign in (0, 0x8000):
        values = (np.arange(1, 0x7800) | sign).astype(np.uint16).view(np.float16).astype(np.float64)
        got = np.array([float(acc.accumulate([v], 16)) for v in values])
        assert np.array_equal(got, t6021_grid(values).astype(np.float64))
    assert acc.accumulate([7.569790e-06], 16) == 0 and acc.accumulate([7.688999e-06], 16) == Fraction(1, 2 ** 16)


def test_a_small_product_survives_large_ones_that_cancel_in_every_order():
    """An fp32 sum gives 0 or 2^-16 here, by the order. A run of these three products on an engine
    would tell the two kinds of accumulator apart."""
    products = [512.0, 2.0 ** -16, -512.0]
    assert every_order(products, 16) == {Fraction(1, 2 ** 16)}
    fp32 = set()
    for order in itertools.permutations(products):
        total = np.float32(0)
        for product in order:
            total = np.float32(total + np.float32(product))
        fp32.add(float(total))
    assert fp32 == {0.0, 2.0 ** -16}


def test_products_that_cancel_exactly_give_zero_in_every_order():
    # ties and values off the grid too: rounding is the same on both sides of zero
    products = [1.5 * 2 ** -16, -1.5 * 2 ** -16, 0.1, -0.1, 3.0, -3.0]
    assert every_order(products, 16) == {0}
    rng = random.Random(334)
    halves = [rng.uniform(-4, 4) for _ in range(500)]
    products = halves + [-p for p in halves]
    for _ in range(20):
        rng.shuffle(products)
        assert acc.accumulate(products, 16) == 0


def test_many_products_under_half_a_step_are_lost_in_every_order():
    small = [2.0 ** -18] * 1024  # 2^-8 together
    assert acc.accumulate(small, 16) == 0
    assert acc.accumulate(small, 18) == Fraction(1, 2 ** 8)
    # exactly half a step rounds away from zero, so the same count comes out twice too large
    assert acc.accumulate([2.0 ** -17] * 1024, 16) == 2 * Fraction(1024, 2 ** 17)
    # and a rest that is left after cancelling is lost the same way
    assert every_order([1.0, 2.0 ** -18, -1.0, 2.0 ** -18], 16) == {0}


def test_the_order_decides_only_when_a_partial_sum_can_overflow():
    # B = 31 leaves room for sums from -1 up to, not including, 1
    assert acc.accumulate([0.75, -0.75, 0.75], 31) == Fraction(3, 4)
    assert acc.accumulate([0.75, 0.75, -0.75], 31) is None
    assert acc.can_overflow([0.75, -0.75, 0.75], 31)
    assert every_order([0.75, 0.75, -0.75], 30) == {Fraction(3, 4)}


@pytest.mark.parametrize("b", [4, 16, 20, 31])
def test_the_limit_is_closed_below_and_open_above(b):
    limit = 2.0 ** (31 - b)
    step = 2.0 ** -b
    assert acc.accumulate([-limit / 2, -limit / 2], b) == -Fraction(limit)
    assert acc.accumulate([limit / 2, limit / 2], b) is None
    assert acc.accumulate([limit / 2, limit / 2 - step], b) == Fraction(limit) - Fraction(step)
    assert acc.accumulate([-limit, -step], b) is None
    assert not acc.can_overflow([-limit], b) and acc.can_overflow([limit], b)


def test_can_overflow_agrees_with_trying_every_order():
    rng = random.Random(335)
    seen = set()
    for _ in range(150):
        products = [rng.uniform(-0.7, 0.7) for _ in range(rng.randint(1, 5))]
        values = every_order(products, 31)
        can = acc.can_overflow(products, 31)
        assert (None in values) == can, products
        assert can or len(values) == 1
        assert len(values - {None}) <= 1  # an order that does not overflow gives the one value
        seen.add((can, len(values)))
    assert {(False, 1), (True, 1), (True, 2)} <= seen


def test_the_order_never_matters_for_a_long_sum_inside_the_limit():
    rng = random.Random(336)
    for b in (4, 11, 16, 20):
        products = [rng.uniform(-8, 8) * 2.0 ** rng.randint(-12, 0) for _ in range(640)]
        assert not acc.can_overflow(products, b)
        want = acc.accumulate(products, b)
        assert abs(want - sum(map(Fraction, products))) <= Fraction(640, 2 ** (b + 1))  # half a step each
        for _ in range(10):
            rng.shuffle(products)
            assert acc.accumulate(products, b) == want


def test_no_products_is_zero_and_a_non_finite_one_is_refused():
    assert acc.accumulate([], 16) == 0 and not acc.can_overflow([], 16)
    assert acc.accumulate([0.0, -0.0], 16) == 0
    for bad in (math.nan, math.inf, -math.inf):
        with pytest.raises(ValueError, match="finite"):
            acc.accumulate([1.0, bad], 16)
        with pytest.raises(ValueError, match="finite"):
            acc.can_overflow([1.0, bad], 16)
