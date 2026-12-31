"""What the Neural Engine gives for one fp16 matmul output, with B fractional bits in its accumulator.

ane_td_ne.py reads B from a program. `output` gives the fp16 number that the engine gives for the sum
of K products of two fp16 factors, bit for bit:

1. a product counts as 0 when the exponents of its two factors add up to less than -B. A subnormal
   factor counts as -14. So between two normal factors every product under one step of 2^-B is lost,
   and some under two steps;
2. any other product becomes a whole number of steps, the nearest one, ties away from zero. One at or
   beyond 2^(31-B) on either side becomes an infinity;
3. the steps are added exactly, in order. A running sum below -2^(31-B), or at or above 2^(31-B),
   becomes an infinity, and stays one when later products would bring it back;
4. infinities of both signs give 0. Nothing marks that 0 as wrong;
5. the sum is rounded to the nearest fp16 number, ties away from zero.

`kept_products` is line 1. `accumulate` is lines 2 to 4 for products that are given as they are, and
`can_overflow` says whether any order of them overflows.

So the order of the K products changes nothing unless one of them or a partial sum can overflow, even
when large products cancel: lines 1 and 2 look at one product at a time, and line 3 is exact. It is
the difference from a floating-point accumulator, where a small product is lost beside a large one and
comes back in another order. A small product is still lost by line 1, whatever stands beside it.

What is measured:

- Lines 1, 2 and 5: an M1 at B = 4 to 31, and at B = 6 to 22 with new inputs predicted before the
  run, and an M2 Max at B = 16, on saved outputs that include three real Parakeet layers
  (receipts/2026-12-24-ane-accumulator-rule). Its rows.json holds 218 of those outputs. The products
  of the M2 Max rows were positive, so ties of negative ones are an assumption there.
- Lines 3 and 4: one M1 at B = 20 and B = 31 (mil-hwx-compiler,
  receipts/2026-12-23-ane-binary-point). Adding in index order gives the 158 overflows of its random
  row at B = 31; so do 6 percent of random orders (receipts/2026-12-24-wb334-binary-point-audit).

What is not:

- A sum that overflows, and then one product that overflows the other way. Line 4 was seen with one
  product on each side. Here the case gives 0, as adding an infinity to the other one does.
- A sum from 65520 on that the accumulator can still hold, which needs B under 16. `fp16` raises.
- Any B other than 16 on an M2 or later chip, any M3 or later chip, convolutions and int8 kernels.
  ane-native documents the same overflow limit for an M4.
- More than 512 products on H13. mil-hwx-compiler splits such a sum into parts. Each part is one sum
  as above, and the parts are then added as fp16 numbers. A small product beside a large one of
  another part is lost there, and B does not change that.
"""
import math
import operator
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
    0 when infinities of both signs met. All products must be finite; `kept_products` is not applied."""
    total = 0
    for product in products:
        count = steps(product, b)
        if abs(count) >= TOP:
            count = math.inf if count > 0 else -math.inf
        total += count
        # Opposite infinities leave a sticky NaN, but the remaining products still need validation.
        if total >= TOP:
            total = math.inf
        elif total < -TOP:
            total = -math.inf
    if math.isnan(total):
        return Fraction(0)
    return total if isinstance(total, float) else Fraction(total, 2 ** b)


def can_overflow(products, b):
    """True when some order of these products overflows. When False, every order gives one value. When
    True, a result of 0 may be an overflow in both directions."""
    counts = [steps(product, b) for product in products]
    return (sum(c for c in counts if c > 0) >= TOP or sum(c for c in counts if c < 0) < -TOP
            or min(counts, default=0) <= -TOP)


def exponent(factor):
    """The exponent the engine counts for an fp16 factor: -14 for a subnormal one."""
    try:
        same = struct.unpack("<e", struct.pack("<e", factor))[0] == factor
    except OverflowError:
        same = False
    if not same or math.isinf(factor):
        raise ValueError(f"{factor} is not a finite fp16 number")
    return max(math.frexp(factor)[1] - 1, -14)


def kept_products(left, right, b):
    """left[k] * right[k], in order and exact, without the products the engine counts as 0: those
    whose factors' exponents add up to less than -b, and those with a factor of 0."""
    products = []
    for x, y in zip(left, right, strict=True):
        if exponent(x) + exponent(y) >= -b and x and y:
            # Widen before multiplying: an fp16 array scalar would round or overflow here.
            products.append(float(x) * float(y))  # exact: two significands of 11 bits
    return products


def fp16(value):
    """The nearest fp16 number, ties away from zero, as the engine rounds its outputs. A finite value
    from 65520 on raises OverflowError: what the engine gives there was not measured."""
    try:
        even = struct.unpack("<e", struct.pack("<e", value))[0]
    except OverflowError:
        raise OverflowError(f"{value} is beyond fp16, and what the engine gives there was not measured") from None
    other = 2 * value - even  # as far from the value, on its other side: an fp16 number only in a tie
    if abs(even) < abs(other) <= 65504 and struct.unpack("<e", struct.pack("<e", other))[0] == other:
        return other
    return even


def output(left, right, b=16):
    """What the engine gives for the sum of left[k] * right[k], both fp16, with b fractional bits: an
    fp16 number or an infinity. The compiler takes 4 to 31 for b."""
    try:
        b = operator.index(b)
    except TypeError:
        raise ValueError(f"{b!r} is not a binary point the compiler takes (whole numbers from 4 to 31)") from None
    if not 4 <= b <= 31:
        raise ValueError(f"{b} is not a binary point the compiler takes (4 to 31)")
    return fp16(float(accumulate(kept_products(left, right, b), b)))

# [g14 gate demo] scratch edit of a watched numerics surface WITHOUT refreshing the
# Coreglass bundle, to prove the coreglass-numerics-spec CI job fails stale PRs.
# Demo PR: close without merging.
