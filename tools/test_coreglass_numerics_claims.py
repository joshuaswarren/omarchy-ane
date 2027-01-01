#!/usr/bin/env python3
"""Tests for tools/coreglass_numerics_claims.py (stdlib unittest, run by CI directly).

Parser behaviour is exercised on synthetic texts; the real extraction is
smoked end to end so a refactor cannot silently return zero claims, and the
measured replay is checked bit-exact — tighter than the 1 ULP the Coreglass
`numerics` pack judges (see .github/workflows/coreglass-numerics-spec.yml).
The observation VALUES are otherwise not asserted here — the Coreglass
numerics spec bundle owns them, and check-specs judges them at CI time.
"""
from __future__ import annotations

import importlib.util
import json
import struct
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parent / "coreglass_numerics_claims.py"
spec = importlib.util.spec_from_file_location("coreglass_numerics_claims", MODULE_PATH)
cn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cn)


def bounds(text: str) -> tuple[int, int]:
    return cn.parse_bounds(text)


def top(text: str) -> int:
    return cn.parse_top(text)


def test_b(text: str) -> tuple[int, ...]:
    return cn.parse_test_b_points(text)


class BoundsParsing(unittest.TestCase):
    def test_the_real_shape(self):
        self.assertEqual(bounds("    if not 4 <= b <= 31:\n        raise"), (4, 31))

    def test_multidigit_bounds(self):
        self.assertEqual(bounds("if not 10 <= b <= 20:"), (10, 20))

    def test_no_bounds_is_an_error(self):
        with self.assertRaisesRegex(cn.ExtractError, "exactly one"):
            bounds("if b < 4 or b > 31:\n    raise")

    def test_two_bounds_are_an_error(self):
        text = "if not 4 <= b <= 31:\n    pass\nif not 5 <= b <= 30:\n    pass\n"
        with self.assertRaisesRegex(cn.ExtractError, "found 2"):
            bounds(text)

    def test_inverted_bounds_are_an_error(self):
        with self.assertRaisesRegex(cn.ExtractError, "inverted"):
            bounds("if not 31 <= b <= 4:")


class TopParsing(unittest.TestCase):
    def test_the_real_shape_with_comment(self):
        self.assertEqual(top("TOP = 1 << 31  # in steps: 2^(31-B) counted in units of 2^-B\n"), 31)

    def test_missing_is_an_error(self):
        with self.assertRaisesRegex(cn.ExtractError, "found 0"):
            top("LIMIT = 2 ** 31\n")


class TestBPointsParsing(unittest.TestCase):
    def test_both_real_lines(self):
        text = '@pytest.mark.parametrize("b", [4, 16, 20, 31])\n' \
               '@pytest.mark.parametrize("b", [4, 16, 31])\n'
        self.assertEqual(test_b(text), (4, 16, 20, 31))

    def test_other_parametrize_lines_are_ignored(self):
        text = '@pytest.mark.parametrize("products,at_16,at_20", M1_SUMS)\n' \
               '@pytest.mark.parametrize("b", [4, 16, 20, 31])\n' \
               '@pytest.mark.parametrize("b", [4, 16, 31])\n'
        self.assertEqual(test_b(text), (4, 16, 20, 31))

    def test_one_line_dropped_is_an_error(self):
        text = '@pytest.mark.parametrize("b", [4, 16, 31])\n'
        with self.assertRaisesRegex(cn.ExtractError, "EXPECTED_TEST_B_LINES"):
            test_b(text)

    def test_a_moved_point_is_an_error(self):
        text = '@pytest.mark.parametrize("b", [4, 16, 20, 35])\n' \
               '@pytest.mark.parametrize("b", [4, 16, 31])\n'
        with self.assertRaisesRegex(cn.ExtractError, "EXPECTED_TEST_B_LINES"):
            test_b(text)


class BundlePresence(unittest.TestCase):
    def test_a_missing_file_is_named(self):
        with tempfile.TemporaryDirectory() as name:
            repo = Path(name)
            for rel in cn.BUNDLE_FILES[:-1]:
                path = repo / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("", encoding="utf-8")
            with self.assertRaisesRegex(cn.ExtractError, cn.BUNDLE_FILES[-1]):
                cn.check_bundle(repo)

    def test_the_real_bundle_is_complete(self):
        cn.check_bundle()


class StorageVectors(unittest.TestCase):
    def test_every_vector_stores_as_claimed(self):
        for invariant, fmt, pack, unpack, vectors in (
            ("RND-F16-NEAREST-EVEN", "f16", "<e", "<H", cn.F16_STORAGE_VECTORS),
            ("RND-F32-NEAREST-EVEN", "f32", "<f", "<I", cn.F32_STORAGE_VECTORS),
        ):
            for input_text, want in vectors:
                value = float.fromhex(input_text)
                bits = struct.unpack(unpack, struct.pack(pack, value))[0]
                self.assertEqual(bits, int(want, 16), f"{input_text} as {fmt}")

    def test_a_moved_convention_is_named(self):
        with tempfile.TemporaryDirectory() as name:
            repo = Path(name)
            for rel in cn.BUNDLE_FILES:
                path = repo / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("", encoding="utf-8")
            (repo / "tools" / "ane_accumulator.py").write_text(
                "TOP = 1 << 31\nif not 4 <= b <= 31:\n    pass\n", encoding="utf-8")
            (repo / "tests" / "test_ane_accumulator.py").write_text(
                '@pytest.mark.parametrize("b", [4, 16, 20, 31])\n', encoding="utf-8")
            original = cn.F16_STORAGE_VECTORS
            cn.F16_STORAGE_VECTORS = (("0x1.002p+0", "0x3c01"),)  # a ties-away convention
            try:
                with self.assertRaisesRegex(cn.ExtractError, "fixture convention moved"):
                    cn.storage_claims()
            finally:
                cn.F16_STORAGE_VECTORS = original


class RealExtraction(unittest.TestCase):
    """One smoke test against the real bundle, like the hardware extractor's."""

    @classmethod
    def setUpClass(cls):
        cls.claims = cn.build_claims()

    def test_schema_and_count(self):
        self.assertEqual(self.claims["schema"], "coreglass/spec-evidence/v1")
        self.assertEqual(len(self.claims["observations"]), cn.EXPECTED_OBSERVATIONS)

    def test_the_invariants_are_the_pinned_ones(self):
        self.assertEqual(
            sorted({obs["invariant"] for obs in self.claims["observations"]}),
            ["NUM-ULP-ACCURACY", "RND-ANE-ACCUMULATOR",
             "RND-F16-NEAREST-EVEN", "RND-F32-NEAREST-EVEN"])

    def test_fixed_point_claims_carry_b_and_a_sum(self):
        rows = [obs for obs in self.claims["observations"]
                if obs["invariant"] == "RND-ANE-ACCUMULATOR"]
        self.assertEqual([obs["b"] for obs in rows],
                         sorted({value for line in cn.EXPECTED_TEST_B_LINES for value in line}))
        for obs in rows:
            self.assertIsInstance(obs["sum"], float)
            self.assertLess(obs["sum"], float(2 ** (31 - obs["b"])))

    def test_the_measured_replay_is_bit_exact(self):
        """Tighter than the pack's 1 ULP: the model gives the measured bits."""
        checked = 0
        for obs in self.claims["observations"]:
            if obs["invariant"] != "NUM-ULP-ACCURACY":
                continue
            self.assertEqual(obs["dtype"], "f16")
            self.assertEqual(len(obs["candidate"]), len(obs["reference"]))
            for got, want in zip(obs["candidate"], obs["reference"]):
                self.assertEqual(struct.pack("<e", got), struct.pack("<e", want))
                checked += 1
        self.assertEqual(checked, 218)  # 96 M1 outputs + 122 M2 Max rows

    def test_the_json_is_round_trippable(self):
        text = json.dumps(self.claims, indent=1, sort_keys=True)
        again = json.loads(text)
        self.assertEqual(again["observations"], self.claims["observations"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
