#!/usr/bin/env python3
"""Extract the repo's machine-readable ANE numerics and rounding facts as spec evidence.

The output is a coreglass/spec-evidence/v1 file whose observations are judged by
`coreglass check-specs evidence.json --specs <coreglass>/specs` against the `numerics` pack
in joshuaswarren/coreglass ("Bit parity, ULP tolerances and rounding contracts"), which CI
runs in .github/workflows/coreglass-numerics-spec.yml. A measured sum beyond the
accumulator's overflow bound, a binary point outside 4 to 31, or a stored bit pattern that
is not roundTiesToEven is a violation and fails CI, so a numerics fact cannot drift in
either repo without CI going red. To revise a fact: land the revision in the coreglass pack
first, bump COREGLASS_PIN there in the same change.

Scope: the four machine-readable surfaces of the numerics bundle —

- receipts/2026-12-24-ane-accumulator-rule/rows.json  the measured accumulator outputs
  (M1 at six settings, M2 Max probe 3 at B = 16): each output is one `fixed-point`
  observation {b, sum} against RND-ANE-ACCUMULATOR.
- tools/ane_accumulator.py            the model: canonical probes are emitted as
  `fixed-point` observations, and the settings the model takes are checked against the
  compiler's 4 to 31 (a model that takes 3 or 32 is emitted and judged a violation, one
  that refuses a canonical setting is a named refusal).
- tools/ane_td_ne.py                  the MacCfg binary-point field: for every target the
  word that encodes each boundary setting (4, 16, 31) is emitted as a `fixed-point`
  observation, and no encoding may decode outside 4 to 31 without the "no such setting"
  marker.
- tests/fixtures/wb334-binary-point-sweep/binary_point_sweep.json
                                      the compiler-side ANEBinaryPoint sweep the decode
  claims cite as provenance, digest-pinned by its SHA256SUMS.

The pack's rounding contracts are also judged from this checkout: the pinned f16 and f32
vectors are stored here by the platform's roundTiesToEven (struct), the anchor every host
golden and vq3_ane_verify's away step builds on.

Not observed from this repo, on purpose: NUM-BIT-DETERMINISM, NUM-ULP-ACCURACY,
NUM-ULP-BATCH and NUM-KL-TOP-K are policy invariants of coreglass's own gate command, and
RND-BF16-LOW-BITS-CLEAR needs a bf16 surface, which this fp16 repo does not carry. No
device is involved: every observation is measured data, a host model probe or the platform
rounding, all judgeable without a Neural Engine.

Standard library only. Fails closed: a missing or unreadable surface, a digest mismatch, a
truncated receipt or a lost boundary setting is an error, not a silent skip.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import struct
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ane_accumulator as acc
import ane_td_ne as ne

REL_ROWS = "receipts/2026-12-24-ane-accumulator-rule/rows.json"
ROWS = REPO / REL_ROWS
ROWS_SCHEMA = "ane-accumulator-rows/1"
SWEEP_DIR = REPO / "tests" / "fixtures" / "wb334-binary-point-sweep"
SWEEP = SWEEP_DIR / "binary_point_sweep.json"
SWEEP_SUMS = SWEEP_DIR / "SHA256SUMS"

# the settings that bound the field and its default; the compiler takes 4 to 31 and writes 16
CANONICAL_B = (4, 16, 31)

# stored-bit vectors, byte for byte the ones the pack pins (specs/numerics.json at
# COREGLASS_PIN): input as a hexadecimal float | bits. A revision there is copied here.
F16_VECTORS = (
    "0x1.002p+0|0x3c00",
    "0x1.0020000000001p+0|0x3c01",
    "0x1.006p+0|0x3c02",
    "-0x1.006p+0|0xbc02",
    "0x1.ffdffffffffffp+15|0x7bff",
    "0x1.ffep+15|0x7c00",
    "0x1p-25|0x0000",
    "-0x1p-25|0x8000",
    "0x1.0000000000001p-25|0x0001",
    "0x1.8p-24|0x0002",
)
F32_VECTORS = (
    "0x1.000001p+0|0x3f800000",
    "0x1.000003p+0|0x3f800002",
    "0x1.000001p+24|0x4b800000",
    "0x1p-150|0x00000000",
    "0x1.8p-149|0x00000002",
)

# canonical host-model probes: (left, right, b, what). Every expected sum stays inside the
# pack's bound |sum| < 2^(31-B); the values themselves are pinned by tests/test_ane_accumulator.py.
PROBES = (
    ((0.75, -0.75, 0.75), (1.0, 1.0, 1.0), 31,
     "cancel, then one product, at the top setting (sum 3/4)"),
    ((32704.0,), (1.0,), 16,
     "32704, a whole under the closed overflow bound 2^15"),
    ((2.0 ** -10,) * 256, (2.0 ** -10,) * 256, 20,
     "the 256-product grid row an M1 gave at B = 20 (sum 2^-12)"),
    ((512.0, 2.0 ** -8, -512.0), (1.0, 1.0, 1.0), 16,
     "a small product survives large ones that cancel (sum 2^-16)"),
    ((2047.0,), (1.0,), 16, "one product just under a step of the sum bound"),
)

# The gate must not stay green when a surface shrinks: a dropped receipt row, a lost
# target or an edited fixture emits fewer observations and a contradiction check never
# notices (review finding on PR #1011). Pin the counts; a legitimate new row or target
# bumps these constants in the same change, like DT_CHIP_MAP in the hardware gate.
EXPECTED_M1 = 96   # 6 settings x 16 rows of the predicted-before-run M1 receipt
EXPECTED_M2 = 122  # probe 3 of receipts/2026-09-30-t6021-accumulator, saved in September
EXPECTED_DECODE = 18  # 6 targets x the 3 settings that bound the field
EXPECTED_PROBES = len(PROBES)
EXPECTED_ROUNDING = len(F16_VECTORS) + len(F32_VECTORS)
EXPECTED_OBSERVATIONS = EXPECTED_M1 + EXPECTED_M2 + EXPECTED_DECODE + EXPECTED_PROBES + EXPECTED_ROUNDING


class ExtractError(Exception):
    """A named refusal: the repo state is not extractable, so no claims."""


def _halves(text: str, where: str) -> list[float]:
    """The little-endian fp16 values of a hex string of the receipt."""
    if not isinstance(text, str) or len(text) % 4:
        raise ExtractError(f"{where}: {text!r:.40} is not a hex string of whole fp16 values")
    try:
        raw = bytes.fromhex(text)
    except ValueError as e:
        raise ExtractError(f"{where}: {e}") from None
    return list(struct.unpack(f"<{len(raw) // 2}e", raw))


def _fixed_point(b: int, total: float, note: str) -> dict:
    return {"invariant": "RND-ANE-ACCUMULATOR", "b": b, "sum": total, "note": note}


def measured_claims() -> tuple[list[dict], list[dict]]:
    """One observation per output the engines gave, exactly as the receipt holds it.

    Returns the M1 claims and the M2 Max claims separately, for the per-surface counts.
    An infinite output is emitted as it stands: the pack's overflow bound judges it a
    violation. A NaN is refused here — it is not a number the pack can judge.
    """
    if not ROWS.is_file():
        raise ExtractError(f"{REL_ROWS}: the measured accumulator receipt is gone; "
                           "the numerics bundle does not survive without it")
    try:
        doc = json.loads(ROWS.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ExtractError(f"{REL_ROWS}: {e}") from None
    if not isinstance(doc, dict) or doc.get("schema") != ROWS_SCHEMA:
        raise ExtractError(f"{REL_ROWS}: expected an object with schema {ROWS_SCHEMA}")
    claims: list[dict] = []
    m2_claims: list[dict] = []

    m1 = doc.get("m1")
    if not isinstance(m1, dict) or not {"x", "w", "out"} <= set(m1):
        raise ExtractError(f"{REL_ROWS}: m1 needs x, w and out")
    x = _halves(m1["x"], f"{REL_ROWS} m1 x")
    weights = [_halves(row, f"{REL_ROWS} m1 w") for row in m1["w"]]
    if not weights or any(len(row) != len(x) for row in weights):
        raise ExtractError(f"{REL_ROWS}: every m1 w row must hold {len(x)} factors like x")
    out = m1["out"]
    if not isinstance(out, dict):
        raise ExtractError(f"{REL_ROWS}: m1 out must map a setting to the measured outputs")
    for b in sorted(out, key=lambda text: (len(text), text)):
        if not str(b).isdigit():
            raise ExtractError(f"{REL_ROWS}: m1 out key {b!r} is not a setting")
        got = _halves(out[b], f"{REL_ROWS} m1 out[{b}]")
        if len(got) != len(weights):
            raise ExtractError(f"{REL_ROWS}: m1 out[{b}] holds {len(got)} outputs for "
                               f"{len(weights)} rows; a row went missing")
        for i, value in enumerate(got):
            if math.isnan(value):
                raise ExtractError(f"{REL_ROWS}: m1 out[{b}] row {i} is NaN; "
                                   "a measured output is a number or an infinity")
            claims.append(_fixed_point(int(b), value,
                                       f"{REL_ROWS} m1 B={b} row {i}: x @ w[{i}] ({len(x)} products), measured"))

    m2 = doc.get("m2_max")
    if not isinstance(m2, list):
        raise ExtractError(f"{REL_ROWS}: m2_max needs its saved probe rows")
    for i, case in enumerate(m2):
        if not isinstance(case, list) or len(case) != 3:
            raise ExtractError(f"{REL_ROWS}: m2_max case {i} holds left, right and output")
        left, right, got = (_halves(part, f"{REL_ROWS} m2_max case {i}") for part in case)
        if len(left) != len(right) or len(left) not in (1, 2) or len(got) != 1:
            raise ExtractError(f"{REL_ROWS}: m2_max case {i} is one or two products and one output, "
                               f"not {len(left)}/{len(right)}/{len(got)} values")
        if math.isnan(got[0]):
            raise ExtractError(f"{REL_ROWS}: m2_max case {i} is NaN; "
                               "a measured output is a number or an infinity")
        products = "one product" if len(left) == 1 else f"{len(left)} products"
        m2_claims.append(_fixed_point(16, got[0], f"{REL_ROWS} m2_max case {i}: {products}, measured"))
    return claims, m2_claims


def _binary_point_text(word: int, target: str) -> str:
    written = {"MacCfg": word, "KernelCfg": ne.FP16_KERNEL}
    return ne.binary_point_text(written, target)


def decode_claims() -> list[dict]:
    """The MacCfg binary-point field, per target, at the settings that bound it.

    Every encoding of the field must decode into 4 to 31 or carry the "no such setting"
    marker, and each canonical setting must keep an encoding: the compiler takes 4 to 31.
    """
    claims: list[dict] = []
    for target in ne.TARGETS:
        for raw in range(1 << 6):  # the widest field is 6 bits; wider encodings alias into it
            word = raw << 8
            decoded = ne.binary_point(word, target)
            text = _binary_point_text(word, target)
            if 4 <= decoded <= 31:
                if text != str(decoded):
                    raise ExtractError(f"ane_td_ne on {target}: MacCfg {word:#x} decodes to "
                                       f"B={decoded} but binary_point_text says {text!r}")
            elif "no such setting" not in text:
                raise ExtractError(f"ane_td_ne on {target}: MacCfg {word:#x} decodes to B={decoded}, "
                                   "outside 4 to 31, and binary_point_text does not mark it")
        for b in CANONICAL_B:
            matches = [raw for raw in range(1 << 6) if ne.binary_point(raw << 8, target) == b]
            if not matches:
                raise ExtractError(f"ane_td_ne on {target}: no MacCfg encoding decodes to B={b}; "
                                   "the field moved (the compiler takes 4 to 31)")
            word = matches[0] << 8
            claims.append(_fixed_point(b, 0.0,
                                       f"ane_td_ne.binary_point of MacCfg {word:#x}: the field "
                                       f"decodes to B={b} on {target} (no sum, the decode is the fact)"))
    return claims


def probe_claims() -> tuple[list[dict], list[dict]]:
    """What the host model gives for canonical products: range probes, judged like measurements.

    The second list holds drift markers: settings the model took but the compiler does not
    (3 or 32). They are emitted so the pack judges them a violation by name, not refused as
    a count mismatch; a model that refuses a canonical setting is a named refusal instead.
    """
    claims: list[dict] = []
    drift: list[dict] = []
    for left, right, b, what in PROBES:
        try:
            got = acc.output(left, right, b)
        except (ValueError, OverflowError) as e:
            raise ExtractError(f"ane_accumulator refuses a canonical probe at B={b} ({e}); "
                               "the compiler takes 4 to 31 — land the pack revision first") from None
        if math.isnan(got):
            raise ExtractError(f"ane_accumulator gives NaN for {what}")
        claims.append(_fixed_point(b, float(got), f"ane_accumulator.output, {what}"))
    for bad in (3, 32):
        try:
            got = acc.output((1.0,), (1.0,), bad)
        except (ValueError, OverflowError):
            continue  # refused, as the compiler refuses it
        drift.append(_fixed_point(bad, float(got),
                                  f"ane_accumulator.output accepted B={bad}, "
                                  "outside the 4 to 31 the compiler takes"))
    return claims, drift


def _stored(value: float, pack: str) -> int:
    """The bits roundTiesToEven gives a double in this pack format (see coreglass spec_check)."""
    try:
        return struct.unpack(">" + {"f16": "H", "f32": "I"}[pack],
                             struct.pack(">" + {"f16": "e", "f32": "f"}[pack], value))[0]
    except OverflowError:
        # a double too large for the format stores as a signed infinity, never an error
        sign = {"f16": 0x8000, "f32": 0x80000000}[pack]
        quiet = {"f16": 0x7C00, "f32": 0x7F800000}[pack]
        return quiet | sign if math.copysign(1.0, value) < 0 else quiet


def rounding_claims() -> list[dict]:
    """The pack's pinned rounding vectors, stored by this checkout's platform."""
    claims: list[dict] = []
    for invariant, pack, vectors, width in (
        ("RND-F16-NEAREST-EVEN", "f16", F16_VECTORS, 4),
        ("RND-F32-NEAREST-EVEN", "f32", F32_VECTORS, 8),
    ):
        for vector in vectors:
            text, _, want = vector.rpartition("|")
            value = float.fromhex(text)
            bits = _stored(value, pack)
            if bits != int(want, 16):
                raise ExtractError(f"the platform stored {text} as 0x{bits:0{width}x}, not {want}; "
                                   "roundTiesToEven is broken, and every host golden anchors on it")
            claims.append({"invariant": invariant, "input": text, "bits": want,
                           "note": f"struct of the CI platform: roundTiesToEven stores {text} "
                                   f"as {want}, a vector the pack pins"})
    return claims


def sweep_digest() -> str:
    """The compiler-side sweep fixture, digest-pinned by the SHA256SUMS beside it."""
    if not SWEEP.is_file():
        raise ExtractError(f"{SWEEP}: the ANEBinaryPoint sweep fixture is gone; "
                           "the decode claims cite it as provenance")
    if not SWEEP_SUMS.is_file():
        raise ExtractError(f"{SWEEP_SUMS}: the fixture's SHA256SUMS is gone")
    digest = hashlib.sha256(SWEEP.read_bytes()).hexdigest()
    for line in SWEEP_SUMS.read_text(encoding="utf-8").splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[1].strip() == SWEEP.name:
            if parts[0] != digest:
                raise ExtractError(f"{SWEEP}: sha256 {digest} does not match the pinned "
                                   f"{parts[0]}; take the new fixture and its digest together")
            return digest
    raise ExtractError(f"{SWEEP_SUMS}: no entry for {SWEEP.name}")


def build_evidence() -> dict:
    m1, m2 = measured_claims()
    decode = decode_claims()
    probes, drift = probe_claims()
    rounding = rounding_claims()
    sweep_digest()
    surfaces = (
        ("measured M1 rows", len(m1), EXPECTED_M1),
        ("measured M2 Max rows", len(m2), EXPECTED_M2),
        ("MacCfg decode claims", len(decode), EXPECTED_DECODE),
        ("host model probes", len(probes), EXPECTED_PROBES),
        ("rounding vectors", len(rounding), EXPECTED_ROUNDING),
    )
    for what, got, want in surfaces:
        if got != want:
            raise ExtractError(f"extracted {got} {what}, expected {want}; a row, target or "
                               "vector went missing (or a legitimate new one needs the count "
                               "bumped in the same change)")
    claims = m1 + m2 + decode + probes + rounding + drift
    if len(claims) != EXPECTED_OBSERVATIONS + len(drift):
        raise ExtractError(f"internal: {len(claims)} claims over {len(surfaces)} surfaces "
                           f"against {EXPECTED_OBSERVATIONS} pinned counts")
    claims.sort(key=lambda c: (c["invariant"], c["note"]))
    return {
        "schema": "coreglass/spec-evidence/v1",
        "note": "The ANE numerics and rounding bundle of one checkout: measured accumulator rows, "
                "host model probes, the MacCfg binary-point decode and the platform's roundTiesToEven. "
                "NUM-BIT-DETERMINISM, the ULP and KL policy invariants and RND-BF16-LOW-BITS-CLEAR "
                "have no machine-readable surface here and are coreglass-side.",
        "observations": claims,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, help="write the evidence JSON here (default stdout)")
    args = parser.parse_args(argv)
    try:
        evidence = build_evidence()
    except ExtractError as e:
        print(f"coreglass_numerics_claims: {e}", file=sys.stderr)
        return 2
    text = json.dumps(evidence, indent=1, sort_keys=True) + "\n"
    if args.out is not None:
        args.out.write_text(text, encoding="utf-8")
        print(f"coreglass_numerics_claims: {len(evidence['observations'])} observations -> {args.out}",
              file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
