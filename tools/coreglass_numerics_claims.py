#!/usr/bin/env python3
"""Extract the repo's ANE numerics and rounding claims as Coreglass spec evidence.

The output is a coreglass/spec-evidence/v1 file whose observations are judged
by `coreglass check-specs evidence.json --specs <coreglass>/specs` against the
`numerics` pack in joshuaswarren/coreglass, which CI runs in
.github/workflows/coreglass-numerics-spec.yml. The ANE numerics/rounding
bundle — tools/ane_accumulator.py, its measured receipt, the fp16 add
reference and the binary-point/overflow docs — is the surface this gate pins:
a PR that removes a bundle file fails the extractor with a named file, and a
PR that moves the bundle's claims away from the pinned pack fails check-specs
with a named invariant, so numerics cannot drift in either repo without CI
going red.

What the observations claim:

- RND-ANE-ACCUMULATOR (fixed-point): the binary points the model and its
  tests pin, each with the largest sum that does not overflow at that B. The
  B bounds are read from `output` in tools/ane_accumulator.py and the
  parametrized B values of tests/test_ane_accumulator.py; an observation at a
  B the pack does not allow is the named refusal. The sum is the largest one
  the pack's symmetric bound accepts; the measured asymmetric lower bound
  (a running sum may reach -2^31 steps) is this repo's refinement and stays
  in the docs.
- NUM-ULP-ACCURACY (ulp): the model's outputs against the 218 measured M1 and
  M2 Max outputs in receipts/2026-12-24-ane-accumulator-rule/rows.json. The
  replay is bit-exact today, well inside the pack's 1 ULP; a model change
  that moves any output further, or to an infinity, fails with the row named.
- RND-F16-NEAREST-EVEN / RND-F32-NEAREST-EVEN (rounding): the storage
  rounding of the repo's reference fixtures — struct `<e`/`<f`, the baseline
  tools/ane_accumulator.py itself calls the even one — at ties and subnormal
  edges. The device add rounds ties away from zero (ane_f16_add.h) and is
  deliberately not evidence here: the pack leaves the product tie direction
  open. An overflow edge has no storage vector for the same reason struct
  refuses to pack one.

Standard library only. Fails closed: a missing bundle file, an unreadable
receipt or an unexpected claim count is an error, not a silent skip.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import struct
import sys
from fractions import Fraction
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

# The numerics/rounding bundle this gate pins. A PR that deletes or renames
# one of these fails here with the file named.
BUNDLE_FILES = (
    "tools/ane_accumulator.py",
    "tools/ane_f16_add.h",
    "tools/ane_td_ne.py",
    "tests/test_ane_accumulator.py",
    "tests/test_ane_f16_add.py",
    "tests/ane_f16_add_harness.c",
    "docs/ane-binary-point.md",
    "docs/ane-accumulator-overflow.md",
    "receipts/2026-12-24-ane-accumulator-rule/rows.json",
)
ROWS_PATH = REPO / "receipts/2026-12-24-ane-accumulator-rule/rows.json"

# `output` refuses any B outside this pair; a PR that widens it past the
# pack's B_MAX (or below B_MIN) is judged out of bound by check-specs.
BOUNDS_RE = re.compile(r"if not (\d+) <= b <= (\d+):")
# The accumulator counts in steps of 2^-B up to TOP = 1 << 31.
TOP_RE = re.compile(r"^TOP = 1 << (\d+)", re.MULTILINE)
# Every `@pytest.mark.parametrize("b", [...])` line of the model's tests, in
# file order:
TEST_B_RE = re.compile(r'@pytest\.mark\.parametrize\("b", \[([0-9, ]+)\]\)')

# A legitimate numerics revision bumps these in the same change, like
# DT_CHIP_MAP in the hardware extractor (review finding on PR #1011: a pure
# contradiction check never notices a fact that disappeared).
EXPECTED_TEST_B_LINES = ((4, 16, 20, 31), (4, 16, 31))
EXPECTED_M1_B_KEYS = (6, 10, 14, 16, 18, 22)
EXPECTED_M1_ROWS = 16
EXPECTED_M2_CASES = 122

# Reference-fixture storage edges: ties, subnormals, negatives. Exact hex
# floats, so no double rounding happens on the way in.
F16_STORAGE_VECTORS = (
    ("0x1.002p+0", "0x3c00"),
    ("0x1.0020000000001p+0", "0x3c01"),
    ("-0x1.006p+0", "0xbc02"),
    ("0x1p-25", "0x0000"),
    ("0x1.0000000000001p-25", "0x0001"),
    ("0x1.8p-24", "0x0002"),
)
F32_STORAGE_VECTORS = (
    ("0x1.000001p+0", "0x3f800000"),
    ("0x1.000003p+0", "0x3f800002"),
    ("0x1.000001p+24", "0x4b800000"),
    ("0x1p-150", "0x00000000"),
    ("0x1.8p-149", "0x00000002"),
)
# 4 fixed-point + 7 ulp + 6 f16 + 5 f32.
EXPECTED_OBSERVATIONS = 22


class ExtractError(Exception):
    """A named refusal: the bundle state is not extractable, so no claims."""


def check_bundle(repo: Path = REPO) -> None:
    """Every bundle file must be there; name the first one that is not."""
    for rel in BUNDLE_FILES:
        if not (repo / rel).is_file():
            raise ExtractError(f"numerics bundle file missing: {rel}")


def parse_bounds(text: str) -> tuple[int, int]:
    found = BOUNDS_RE.findall(text)
    if len(found) != 1:
        raise ExtractError(
            f"expected exactly one `if not <b_min> <= b <= <b_max>:` in "
            f"tools/ane_accumulator.py, found {len(found)}")
    b_min, b_max = int(found[0][0]), int(found[0][1])
    if b_min > b_max:
        raise ExtractError(f"binary point bounds are inverted: {b_min} > {b_max}")
    return b_min, b_max


def parse_top(text: str) -> int:
    found = TOP_RE.findall(text)
    if len(found) != 1:
        raise ExtractError(
            "expected exactly one `TOP = 1 << <exponent>` in "
            "tools/ane_accumulator.py, found " + str(len(found)))
    return int(found[0])


def parse_test_b_points(text: str) -> tuple[int, ...]:
    """Every B the model's tests pin, combined; the pinned lines must match exactly."""
    found = TEST_B_RE.findall(text)
    lines = tuple(
        tuple(int(part.strip()) for part in entry.split(",")) for entry in found)
    if lines != EXPECTED_TEST_B_LINES:
        raise ExtractError(
            "the model's tests pin B in "
            + "; ".join("[" + ", ".join(str(v) for v in line) + "]" for line in lines)
            + "; expected "
            + "; ".join("[" + ", ".join(str(v) for v in line) + "]" for line in EXPECTED_TEST_B_LINES)
            + " (a legitimate numerics revision bumps EXPECTED_TEST_B_LINES in "
            "the same change)")
    return tuple(sorted({value for line in lines for value in line}))


def load_model(repo: Path = REPO):
    path = repo / "tools" / "ane_accumulator.py"
    spec = importlib.util.spec_from_file_location("ane_accumulator", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def halves(text: str) -> list[float]:
    """An hex buffer of little-endian fp16, as doubles. Every fp16 value is one."""
    if len(text) % 4:
        raise ExtractError(f"rows.json buffer is {len(text)} chars, not a whole fp16 count")
    return list(struct.unpack(f"<{len(text) // 4}e", bytes.fromhex(text)))


def fixed_point_claims(b_points: set[int], top: int) -> list[dict]:
    """(B, largest non-overflowing sum) for every binary point the bundle pins."""
    claims = []
    for b in sorted(b_points):
        claims.append({
            "invariant": "RND-ANE-ACCUMULATOR",
            "b": b,
            "sum": float(Fraction(2 ** top - 1, 2 ** b)),
            "note": f"the largest sum tools/ane_accumulator.py counts without "
                    f"overflow at B={b}",
        })
    return claims


def measured_claims(model, rows: dict) -> list[dict]:
    """The model's outputs against the 218 measured ones, as ulp observations."""
    if rows.get("schema") != "ane-accumulator-rows/1":
        raise ExtractError(f"rows.json schema is {rows.get('schema')!r}; expected "
                           "ane-accumulator-rows/1")
    m1 = rows.get("m1")
    if not isinstance(m1, dict) or "x" not in m1 or "w" not in m1 or "out" not in m1:
        raise ExtractError("rows.json has no m1 x/w/out replay")
    weights = [halves(row) for row in m1["w"]]
    if len(weights) != EXPECTED_M1_ROWS:
        raise ExtractError(f"m1 has {len(weights)} weight rows, expected {EXPECTED_M1_ROWS}; "
                           "a legitimate receipt revision bumps EXPECTED_M1_ROWS")
    x = halves(m1["x"])
    b_keys = tuple(sorted(int(key) for key in m1["out"]))
    if b_keys != EXPECTED_M1_B_KEYS:
        raise ExtractError(
            "m1 replays B = " + ", ".join(str(b) for b in b_keys)
            + f"; expected {', '.join(str(b) for b in EXPECTED_M1_B_KEYS)}")
    claims = []
    for key, text in m1["out"].items():
        b = int(key)
        measured = halves(text)
        if len(measured) != len(weights):
            raise ExtractError(f"m1 B={b} has {len(measured)} outputs for "
                               f"{len(weights)} weight rows")
        claims.append({
            "invariant": "NUM-ULP-ACCURACY",
            "dtype": "f16",
            "candidate": [float(model.output(x, row, b)) for row in weights],
            "reference": measured,
            "note": f"tools/ane_accumulator.py output against the measured M1 "
                    f"rows at B={b} (receipts/2026-12-24-ane-accumulator-rule)",
        })
    cases = rows.get("m2_max")
    if not isinstance(cases, list) or len(cases) != EXPECTED_M2_CASES:
        raise ExtractError(f"m2_max has "
                           f"{len(cases) if isinstance(cases, list) else 'no'} cases, "
                           f"expected {EXPECTED_M2_CASES}")
    triples = []
    for case in cases:
        if not isinstance(case, list) or len(case) != 3:
            raise ExtractError("an m2_max case is not a [p, v, out] triple")
        triples.append(tuple(halves(part) for part in case))
    claims.append({
        "invariant": "NUM-ULP-ACCURACY",
        "dtype": "f16",
        "candidate": [float(model.output(p, v)) for p, v, _ in triples],
        "reference": [out[0] for _, _, out in triples],
        "note": "tools/ane_accumulator.py output against the measured M2 Max "
                "single-product rows at B=16 (receipts/2026-12-24-ane-accumulator-rule)",
    })
    return claims


def storage_claims() -> list[dict]:
    """Reference-fixture storage: struct `<e`/`<f`, nearest-even, at the edges."""
    claims = []
    for invariant, fmt, pack, unpack, vectors in (
        ("RND-F16-NEAREST-EVEN", "f16", "<e", "<H", F16_STORAGE_VECTORS),
        ("RND-F32-NEAREST-EVEN", "f32", "<f", "<I", F32_STORAGE_VECTORS),
    ):
        for input_text, want in vectors:
            value = float.fromhex(input_text)
            bits = struct.unpack(unpack, struct.pack(pack, value))[0]
            if bits != int(want, 16):
                raise ExtractError(
                    f"{input_text} stores as {bits:#x} through struct "
                    f"{pack}, not {want}; the fixture convention moved")
            claims.append({
                "invariant": invariant,
                "input": input_text,
                "bits": want,
                "note": f"struct {pack} storage of the reference fixtures; the "
                        "device add itself rounds ties away (ane_f16_add.h)",
            })
    return claims


def build_claims(repo: Path = REPO) -> dict:
    check_bundle(repo)
    model_text = (repo / "tools" / "ane_accumulator.py").read_text(encoding="utf-8")
    test_text = (repo / "tests" / "test_ane_accumulator.py").read_text(encoding="utf-8")
    b_min, b_max = parse_bounds(model_text)
    top = parse_top(model_text)
    test_b = parse_test_b_points(test_text)
    rows = json.loads(ROWS_PATH.read_text(encoding="utf-8"))
    model = load_model(repo)

    observations = (
        fixed_point_claims({b_min, b_max, *test_b}, top)
        + measured_claims(model, rows)
        + storage_claims()
    )
    for claim in observations:
        if claim["invariant"] not in (
            "RND-ANE-ACCUMULATOR", "NUM-ULP-ACCURACY",
            "RND-F16-NEAREST-EVEN", "RND-F32-NEAREST-EVEN",
        ):
            raise ExtractError(f"internal: unknown invariant {claim['invariant']!r}")
    observations.sort(key=lambda claim: claim["invariant"])
    if len(observations) != EXPECTED_OBSERVATIONS:
        raise ExtractError(
            f"extracted {len(observations)} numerics claims, expected "
            f"{EXPECTED_OBSERVATIONS}; a bundle file, a receipt row or a "
            "pinned B went missing (or a legitimate revision needs "
            "EXPECTED_OBSERVATIONS bumped)")
    return {
        "schema": "coreglass/spec-evidence/v1",
        "note": "Claims of the omarchy-ane ANE numerics/rounding bundle, "
                "judged against the pinned `numerics` pack.",
        "observations": observations,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, help="write the evidence JSON here (default stdout)")
    args = parser.parse_args(argv)
    try:
        claims = build_claims()
    except ExtractError as e:
        print(f"coreglass_numerics_claims: {e}", file=sys.stderr)
        return 2
    text = json.dumps(claims, indent=1, sort_keys=True) + "\n"
    if args.out is not None:
        args.out.write_text(text, encoding="utf-8")
        print(f"coreglass_numerics_claims: {len(claims['observations'])} observations "
              f"-> {args.out}", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
