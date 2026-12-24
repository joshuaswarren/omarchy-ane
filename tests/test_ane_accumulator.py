#!/usr/bin/env python3
"""Host checks for tools/ane_accumulator.py: the order of the K products, sums that cancel, the overflow
limit, the single-product grid measured on the M2 Max, and the overflow rows measured on an M1. No device."""

import itertools
import json
import math
import random
import struct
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
    assert acc.accumulate([0.75, 0.75, -0.75], 31) == math.inf
    assert acc.accumulate([-0.75, -0.75, 0.75], 31) == -math.inf
    assert acc.can_overflow([0.75, -0.75, 0.75], 31)
    assert every_order([0.75, 0.75, -0.75], 30) == {Fraction(3, 4)}


@pytest.mark.parametrize("b", [4, 16, 20, 31])
def test_the_limit_is_closed_below_and_open_above(b):
    limit = 2.0 ** (31 - b)
    step = 2.0 ** -b
    assert acc.accumulate([-limit / 2, -limit / 2], b) == -Fraction(limit)
    assert acc.accumulate([limit / 2, limit / 2], b) == math.inf
    assert acc.accumulate([limit / 2, limit / 2 - step], b) == Fraction(limit) - Fraction(step)
    assert acc.accumulate([-limit / 2, -limit / 2, -step], b) == -math.inf
    # one product has to stay inside on both sides: a sum may reach -limit, a product may not
    assert acc.accumulate([-limit], b) == -math.inf and acc.accumulate([limit], b) == math.inf
    assert acc.accumulate([step - limit], b) == Fraction(step) - Fraction(limit)
    assert acc.can_overflow([-limit], b) and acc.can_overflow([limit], b)
    assert not acc.can_overflow([-limit / 2, -limit / 2], b) and not acc.can_overflow([step - limit], b)


ROWS = ROOT / "receipts/2026-12-24-ane-accumulator-rule/rows.json"
INF = math.inf


def halves(text):
    return np.frombuffer(bytes.fromhex(text), "<f2").astype(np.float64).tolist()


M1_SUMS = (  # products in order, output of an M1 at B = 16 and at B = 20 (mil-hwx-compiler, receipts/2026-12-23-ane-binary-point)
    ([1024, 1023], 2047, 2047),
    ([1024, 1024, -1], 2047, INF),
    ([-1024, -1024], -2048, -2048),
    ([-1024, -1024, -1], -2050, -INF),  # -2049 lies between two fp16 numbers
    ([1024, -1024] * 3, 0, 0),
    ([1024] * 3 + [-1024] * 3, 0, INF),
    ([-1024] * 3 + [1024] * 3, 0, -INF),
    ([1024] * 3, 3072, INF),
    ([-1024] * 3, -3072, -INF),
    ([2048], 2048, INF),
    ([2048, *[1, 1, 1, -1] * 63, -2048], 126, 0),  # products overflow on both sides: 0 and no infinity
)


@pytest.mark.parametrize("products,at_16,at_20", M1_SUMS)
def test_whole_products_add_as_an_m1_was_measured_to(products, at_16, at_20):
    assert acc.fp16(float(acc.accumulate(products, 16))) == at_16
    got = acc.accumulate(products, 20)
    assert math.isinf(got) if math.isinf(at_20) else got == at_20


@pytest.mark.parametrize("products,at_16,at_20", M1_SUMS)
def test_the_output_has_the_measured_overflow(products, at_16, at_20):
    assert acc.output(products, [1.0] * len(products), 16) == at_16
    assert acc.output(products, [1.0] * len(products), 20) == at_20


def test_the_output_is_what_an_m1_gave_for_new_inputs():
    """receipts/2026-12-24-ane-accumulator-rule: the prediction was written down before the run."""
    rows = json.loads(ROWS.read_text())["m1"]
    x, weights, nearest = halves(rows["x"]), [halves(row) for row in rows["w"]], 0
    for b, measured in rows["out"].items():
        measured = halves(measured)
        assert [acc.output(x, row, int(b)) for row in weights] == measured
        products = [[p * q for p, q in zip(x, row)] for row in weights]
        nearest += sum(acc.fp16(float(acc.accumulate(row, int(b)))) == out for row, out in zip(products, measured))
    assert nearest == 61  # of 96: the model that drops nothing does not give these rows


def test_the_output_is_what_an_m2_max_gave():
    """Probe 3 of receipts/2026-09-30-t6021-accumulator: one or two products per output."""
    cases = [tuple(map(halves, case)) for case in json.loads(ROWS.read_text())["m2_max"]]
    assert len(cases) == 122 and all([acc.output(p, v)] == out for p, v, out in cases)
    nearest = [acc.fp16(float(acc.accumulate([a * b for a, b in zip(p, v)], 16))) == out[0] for p, v, out in cases]
    assert nearest.count(False) == 20


def test_the_output_drops_a_product_by_the_exponents_of_its_factors():
    # both products are 1.125 steps of 2^-16
    assert acc.output([1.125 * 2.0 ** -8], [2.0 ** -8], 16) == 2.0 ** -16  # exponents -8 and -8
    assert acc.output([1.5 * 2.0 ** -8], [1.5 * 2.0 ** -9], 16) == 0  # exponents -8 and -9
    # a subnormal factor counts as exponent -14, so this product of 0.75 steps is kept
    assert acc.output([1.0], [1.5 * 2.0 ** -17], 16) == 2.0 ** -16
    assert acc.output([2.0 ** -10] * 256, [2.0 ** -10] * 256, 19) == 0
    assert acc.output([2.0 ** -10] * 256, [2.0 ** -10] * 256, 20) == 2.0 ** -12


def test_fp16_rounds_ties_away_from_zero():
    assert [acc.fp16(v) for v in (2049.0, -2049.0, 2048.9, 65515.0, 1.0, 0.0)] == [2050.0, -2050.0, 2048.0, 65504.0, 1.0, 0.0]
    with pytest.raises(OverflowError):
        acc.fp16(65520.0)


def test_can_overflow_agrees_with_trying_every_order():
    rng = random.Random(335)
    seen = set()
    for _ in range(150):
        products = [rng.uniform(-0.7, 0.7) for _ in range(rng.randint(1, 5))]
        values = every_order(products, 31)
        can = acc.can_overflow(products, 31)
        assert any(map(math.isinf, values)) == can, products
        assert can or len(values) == 1
        assert len({v for v in values if math.isfinite(v)}) <= 1  # an order that does not overflow gives the one value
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


# ---- what one M1 gave: mil-hwx-compiler #124, receipts/2026-12-23-ane-binary-point

ONES = [1.0 if i % 4 else -1.0 for i in range(254)]  # their sum is 126


@pytest.mark.parametrize("products,output", [
    ([1024, 1023], 2047), ([-1024, -1024], -2048), ([1024, 1024, -1], math.inf),
    ([1024] * 3 + [-1024] * 3, math.inf), ([2048], math.inf), ([-2048], -math.inf),
    ([2048, *ONES, -2048], 0), ([*ONES, 2048, -2048], 0), ([2048, -2048, *ONES], 0), ([-2048, *ONES, 2048], 0),
    ([*ONES[:127], 2048, *ONES[127:], -2048], 0)])
def test_the_overflow_rows_an_m1_gave_at_b_20(products, output):
    """The limit is 2048. The last five are one row of the receipt, 0 here and 126 at B = 16, in the five
    orders its script builds."""
    assert acc.accumulate(products + [0] * (256 - len(products)), 20) == output
    assert acc.can_overflow(products, 20) == (output not in (2047, -2048))
    if output == 0:
        assert acc.accumulate(products, 16) == 126 and not acc.can_overflow(products, 16)


def test_index_order_gives_the_158_overflows_an_m1_showed_at_b_31():
    """The inputs of the receipt's random row, rebuilt from its script. The count can tell orders apart:
    reversed gives another one."""
    def fp16(value):
        return struct.unpack("<e", struct.pack("<e", value))[0]
    rng = random.Random(334)
    x = [fp16(rng.gauss(0, 1)) for _ in range(256)]
    weights = [[fp16(rng.gauss(0, 1) / 16) for _ in range(256)] for _ in range(256)]
    sums = [[a * b for a, b in zip(x, row)] for row in weights]
    assert sum(math.isinf(acc.accumulate(products, 31)) for products in sums) == 158
    assert sum(math.isinf(acc.accumulate(products[::-1], 31)) for products in sums) == 159


def test_the_model_is_known_to_be_wrong_for_products_near_one_step_on_an_m1():
    """256 products of 2^-20: the M1 gave 0 for every B up to 19 and 2^-12 from B = 20. Half a step is
    B = 19, where the model rounds up, as the M2 Max does for one product."""
    got = {b: acc.accumulate([2.0 ** -20] * 256, b) for b in range(4, 32)}
    assert {b for b, value in got.items() if value != (0 if b < 20 else Fraction(1, 2 ** 12))} == {19}


def test_no_products_is_zero_and_a_non_finite_one_is_refused():
    assert acc.accumulate([], 16) == 0 and not acc.can_overflow([], 16)
    assert acc.accumulate([0.0, -0.0], 16) == 0
    for bad in (math.nan, math.inf, -math.inf):
        with pytest.raises(ValueError, match="finite"):
            acc.accumulate([1.0, bad], 16)
        with pytest.raises(ValueError, match="finite"):
            acc.can_overflow([1.0, bad], 16)
