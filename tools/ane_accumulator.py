"""What the Neural Engine gives for one fp16 matmul output, with B fractional bits in its accumulator.

ane_td_ne.py reads B from a program. `output` gives the fp16 number that the engine gives for a sum
of K products, bit for bit:

- a product counts as 0 when the exponents of its two factors add up to less than -B. So products
  under one step of 2^-B are lost, and some between one and two steps. A subnormal factor counts as -14;
- any other product is rounded to the nearest step, ties away from zero, and then added exactly;
- a partial sum below -2^(31-B), or at or above 2^(31-B), overflows. The output is then an infinity,
  also when later products bring the sum back. One product of -2^(31-B) is an infinity too;
- when single products overflow in both directions, the output is 0, and nothing marks it;
- the sum is rounded to the nearest fp16 number, ties away from zero.

Measured (receipts/2026-12-24-ane-accumulator-rule): an M1 at B = 4 to 31, where new inputs were
predicted before the run, and an M2 Max at B = 16, on saved outputs that include three real Parakeet
layers. The overflow rows on one M1 at B = 20 and B = 31 come out as above too (mil-hwx-compiler #124,
receipts/2026-12-23-ane-binary-point, receipts/2026-12-24-wb334-binary-point-audit). The two overflow
rules were seen on the M1 only. Other chips, convolutions and int8 kernels were not tested, and the
M2 Max receipt's products were positive, so ties of negative ones are an assumption.

`accumulate` and `can_overflow` take exact products, without the first line. They say when the order
of the K products can matter: only when one of them or a partial sum can overflow, even when large
products cancel. That holds for any rounding that looks at one product at a time. It is the
difference from a floating-point accumulator, where a small product is lost beside a large one and
comes back in another order.
"""
import math
import struct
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


def fp16(value):
    """The nearest fp16 number, ties away from zero, as the engine rounds its outputs. A value from 65520
    on raises OverflowError: what the engine gives there was not measured."""
    even = struct.unpack("<e", struct.pack("<e", value))[0]
    other = 2 * value - even  # as far from the value, on its other side: an fp16 number only in a tie
    if abs(even) < abs(other) <= 65504 and struct.unpack("<e", struct.pack("<e", other))[0] == other:
        return other
    return even


def output(left, right, b=16):
    """What the engine gives for the sum of left[k] * right[k], both fp16, with b fractional bits."""
    def exponent(factor):
        return max(math.frexp(factor)[1] - 1, -14)

    terms = [steps(x * y, b) for x, y in zip(left, right, strict=True)
             if x and y and exponent(x) + exponent(y) >= -b]
    if any(term >= TOP for term in terms) and any(term <= -TOP for term in terms):
        return 0.0
    total = 0
    for term in terms:
        total += term
        if abs(term) >= TOP or not -TOP <= total < TOP:
            return math.copysign(math.inf, term)
    return fp16(math.ldexp(total, -b))
