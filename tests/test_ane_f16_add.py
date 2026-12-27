"""CPU tests for tools/ane_f16_add.h, the fp16 add reference the ANE tools share.

The header is the arithmetic every fp16 receipt is checked against: it adds in
fp16 with ties rounded away from zero, because on the proven run every mismatch
against a round-to-nearest-even reference was an exact half-ulp tie. Nothing in
the tree exercised it directly: only the C tools include it. A change to its
rounding tail, its subnormal quantum or its overflow edge silently moves every
receipt that compares against it, so this suite pins those edges.

No ANE, no device, no dispatch. The suite compiles tests/ane_f16_add_harness.c,
which includes the header and answers cases on stdin, and checks it against
hand-derived values and against an independent integer model of the same rule.
"""

import math
import random
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "tests" / "ane_f16_add_harness.c"

# Every finite fp16 value is an integer number of 2^-24 quanta.
QUANTUM = -24
SIGN = 0x8000
INF = 0x7C00
CANONICAL_NAN = 0x7E00


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    """The compiled harness, or a skip when the host has no C compiler."""
    cc = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if cc is None:
        pytest.skip("no C compiler available")
    binary = tmp_path_factory.mktemp("ane-f16-add") / "ane_f16_add_harness"
    subprocess.run(
        [cc, "-O2", "-I", str(ROOT / "tools"), "-o", str(binary), str(HARNESS), "-lm"],
        check=True,
    )
    return binary


def ask(harness, cases):
    """Run `cases` (one harness line each) and return the output lines."""
    payload = "".join(f"{case}\n" for case in cases)
    done = subprocess.run(
        [str(harness)], input=payload, capture_output=True, text=True, check=True
    )
    lines = done.stdout.splitlines()
    assert len(lines) == len(cases)
    return lines


def adds(harness, pairs):
    return [int(line, 16) for line in ask(harness, [f"a {a:04x} {b:04x}" for a, b in pairs])]


# --------------------------------------------------------------------------------------
# An independent model of the same rule, in integers: fp16 add, ties away from zero.
# --------------------------------------------------------------------------------------


def decode(bits):
    """(kind, sign, quanta) with kind in finite, inf, nan and value = sign * quanta * 2^-24."""
    sign = -1 if bits & SIGN else 1
    exponent = (bits >> 10) & 0x1F
    mantissa = bits & 0x3FF
    if exponent == 0x1F:
        return ("nan" if mantissa else "inf", sign, 0)
    if exponent == 0:
        return ("finite", sign, mantissa)
    return ("finite", sign, (1024 + mantissa) << (exponent - 1))


def encode(sign, quanta):
    """Round |quanta| to fp16, ties away from zero, and return the bits."""
    sign_bit = SIGN if sign < 0 else 0
    if quanta == 0:
        return sign_bit
    magnitude = abs(quanta)
    if magnitude < 1024:
        # Below the min normal 2^-14 the quantum is 2^-24, so there is nothing to round.
        return sign_bit | magnitude
    exponent = magnitude.bit_length() - 1 + QUANTUM
    ulp = 1 << (exponent + 14)  # the binade's ulp, in quanta
    steps, remainder = divmod(magnitude, ulp)
    if remainder * 2 >= ulp:  # a tie, or above it: away from zero
        steps += 1
    rounded = steps * ulp
    if rounded >> (exponent + 1 - QUANTUM):  # the rounding carried into the next binade
        exponent += 1
    if exponent > 15:
        return sign_bit | INF
    return sign_bit | ((exponent + 15) << 10) | ((rounded >> (exponent + 14)) - 1024)


def model_add(first, second):
    kind_a, sign_a, quanta_a = decode(first)
    kind_b, sign_b, quanta_b = decode(second)
    if "nan" in (kind_a, kind_b):
        return CANONICAL_NAN
    if kind_a == "inf" and kind_b == "inf":
        if sign_a != sign_b:
            return CANONICAL_NAN
        return SIGN | INF if sign_a < 0 else INF
    if kind_a == "inf":
        return SIGN | INF if sign_a < 0 else INF
    if kind_b == "inf":
        return SIGN | INF if sign_b < 0 else INF
    total = sign_a * quanta_a + sign_b * quanta_b
    if total == 0:
        # Only -0 + -0 keeps the sign; every other exact zero is +0.
        return SIGN if (first == SIGN and second == SIGN) else 0
    return encode(-1 if total < 0 else 1, abs(total))


# --------------------------------------------------------------------------------------
# The edges, with values derived by hand from the rule.
# --------------------------------------------------------------------------------------


def test_exact_ties_round_away_from_zero(harness):
    # 1.0 + 2^-11 is exactly half an ulp above 1.0. Round-to-nearest-even keeps
    # 1.0 (0x3c00); the hardware-proven rule goes to 0x3c01.
    assert adds(harness, [(0x3C00, 0x1000)]) == [0x3C01]
    # The same tie on the negative side goes away from zero too, to 0xbc01.
    assert adds(harness, [(0xBC00, 0x9000)]) == [0xBC01]
    # Just under the tie stays on the grid: 1.0 + 2^-12 is a quarter ulp.
    assert adds(harness, [(0x3C00, 0x0800)]) == [0x3C00]
    # A tie in the top binade of the mantissa: 1.5 + 2^-11 rounds up to 1.5 + 2^-10.
    assert adds(harness, [(0x3E00, 0x1000)]) == [0x3E01]


def test_tie_at_a_binade_edge_carries_into_the_next_binade(harness):
    # 0x3fff is 1.99951171875; adding half an ulp (2^-11) ties and carries to 2.0.
    assert adds(harness, [(0x3FFF, 0x1000)]) == [0x4000]
    # The negative mirror carries to -2.0.
    assert adds(harness, [(0xBFFF, 0x9000)]) == [0xC000]


def test_overflow_becomes_infinity(harness):
    # The largest finite fp16 added to itself overflows.
    assert adds(harness, [(0x7BFF, 0x7BFF)]) == [INF]
    assert adds(harness, [(0xFBFF, 0xFBFF)]) == [SIGN | INF]
    # 65504 + 32 is 65536, one ulp past the largest finite value.
    assert adds(harness, [(0x7BFF, 0x5000)]) == [INF]
    # 65504 + 16 ties up to 65536, so it overflows as well.
    assert adds(harness, [(0x7BFF, 0x4C00)]) == [INF]
    # One ulp below the tie stays finite: 65504 + 8 is 65512, inside the top binade.
    assert adds(harness, [(0x7BFF, 0x4A00)]) == [0x7BFF]
    # A cancelled overflow is finite again: 65504 + (-65504) is exactly zero.
    assert adds(harness, [(0x7BFF, 0xFBFF)]) == [0x0000]


def test_infinity_and_nan_inputs(harness):
    # inf + finite and finite + inf keep the infinity, with its sign.
    assert adds(harness, [(0x7C00, 0x3C00)]) == [INF]
    assert adds(harness, [(0x3C00, 0xFC00)]) == [SIGN | INF]
    # inf + inf is inf; inf - inf is the canonical quiet NaN.
    assert adds(harness, [(0x7C00, 0x7C00)]) == [INF]
    assert adds(harness, [(0x7C00, 0xFC00)]) == [CANONICAL_NAN]
    # Every NaN payload comes out as the canonical quiet NaN, whatever the other operand.
    assert adds(harness, [(0x7E00, 0x3C00)]) == [CANONICAL_NAN]
    assert adds(harness, [(0x3C00, 0x7E00)]) == [CANONICAL_NAN]
    assert adds(harness, [(0x7C01, 0x3C00)]) == [CANONICAL_NAN]
    assert adds(harness, [(0xFE00, 0xFC00)]) == [CANONICAL_NAN]


def test_signed_zero(harness):
    # -0 + -0 keeps the sign; every other exact zero is +0.
    assert adds(harness, [(0x8000, 0x8000)]) == [0x8000]
    assert adds(harness, [(0x8000, 0x0000)]) == [0x0000]
    assert adds(harness, [(0x0000, 0x8000)]) == [0x0000]
    assert adds(harness, [(0x0000, 0x0000)]) == [0x0000]
    # A cancelled nonzero pair is +0, not -0.
    assert adds(harness, [(0x3C00, 0xBC00)]) == [0x0000]
    # A subnormal sum keeps the sign of the nonzero operand.
    assert adds(harness, [(0x8001, 0x8001)]) == [0x8002]


def test_subnormal_quantum_and_the_min_normal_edge(harness):
    # The subnormal quantum is 2^-24: one step plus one step is two steps.
    assert adds(harness, [(0x0001, 0x0001)]) == [0x0002]
    # The largest subnormal plus one quantum is exactly the min normal.
    assert adds(harness, [(0x03FF, 0x0001)]) == [0x0400]
    # The largest subnormal plus the smallest subnormal that is not one quantum
    # stays subnormal.
    assert adds(harness, [(0x03FE, 0x0001)]) == [0x03FF]
    # Min normal plus min normal doubles; min normal minus one quantum is subnormal.
    assert adds(harness, [(0x0400, 0x0400)]) == [0x0800]
    assert adds(harness, [(0x0400, 0x8001)]) == [0x03FF]
    # A sum of two fp16 values is always a whole number of quanta, so no tie can
    # occur below the min normal: the largest subnormal plus half a quantum
    # cannot be built from two fp16 operands.
    assert adds(harness, [(0x03FF, 0x0000)]) == [0x03FF]


def test_to_f64_is_exact_for_every_kind(harness):
    finite = [0x0000, 0x8000, 0x0001, 0x8001, 0x03FF, 0x0400, 0x3C00, 0xBC00, 0x7BFF, 0xFBFF]
    lines = ask(harness, [f"f {bits:04x}" for bits in finite])
    for bits, line in zip(finite, lines):
        kind, sign, quanta = decode(bits)
        assert kind == "finite"
        expected = Fraction(sign * quanta, 1 << -QUANTUM)
        value = float.fromhex(line)
        assert Fraction(value) == expected, (
            f"0x{bits:04x} decoded as {line}, expected {expected}"
        )
        # The sign of a zero survives the decode, which the Fraction cannot show.
        assert math.copysign(1.0, value) == sign, f"0x{bits:04x} lost the sign of zero"
    # Infinities and NaN decode to the C values of the same names.
    assert ask(harness, ["f 7c00", "f fc00", "f 7e00"]) == ["inf", "-inf", "nan"]


# --------------------------------------------------------------------------------------
# The same rule against an independent model, over the edges and over a seeded sample.
# --------------------------------------------------------------------------------------

EDGE_VALUES = [
    0x0000, 0x8000, 0x0001, 0x8001, 0x0002, 0x03FE, 0x03FF, 0x83FF, 0x0400, 0x8400,
    0x0401, 0x0800, 0x1000, 0x9000, 0x2000, 0x2AAA, 0x3555, 0x3BFF, 0x3C00, 0xBC00,
    0x3C01, 0x3E00, 0x3FFF, 0xBFFF, 0x4000, 0xC000, 0x4A00, 0x4C00, 0x5400, 0x7BFE,
    0x7BFF, 0xFBFF, 0x7C00, 0xFC00, 0x7C01, 0x7E00, 0xFE00,
]


def test_reference_matches_the_model_on_every_edge_pair(harness):
    pairs = [(a, b) for a in EDGE_VALUES for b in EDGE_VALUES]
    got = adds(harness, pairs)
    wrong = [
        (a, b, actual, model_add(a, b))
        for (a, b), actual in zip(pairs, got)
        if actual != model_add(a, b)
    ]
    assert not wrong, "reference and model disagree: " + ", ".join(
        f"0x{a:04x}+0x{b:04x} -> 0x{actual:04x}, model 0x{expected:04x}"
        for a, b, actual, expected in wrong[:8]
    )


def test_reference_matches_the_model_on_a_seeded_sample(harness):
    rng = random.Random(0xF16ADD)
    pairs = [(rng.getrandbits(16), rng.getrandbits(16)) for _ in range(20_000)]
    got = adds(harness, pairs)
    wrong = [
        (a, b, actual, model_add(a, b))
        for (a, b), actual in zip(pairs, got)
        if actual != model_add(a, b)
    ]
    assert not wrong, "reference and model disagree: " + ", ".join(
        f"0x{a:04x}+0x{b:04x} -> 0x{actual:04x}, model 0x{expected:04x}"
        for a, b, actual, expected in wrong[:8]
    )


def test_model_and_reference_agree_that_ties_are_not_round_to_nearest_even(harness):
    """The reason this reference exists: an even-rounding model gets these wrong."""
    ties = [(0x3C00, 0x1000), (0xBC00, 0x9000), (0x3E00, 0x1000)]
    got = adds(harness, ties)
    even = [0x3C00, 0xBC00, 0x3E00]  # what round-to-nearest-even would return
    assert got != even
    assert got == [model_add(a, b) for a, b in ties]
