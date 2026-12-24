"""What a fixed-point accumulator with B fractional bits gives for one matmul output. A model.

ane_td_ne.py reads B from a program. This works out what B does to a sum of K products:

- each product is rounded to a whole step of 2^-B, ties away from zero, and then added exactly;
- a partial sum below -2^(31-B), or at or above 2^(31-B), overflows.

So the order of the K products changes nothing unless a partial sum can overflow, even when large
products cancel. That is the difference from a floating-point accumulator, where a small product is
lost beside a large one and comes back in another order.

What is measured: on the M2 Max a single product comes out as the nearest multiple of 2^-16, and
programs carry B = 16 (receipts/2026-09-30-t6021-accumulator, probe 3; its products were positive, so
ties of negative ones are an assumption). The overflow limit is what paoloanzn/ane-native documents for an M4.
What is not: that sums of two or more products follow this. That receipt found no model that gives
its multi-product outputs bit for bit, and it did not try this one.
"""
import math
from fractions import Fraction

TOP = 1 << 31  # in steps: 2^(31-B) counted in units of 2^-B


def steps(product, b):
    """The product in whole steps of 2^-b, ties away from zero. NaN and infinity are refused."""
    if not math.isfinite(product):
        raise ValueError(f"{product} is not a product of two finite numbers")
    size = math.floor(abs(Fraction(product)) * 2 ** b + Fraction(1, 2))
    return -size if product < 0 else size


def accumulate(products, b):
    """The exact value the accumulator holds after adding the products in this order, or None when a
    partial sum overflows: whether the engine then wraps or saturates is not known."""
    total = 0
    for product in products:
        total += steps(product, b)
        if not -TOP <= total < TOP:
            return None
    return Fraction(total, 2 ** b)


def can_overflow(products, b):
    """True when some order of these products overflows. When False, every order gives one value."""
    counts = [steps(product, b) for product in products]
    return sum(c for c in counts if c > 0) >= TOP or sum(c for c in counts if c < 0) < -TOP
