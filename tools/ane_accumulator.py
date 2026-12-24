"""What a fixed-point accumulator with B fractional bits gives for one matmul output. A model.

ane_td_ne.py reads B from a program. This works out what B does to a sum of K products:

- each product becomes a whole number of steps of 2^-B (here the nearest one, ties away from zero);
- a product at or beyond 2^(31-B) on either side becomes an infinity;
- the steps are added exactly, in order. A running sum below -2^(31-B), or at or above 2^(31-B),
  becomes an infinity, and stays one when later products would bring it back;
- infinities of both signs give 0. Nothing marks that 0 as wrong.

So the order of the K products changes nothing unless one of them or a partial sum can overflow, even
when large products cancel. That holds for any rounding that looks at one product at a time. It is the
difference from a floating-point accumulator, where a small product is lost beside a large one and
comes back in another order.

What is measured, on one M1 (mil-hwx-compiler #124, receipts/2026-12-23-ane-binary-point): the
overflow rows at B = 20 all come out as above. 158 of 256 random sums overflow at B = 31, and adding
those products in index order gives 158 too (receipts/2026-12-24-wb334-binary-point-audit).

What is not:

- The rounding to a step. On the M2 Max a single product comes out as the nearest multiple of 2^-16
  (receipts/2026-09-30-t6021-accumulator, probe 3; its products were positive, so ties of negative
  ones are an assumption). The M1 loses more than that: 256 products of half a step add up to 0, and
  at B = 4 its error is twice the one of this model. Do not use the model for products near one step
  on an M1.
- Sums of two or more products on the M2 Max. That receipt found no model that gives them bit for bit,
  and it did not try this one.
- Overflow on another chip: the rows above are one M1. ane-native documents the same limit for an M4.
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
    """The value after adding the products in this order: exact, or an infinity after an overflow, or
    0 when infinities of both signs met."""
    total = 0
    for product in products:
        count = steps(product, b)
        if abs(count) >= TOP:
            count = math.inf if count > 0 else -math.inf
        total += count
        if math.isnan(total):
            return Fraction(0)
        if not -TOP <= total < TOP:
            total = math.inf if total > 0 else -math.inf
    return total if isinstance(total, float) else Fraction(total, 2 ** b)


def can_overflow(products, b):
    """True when some order of these products overflows. When False, every order gives one value. When
    True, a result of 0 may be an overflow in both directions."""
    counts = [steps(product, b) for product in products]
    return (sum(c for c in counts if c > 0) >= TOP or sum(c for c in counts if c < 0) < -TOP
            or min(counts, default=0) <= -TOP)
