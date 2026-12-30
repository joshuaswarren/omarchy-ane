#!/usr/bin/env python3
"""Tests for tools/coreglass_numerics_claims.py (stdlib unittest, run by CI directly).

The bundle surfaces are exercised on synthetic receipts, fixtures and fake tools; one smoke
test runs the real extraction so a refactor cannot silently return fewer claims. The VALUES
of the measured rows are not asserted here — tests/test_ane_accumulator.py pins the model to
the receipt, and the Coreglass numerics spec bundle owns the bounds (see
.github/workflows/coreglass-numerics-spec.yml).
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import math
import shutil
import struct
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parent / "coreglass_numerics_claims.py"
spec = importlib.util.spec_from_file_location("coreglass_numerics_claims", MODULE_PATH)
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)


def halves(values) -> str:
    """The receipt's little-endian fp16 hex for these values."""
    return struct.pack(f"<{len(values)}e", *values).hex()


def m1_receipt(x=(1.0, 2.0), w=((3.0, 4.0), (5.0, 6.0)), out=None):
    return {"schema": cc.ROWS_SCHEMA,
            "m1": {"x": halves(x), "w": [halves(row) for row in w],
                   "out": out if out is not None else {"16": halves([7.0, 8.0]),
                                                       "20": halves([9.0, 10.0])}},
            "m2_max": []}


def m2_receipt(cases=((1.0, 2.0, 3.0),)):
    doc = m1_receipt()
    doc["m2_max"] = [[halves((p,)), halves((v,)), halves((o,))] for p, v, o in cases]
    return doc


VALID_FIXTURE = '{"schema": "sweep"}'
FIXTURE_DIGEST = hashlib.sha256(VALID_FIXTURE.encode()).hexdigest()


_DEFAULT_ROWS = object()
_DEFAULT_SUMS = object()
# counts of the natural synthetic bundle with the real tools: the default receipt holds
# 2 settings x 2 rows, the real decode 6 targets x 3 settings, the real probes and vectors
SYNTHETIC_COUNTS = (4, 0, 18, len(cc.PROBES), len(cc.F16_VECTORS) + len(cc.F32_VECTORS))


def bundle_files(rows=_DEFAULT_ROWS, fixture=VALID_FIXTURE, sums=_DEFAULT_SUMS):
    """A complete synthetic bundle; a None value leaves that surface absent, like a removal."""
    return {
        cc.REL_ROWS: None if rows is None else json.dumps(m1_receipt() if rows is _DEFAULT_ROWS else rows),
        "tests/fixtures/wb334-binary-point-sweep/binary_point_sweep.json": fixture,
        "tests/fixtures/wb334-binary-point-sweep/SHA256SUMS":
            f"{FIXTURE_DIGEST}  binary_point_sweep.json\n" if sums is _DEFAULT_SUMS else sums,
    }


def _measured(rows):
    saved = cc.ROWS
    with tempfile.TemporaryDirectory() as tmp:
        cc.ROWS = Path(tmp) / "rows.json"
        cc.ROWS.write_text(json.dumps(rows), encoding="utf-8")
        try:
            return cc.measured_claims()
        finally:
            cc.ROWS = saved


# --------------------------------------------------------------------------- the receipt

class MeasuredClaims(unittest.TestCase):
    def test_one_observation_per_measured_output(self):
        rows = m1_receipt(out={"6": halves([7.0, 8.0]), "16": halves([9.0, 10.0])})
        rows["m2_max"] = [[halves((1.0,)), halves((2.0,)), halves((3.0,))],
                          [halves((4.0, 5.0)), halves((6.0, 7.0)), halves((8.0,))]]
        m1, m2 = _measured(rows)
        self.assertEqual([c["b"] for c in m1], [6, 6, 16, 16])
        self.assertEqual([c["sum"] for c in m1], [7.0, 8.0, 9.0, 10.0])
        self.assertIn("x @ w[1] (2 products), measured", m1[1]["note"])
        self.assertTrue(all(c["invariant"] == "RND-ANE-ACCUMULATOR" for c in m1 + m2))
        self.assertEqual(len(m2), 2)
        self.assertEqual(m2[0]["sum"], 3.0)
        self.assertIn("one product", m2[0]["note"])
        self.assertIn("2 products", m2[1]["note"])

    def test_a_dropped_output_row_is_refused(self):
        rows = m1_receipt()  # two w rows, but one output of the pair gone
        rows["m1"]["out"]["16"] = halves([7.0])
        with self.assertRaisesRegex(cc.ExtractError, "holds 1 outputs for 2 rows"):
            _measured(rows)

    def test_a_w_row_of_another_shape_is_refused(self):
        rows = m1_receipt(w=((3.0,), (5.0, 6.0)))
        with self.assertRaisesRegex(cc.ExtractError, "every m1 w row must hold 2 factors"):
            _measured(rows)

    def test_a_nan_output_is_refused(self):
        rows = m1_receipt(out={"16": halves([7.0]) + struct.pack("<e", math.nan).hex()})
        with self.assertRaisesRegex(cc.ExtractError, "is NaN"):
            _measured(rows)

    def test_an_odd_hex_string_is_refused(self):
        rows = m1_receipt()
        rows["m1"]["x"] = halves([1.0]) + "00"
        with self.assertRaisesRegex(cc.ExtractError, "whole fp16 values"):
            _measured(rows)

    def test_a_mangled_out_key_is_refused(self):
        rows = m1_receipt(out={"x16": halves([7.0, 8.0])})
        with self.assertRaisesRegex(cc.ExtractError, "not a setting"):
            _measured(rows)

    def test_a_foreign_schema_is_refused(self):
        rows = m1_receipt()
        rows["schema"] = "some-other/9"
        with self.assertRaisesRegex(cc.ExtractError, "ane-accumulator-rows/1"):
            _measured(rows)

    def test_an_infinite_output_is_emitted_for_the_pack_to_judge(self):
        rows = m1_receipt(out={"16": halves([7.0]) + struct.pack("<e", math.inf).hex()})
        m1, _ = _measured(rows)
        self.assertEqual(m1[1]["sum"], math.inf)


# --------------------------------------------------------------------------- the decode

class FakeNe:
    """A stand-in for tools/ane_td_ne.py: a binary-point field of `width` bits at `bias`,
    with `text_override` replacing binary_point_text when a mutation needs one."""

    def __init__(self, bias=20, width=5, mark=True, text_override=None):
        self.TARGETS, self.FP16_KERNEL = ("h13",), 2
        self._bias, self._width, self._mark = bias, width, mark
        self._text_override = text_override

    def binary_point(self, word, target):
        raw = (word >> 8) & (1 << self._width) - 1
        return self._bias + raw - (raw >> self._width - 1 << self._width)

    def binary_point_text(self, written, target):
        if self._text_override is not None:
            return self._text_override(written, target)
        value = self.binary_point(written["MacCfg"], "h13")
        if not self._mark:
            return str(value)
        return str(value) if 4 <= value <= 31 else f"{value} (no such setting)"


class DecodeClaims(unittest.TestCase):
    def setUp(self):
        self._ne = cc.ne

    def tearDown(self):
        cc.ne = self._ne
    def test_the_real_field_decodes_every_boundary_setting(self):
        claims = cc.decode_claims()
        self.assertEqual(len(claims), cc.EXPECTED_DECODE)
        self.assertEqual({c["b"] for c in claims}, set(cc.CANONICAL_B))
        self.assertEqual(len({c["note"] for c in claims}), len(claims))
        for target in ("h13", "h18"):
            for b in cc.CANONICAL_B:
                self.assertTrue(any(f"B={b} on {target}" in c["note"] for c in claims))

    def test_a_field_that_loses_a_setting_is_refused(self):
        cc.ne = FakeNe(bias=21)  # the bias moved: no encoding decodes to 4 any more
        with self.assertRaisesRegex(cc.ExtractError, "no MacCfg encoding decodes to B=4"):
            cc.decode_claims()

    def test_an_unmarked_out_of_range_decode_is_refused(self):
        cc.ne = FakeNe(mark=False)  # the marker is gone: an out-of-range decode reads as valid
        with self.assertRaisesRegex(cc.ExtractError, "does not mark it"):
            cc.decode_claims()

    def test_decode_and_text_disagreeing_is_refused(self):
        cc.ne = FakeNe(text_override=lambda written, target: "17")
        with self.assertRaisesRegex(cc.ExtractError, "binary_point_text says '17'"):
            cc.decode_claims()


# --------------------------------------------------------------------------- the model

class FakeAcc:
    """A stand-in for tools/ane_accumulator.py with the accepted settings under test."""

    def __init__(self, refuse=(), accept_all=False):
        self._refuse, self._accept_all = refuse, accept_all

    def output(self, left, right, b=16):
        if b in self._refuse:
            raise ValueError(f"{b} is not a binary point the compiler takes")
        return float(b) if self._accept_all else 1.0


class ProbeClaims(unittest.TestCase):
    def setUp(self):
        self._acc = cc.acc

    def tearDown(self):
        cc.acc = self._acc
    def test_the_canonical_probes_hold(self):
        probes, drift = cc.probe_claims()
        self.assertEqual(len(probes), cc.EXPECTED_PROBES)
        self.assertEqual(drift, [])
        self.assertTrue(all(4 <= c["b"] <= 31 for c in probes))
        self.assertTrue(all(abs(c["sum"]) < 2.0 ** (31 - c["b"]) for c in probes))

    def test_a_model_that_refuses_a_canonical_setting_is_a_named_refusal(self):
        cc.acc = FakeAcc(refuse={16})
        with self.assertRaisesRegex(cc.ExtractError, "refuses a canonical probe at B=16"):
            cc.probe_claims()

    def test_a_model_that_takes_what_the_compiler_does_not_is_a_drift_marker(self):
        cc.acc = FakeAcc(accept_all=True)
        probes, drift = cc.probe_claims()
        self.assertEqual(len(probes), cc.EXPECTED_PROBES)  # the canonical probes are untouched
        self.assertEqual([c["b"] for c in drift], [3, 32])
        self.assertIn("accepted B=32", drift[1]["note"])


# --------------------------------------------------------------------------- the rounding

class RoundingClaims(unittest.TestCase):
    def test_the_pinned_vectors_are_stored_by_their_pinned_bits(self):
        claims = cc.rounding_claims()
        self.assertEqual(len(claims), cc.EXPECTED_ROUNDING)
        pinned = {vector: invariant
                  for invariant, vectors in (("RND-F16-NEAREST-EVEN", cc.F16_VECTORS),
                                             ("RND-F32-NEAREST-EVEN", cc.F32_VECTORS))
                  for vector in vectors}
        for claim in claims:
            self.assertEqual(pinned[f"{claim['input']}|{claim['bits']}"], claim["invariant"])

    def test_a_platform_that_rounds_differently_is_refused(self):
        saved = cc._stored
        cc._stored = lambda value, pack: 0
        try:
            with self.assertRaisesRegex(cc.ExtractError, "roundTiesToEven is broken"):
                cc.rounding_claims()
        finally:
            cc._stored = saved

    def test_stored_matches_the_struct_formats(self):
        self.assertEqual(cc._stored(float.fromhex("0x1.002p+0"), "f16"), 0x3C00)
        self.assertEqual(cc._stored(float.fromhex("0x1.ffep+15"), "f16"), 0x7C00)  # the overflow edge
        self.assertEqual(cc._stored(float.fromhex("-0x1.ffep+15"), "f16"), 0xFC00)
        self.assertEqual(cc._stored(float.fromhex("0x1.000001p+0"), "f32"), 0x3F800000)


# --------------------------------------------------------------------------- the fixture

class SweepDigest(unittest.TestCase):
    def _fixture_tree(self, content: str):
        tmp = tempfile.TemporaryDirectory()
        fixture = Path(tmp.name) / "binary_point_sweep.json"
        fixture.write_text(content)
        self.addCleanup(tmp.cleanup)
        saved = (cc.SWEEP, cc.SWEEP_SUMS)
        cc.SWEEP, cc.SWEEP_SUMS = fixture, Path(tmp.name) / "SHA256SUMS"
        self.addCleanup(lambda: (setattr(cc, "SWEEP", saved[0]), setattr(cc, "SWEEP_SUMS", saved[1])))

    def test_the_pinned_digest_holds(self):
        self._fixture_tree(VALID_FIXTURE)
        cc.SWEEP_SUMS.write_text(f"{FIXTURE_DIGEST}  binary_point_sweep.json\n")
        self.assertEqual(cc.sweep_digest(), FIXTURE_DIGEST)

    def test_a_moved_digest_is_refused_with_both_values(self):
        self._fixture_tree(VALID_FIXTURE + " ")  # one silent byte
        cc.SWEEP_SUMS.write_text(f"{FIXTURE_DIGEST}  binary_point_sweep.json\n")
        with self.assertRaisesRegex(cc.ExtractError, "does not match the pinned"):
            cc.sweep_digest()

    def test_a_missing_sums_file_is_refused(self):
        self._fixture_tree(VALID_FIXTURE)
        with self.assertRaisesRegex(cc.ExtractError, "SHA256SUMS is gone"):
            cc.sweep_digest()


# --------------------------------------------------------------------------- the whole gate

class FakeRepo(unittest.TestCase):
    """Run the whole extractor against a synthetic tree, with counts swapped."""

    def setUp(self):
        self._saved = (cc.REPO, cc.ROWS, cc.SWEEP, cc.SWEEP_SUMS, cc.acc, cc.ne,
                       cc.EXPECTED_M1, cc.EXPECTED_M2, cc.EXPECTED_DECODE,
                       cc.EXPECTED_PROBES, cc.EXPECTED_ROUNDING, cc.EXPECTED_OBSERVATIONS)

    def tearDown(self):
        (cc.REPO, cc.ROWS, cc.SWEEP, cc.SWEEP_SUMS, cc.acc, cc.ne,
         cc.EXPECTED_M1, cc.EXPECTED_M2, cc.EXPECTED_DECODE,
         cc.EXPECTED_PROBES, cc.EXPECTED_ROUNDING, cc.EXPECTED_OBSERVATIONS) = self._saved

    def use_repo(self, files: dict[str, str | None], counts=SYNTHETIC_COUNTS):
        root = Path(tempfile.mkdtemp(prefix="numerics-claims-"))
        self.addCleanup(shutil.rmtree, str(root), True)
        for rel, content in files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            if content is not None:
                path.write_text(content, encoding="utf-8")
        cc.REPO = root
        cc.ROWS = root / cc.REL_ROWS
        cc.SWEEP = root / "tests/fixtures/wb334-binary-point-sweep/binary_point_sweep.json"
        cc.SWEEP_SUMS = root / "tests/fixtures/wb334-binary-point-sweep/SHA256SUMS"
        (cc.EXPECTED_M1, cc.EXPECTED_M2, cc.EXPECTED_DECODE,
         cc.EXPECTED_PROBES, cc.EXPECTED_ROUNDING) = counts
        cc.EXPECTED_OBSERVATIONS = sum(counts)
        return root


class TheGateRefuses(FakeRepo):
    """Review finding on PR #1011, numerics edition: a contradiction check alone never
    notices a surface that shrinks — the pinned counts and digests refuse every one of
    these mutations, each with a message that names the surface."""

    def test_the_receipt_removed(self):
        files = bundle_files()
        files[cc.REL_ROWS] = None
        self.use_repo(files)
        with self.assertRaisesRegex(cc.ExtractError, "the measured accumulator receipt is gone"):
            cc.build_evidence()

    def test_a_receipt_row_dropped(self):
        rows = m1_receipt()
        rows["m1"]["out"]["16"] = halves([7.0])  # one of the pair gone
        self.use_repo(bundle_files(rows))
        with self.assertRaisesRegex(cc.ExtractError, "holds 1 outputs for 2 rows"):
            cc.build_evidence()

    def test_a_receipt_row_fabricated(self):
        rows = m1_receipt()
        rows["m1"]["out"]["24"] = halves([11.0, 12.0])  # a whole extra output row appears
        self.use_repo(bundle_files(rows))
        with self.assertRaisesRegex(cc.ExtractError, "extracted 6 measured M1 rows, expected 4"):
            cc.build_evidence()

    def test_the_fixture_digest_moved(self):
        self.use_repo(bundle_files(fixture=VALID_FIXTURE + " "))
        with self.assertRaisesRegex(cc.ExtractError, "does not match the pinned"):
            cc.build_evidence()

    def test_the_sums_file_removed(self):
        files = bundle_files(sums=None)
        self.use_repo(files)
        with self.assertRaisesRegex(cc.ExtractError, "SHA256SUMS is gone"):
            cc.build_evidence()

    def test_the_model_bounds_narrowed(self):
        self.use_repo(bundle_files())
        cc.acc = FakeAcc(refuse={31})
        with self.assertRaisesRegex(cc.ExtractError, "refuses a canonical probe at B=31"):
            cc.build_evidence()

    def test_the_model_bounds_widened_reach_the_judge_as_violations(self):
        self.use_repo(bundle_files())
        cc.acc = FakeAcc(accept_all=True)
        evidence = cc.build_evidence()
        widened = [o for o in evidence["observations"] if o.get("b") in (3, 32)]
        self.assertEqual([o["b"] for o in widened], [3, 32])
        self.assertEqual(len(evidence["observations"]), cc.EXPECTED_OBSERVATIONS + 2)


class TheGatePasses(FakeRepo):
    def test_a_complete_synthetic_bundle_builds(self):
        self.use_repo(bundle_files())
        evidence = cc.build_evidence()
        self.assertEqual(evidence["schema"], "coreglass/spec-evidence/v1")
        self.assertEqual(len(evidence["observations"]), cc.EXPECTED_OBSERVATIONS)
        names = [o["invariant"] for o in evidence["observations"]]
        self.assertEqual(names, sorted(names))


class InternalCounts(unittest.TestCase):
    def test_the_pinned_counts_track_the_surfaces(self):
        self.assertEqual(cc.EXPECTED_PROBES, len(cc.PROBES))
        self.assertEqual(cc.EXPECTED_ROUNDING, len(cc.F16_VECTORS) + len(cc.F32_VECTORS))
        self.assertEqual(cc.EXPECTED_OBSERVATIONS,
                         cc.EXPECTED_M1 + cc.EXPECTED_M2 + cc.EXPECTED_DECODE
                         + cc.EXPECTED_PROBES + cc.EXPECTED_ROUNDING)
        self.assertEqual(cc.CANONICAL_B, (4, 16, 31))  # the compiler's lowest, default, highest
        self.assertEqual((len(cc.F16_VECTORS), len(cc.F32_VECTORS)), (10, 5))  # the pack's vector counts


class RealExtraction(unittest.TestCase):
    def test_the_real_repo_produces_well_formed_evidence(self):
        evidence = cc.build_evidence()
        observations = evidence["observations"]
        self.assertEqual(len(observations), cc.EXPECTED_OBSERVATIONS)
        self.assertEqual(evidence["schema"], "coreglass/spec-evidence/v1")
        names = [o["invariant"] for o in observations]
        self.assertEqual(names, sorted(names))
        self.assertEqual(len(names), len({(o["invariant"], o["note"]) for o in observations}))
        from collections import Counter
        counts = Counter(names)
        self.assertEqual(counts["RND-ANE-ACCUMULATOR"],
                         cc.EXPECTED_M1 + cc.EXPECTED_M2 + cc.EXPECTED_DECODE + cc.EXPECTED_PROBES)
        self.assertEqual(counts["RND-F16-NEAREST-EVEN"], len(cc.F16_VECTORS))
        self.assertEqual(counts["RND-F32-NEAREST-EVEN"], len(cc.F32_VECTORS))
        measured = [o for o in observations if ", measured" in o["note"]]
        self.assertEqual(len(measured), cc.EXPECTED_M1 + cc.EXPECTED_M2)
        for o in observations:
            if o["invariant"] == "RND-ANE-ACCUMULATOR":
                self.assertIsInstance(o["b"], int)
                self.assertIsInstance(o["sum"], float)
                self.assertNotIn("values", o)  # a fixed-point observation has b and sum, not values

    def test_two_extractions_are_byte_identical(self):
        self.assertEqual(json.dumps(cc.build_evidence(), sort_keys=True),
                         json.dumps(cc.build_evidence(), sort_keys=True))


class CommandLine(unittest.TestCase):
    def test_out_writes_and_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "evidence.json"
            self.assertEqual(cc.main(["--out", str(out)]), 0)
            doc = json.loads(out.read_text())
            self.assertEqual(len(doc["observations"]), cc.EXPECTED_OBSERVATIONS)

    def test_a_refusal_exits_two_with_the_reason(self):
        saved = cc.ROWS
        cc.ROWS = Path(tempfile.mkdtemp()) / "absent.json"
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                self.assertEqual(cc.main([]), 2)
        finally:
            cc.ROWS = saved
        self.assertIn("the measured accumulator receipt is gone", err.getvalue())


if __name__ == "__main__":
    unittest.main()
