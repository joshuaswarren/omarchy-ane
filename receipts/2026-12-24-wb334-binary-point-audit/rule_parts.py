#!/usr/bin/env python3
"""Which lines of the accumulator rule the checked-in outputs can tell from another rule. No device, no numpy.

The 218 outputs of receipts/2026-12-24-ane-accumulator-rule/rows.json, 96 of an M1 and 122 of an M2 Max, against
`output` of tools/ane_accumulator.py with one line changed at a time. A line that every row agrees with either way is
held by the receipt's full counts only, which are not in this repository.
"""
import json
import math
import struct
import sys
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import ane_accumulator as acc


def halves(text):
    return list(struct.unpack(f"<{len(text) // 4}e", bytes.fromhex(text)))


def to_even(value):
    return struct.unpack("<e", struct.pack("<e", value))[0]


def whole(product, b, ties):
    scaled = abs(Fraction(product)) * 2 ** b
    count = math.floor(scaled)
    rest = scaled - count
    if ties != "cut" and (rest > Fraction(1, 2) or rest == Fraction(1, 2) and (ties == "away" or count % 2)):
        count += 1
    return -count if product < 0 else count


def rule(left, right, b, step_1=True, subnormal=-14, product_ties="away", sum_ties="away"):
    total = 0
    for x, y in zip(left, right):
        exponents = max(math.frexp(x)[1] - 1, subnormal) + max(math.frexp(y)[1] - 1, subnormal)
        if x and y and (exponents >= -b or not step_1):
            total += whole(x * y, b, product_ties)
    value = math.ldexp(total, -b)
    return acc.fp16(value) if sum_ties == "away" else to_even(value)


VARIANTS = (("the rule", {}), ("no product is lost (step 1 left out)", {"step_1": False}),
            ("a subnormal factor counts as -15", {"subnormal": -15}), ("a subnormal factor counts as its own exponent", {"subnormal": -99}),
            ("a product tie goes to the even step", {"product_ties": "even"}), ("a product is cut toward zero", {"product_ties": "cut"}),
            ("a tie of the sum goes to the even fp16 number", {"sum_ties": "even"}))


def main():
    rows = json.loads((ROOT / "receipts/2026-12-24-ane-accumulator-rule/rows.json").read_text())
    x, weights = halves(rows["m1"]["x"]), [halves(row) for row in rows["m1"]["w"]]
    m1 = [(x, row, int(b), out) for b, outs in rows["m1"]["out"].items() for row, out in zip(weights, halves(outs))]
    m2 = [(halves(left), halves(right), 16, halves(out)[0]) for left, right, out in rows["m2_max"]]
    assert all(acc.output(left, right, b) == out for left, right, b, out in m1 + m2)
    print(f"rule | M1, of {len(m1)} | M2 Max, of {len(m2)}")
    for name, change in VARIANTS:
        print(f"{name} | {sum(rule(left, right, b, **change) == out for left, right, b, out in m1)} | "
              f"{sum(rule(left, right, b, **change) == out for left, right, b, out in m2)}")


if __name__ == "__main__":
    main()
