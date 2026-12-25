#!/usr/bin/env python3
"""Tests for tools/coreglass_hw_claims.py (stdlib unittest, run by CI directly).

Parser behaviour is exercised on synthetic trees; one smoke test runs the
real extraction so a refactor cannot silently return zero claims. The
address VALUES are not asserted here — the Coreglass hardware spec bundle
owns them (see .github/workflows/coreglass-hw-spec.yml).
"""
from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parent / "coreglass_hw_claims.py"
spec = importlib.util.spec_from_file_location("coreglass_hw_claims", MODULE_PATH)
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)


def strip(text: str) -> str:
    return cc._strip_comments(text)


def nodes(text: str) -> list[tuple[str, str]]:
    out = []
    for match in cc.NODE_RE.finditer(strip(text)):
        label, hex_body, plain_body = match.groups()
        addr = "0x" + (hex_body or plain_body)
        out.append(("ane1" if label == "ane1" else "ane", addr))
    return out


class DtNodeParsing(unittest.TestCase):
    def test_plain_node(self):
        self.assertEqual(nodes("ane@26bc04000 {\n};\n"), [("ane", "0x26bc04000")])

    def test_labelled_die0_node(self):
        self.assertEqual(nodes("ane: ane@3c8000000 {\n};\n"), [("ane", "0x3c8000000")])

    def test_labelled_die1_node(self):
        self.assertEqual(nodes("ane1: ane@284000000 {\n};\n"), [("ane1", "0x284000000")])

    def test_dart_node_excluded(self):
        self.assertEqual(nodes("dart-ane@419800000 {\n};\n"), [])

    def test_unlabelled_ane1_node_excluded(self):
        # second-engine instances (ane1@...) are out of v1 scope
        self.assertEqual(nodes("ane1@481600000 {\n};\n"), [])

    def test_comment_mention_excluded(self):
        self.assertEqual(nodes("/* the node is ane@285c04000 there */\n"), [])

    def test_line_comment_excluded(self):
        self.assertEqual(nodes("// see ane@284000000\n"), [])

    def test_target_path_excluded(self):
        text = 'target-path = "/soc/ane@285c04000";\nane@284000000 {\n};\n'
        self.assertEqual(nodes(text), [("ane", "0x284000000")])

    def test_unmatched_leaves_empty(self):
        self.assertEqual(nodes("compatible = \"apple,t6021-ane\";\n"), [])


class AneRegParsing(unittest.TestCase):
    def test_two_cell_address_composes(self):
        match = cc.ANE_REG_RE.search(
            "ane-reg = <0x3 0x08000000 0x0 0x02000000>,\n\t\t\t  <0x3 0x50700000 0x0 0x00018000>;")
        self.assertIsNotNone(match)
        hi, lo = int(match.group(1), 16), int(match.group(2), 16)
        self.assertEqual(f"0x{hi:x}{lo:08x}", "0x308000000")

    def test_no_ane_reg_is_none(self):
        self.assertIsNone(cc.ANE_REG_RE.search("reg = <0x2 0x85800000 0 0x1c000>;"))


class ExtractionFailClosed(unittest.TestCase):
    def _fake_repo(self, files: dict[str, str]) -> Path:
        tmp = Path(tempfile.mkdtemp())
        for rel, text in files.items():
            path = tmp / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return tmp

    def _run_dt(self, files: dict[str, str]):
        saved = cc.REPO
        cc.REPO = self._fake_repo(files)
        try:
            return cc.dt_claims()
        finally:
            cc.REPO = saved

    def test_unknown_stem_refused(self):
        with self.assertRaisesRegex(cc.ExtractError, "not in DT_CHIP_MAP"):
            self._run_dt({"packaging/dt/t9000-ane.dts": "ane@1000 {};\n"})

    def test_node_without_chip_mapping_refused(self):
        with self.assertRaisesRegex(cc.ExtractError, "maps to no chips"):
            self._run_dt({"packaging/dt/t6001-pmp-enable.dts": "ane@26bc04000 {};\n"})

    def test_conflicting_reg_bases_refused(self):
        cc_map = dict(cc.DT_CHIP_MAP)
        cc_map["t602x-ane"] = ("t6020", "t6021", "t6022")
        cc_map["t6021-ane-new"] = ("t6021",)
        saved_map = cc.DT_CHIP_MAP
        cc.DT_CHIP_MAP = cc_map
        try:
            with self.assertRaisesRegex(cc.ExtractError, "the overlays disagree"):
                self._run_dt({
                    "packaging/dt/t602x-ane.dts": "ane@284000000 { reg = <0x2 0x85c04000 0x0 0x4000>; };\n",
                    "packaging/dt/t6021-ane-new.dts": "ane@284000000 { reg = <0x2 0x85c04001 0x0 0x4000>; };\n",
                })
        finally:
            cc.DT_CHIP_MAP = saved_map

    def test_conflicting_addresses_refused(self):
        files = {
            "packaging/dt/t8103-ane.dts": "ane@26bc04000 {};\n",
            "packaging/dt/t8103-ane-new.dts": "ane@26bc04001 {};\n",
        }
        # both stems must be known to reach the conflict check
        cc_map = dict(cc.DT_CHIP_MAP)
        cc_map["t8103-ane-new"] = ("t8103",)
        saved = cc.DT_CHIP_MAP
        cc.DT_CHIP_MAP = cc_map
        try:
            with self.assertRaisesRegex(cc.ExtractError, "overlays disagree"):
                self._run_dt(files)
        finally:
            cc.DT_CHIP_MAP = saved

    def test_family_dtsi_claims_all_mapped_chips(self):
        claims = self._run_dt({"packaging/dt/t602x-ane.dts": "ane: ane@284000000 {};\n"})
        chips = {c["chip"] for c in claims}
        self.assertEqual(chips, {"t6020", "t6021", "t6022"})
        self.assertEqual({c["value"] for c in claims}, {"0x284000000"})

    def test_die1_file_maps_die1_field(self):
        claims = self._run_dt({"packaging/dt/t6002-ane-die1.dts": "ane1: ane@284000000 {};\n"})
        self.assertEqual([(c["chip"], c["field"]) for c in claims],
                         [("t6002", "dt_unit_address_die1")])

    def test_ane_reg_claim_composes_base(self):
        claims = self._run_dt({
            "packaging/dt/t6030-ane-dataonly.dts":
                "ane-reg = <0x3 0x08000000 0x0 0x02000000>;\n",
        })
        self.assertEqual([(c["chip"], c["field"], c["value"]) for c in claims],
                         [("t6030", "dataonly_engine_base", "0x308000000")])

    def test_node_reg_base_is_extracted_with_the_node(self):
        # review finding on PR #1011: `reg` is what the kernel consumes; the
        # node name alone would let a reg-only mutation slip through
        claims = self._run_dt({
            "packaging/dt/t602x-ane.dts":
                "ane: ane@284000000 {\n\treg-names = \"engine\";\n"
                "\treg = <0x2 0x85c04000 0x0 0x4000>;\n};\n",
        })
        got = sorted((c["chip"], c["field"], c["value"]) for c in claims)
        self.assertEqual(got, [
            ("t6020", "dt_unit_address", "0x284000000"),
            ("t6020", "dt_unit_reg_base", "0x285c04000"),
            ("t6021", "dt_unit_address", "0x284000000"),
            ("t6021", "dt_unit_reg_base", "0x285c04000"),
            ("t6022", "dt_unit_address", "0x284000000"),
            ("t6022", "dt_unit_reg_base", "0x285c04000"),
        ])

    def test_node_without_reg_emits_no_reg_claim(self):
        claims = self._run_dt({"packaging/dt/t602x-ane.dts": "ane: ane@284000000 {};\n"})
        self.assertEqual({c["field"] for c in claims}, {"dt_unit_address"})

    def test_reg_base_search_stops_at_the_next_node(self):
        claims = self._run_dt({
            "packaging/dt/t602x-ane.dts":
                "ane: ane@284000000 {};\nother@deadbeef { reg = <0xf 0xffffffff 0x0 0x1000>; };\n",
        })
        # three chips share the dtsi; none of them gets a reg claim because
        # the neighbour node's reg is outside the node's own braces
        self.assertEqual([c["field"] for c in claims], ["dt_unit_address"] * 3)

    def test_soc_filename_must_match(self):
        saved = cc.REPO
        cc.REPO = self._fake_repo({"data/ane-soc/t8103.json": json.dumps({"soc": "t8112"})})
        try:
            with self.assertRaisesRegex(cc.ExtractError, "does not match soc"):
                cc.soc_claims()
        finally:
            cc.REPO = saved

    def test_soc_non_hex_base_refused(self):
        saved = cc.REPO
        doc = {"soc": "t6030", "ane": {"reg": [{"v": {"name": "engine", "base": "bogus"}}]}}
        cc.REPO = self._fake_repo({"data/ane-soc/t6030.json": json.dumps(doc)})
        try:
            with self.assertRaisesRegex(cc.ExtractError, "not a lowercase hex address"):
                cc.soc_claims()
        finally:
            cc.REPO = saved


class DisappearingFactsRefused(unittest.TestCase):
    """Review finding on PR #1011: a contradiction check alone never notices
    a fact that silently drops — the pinned EXPECTED_FACTS count refuses
    every one of these mutations."""

    T8103 = "ane: ane@26bc04000 {\n\treg = <0x2 0x6bc04000 0x0 0x4000>;\n};\n"
    T6030 = "ane-reg = <0x3 0x08000000 0x0 0x02000000>;\n"

    def _fake_repo(self, files: dict[str, str]) -> Path:
        tmp = Path(tempfile.mkdtemp())
        for rel, text in files.items():
            path = tmp / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return tmp

    def _run(self, files: dict[str, str], expected: int):
        saved_repo, saved_n = cc.REPO, cc.EXPECTED_FACTS
        cc.REPO = self._fake_repo(files)
        cc.EXPECTED_FACTS = expected
        try:
            return cc.build_claims()
        finally:
            cc.REPO, cc.EXPECTED_FACTS = saved_repo, saved_n

    def test_matching_count_passes(self):
        doc = self._run({"packaging/dt/t8103-ane.dts": self.T8103}, 2)
        self.assertEqual(len(doc["observations"]), 2)

    def test_wrong_reg_address_dropped_refused(self):
        # a reg float() can't parse ("0X", capital) emits no reg claim
        dts = self.T8103.replace("0x2 0x6bc04000", "0X2 0X6bc04000")
        with self.assertRaisesRegex(cc.ExtractError, "expected 2"):
            self._run({"packaging/dt/t8103-ane.dts": dts}, 2)

    def test_removed_reg_line_refused(self):
        with self.assertRaisesRegex(cc.ExtractError, "expected 2"):
            self._run({"packaging/dt/t8103-ane.dts": "ane: ane@26bc04000 {\n};\n"}, 2)

    def test_renamed_node_refused(self):
        dts = self.T8103.replace("ane: ane@26bc04000", "npu: npu@26bc04000")
        with self.assertRaisesRegex(cc.ExtractError, "expected 2"):
            self._run({"packaging/dt/t8103-ane.dts": dts}, 2)

    def test_removed_ane_reg_line_refused(self):
        with self.assertRaisesRegex(cc.ExtractError, "expected 1"):
            self._run({"packaging/dt/t6030-ane-dataonly.dts": "// ane-reg gone\n"}, 1)


class RealTreeSmoke(unittest.TestCase):
    def test_real_extraction_produces_well_formed_evidence(self):
        doc = cc.build_claims()
        self.assertEqual(doc["schema"], "coreglass/spec-evidence/v1")
        observations = doc["observations"]
        self.assertGreater(len(observations), 0, "the repo has machine-readable ANE facts; "
                                                 "a refactor must not return zero observations")
        known_chips = {c.upper() for c in set().union(*cc.DT_CHIP_MAP.values())}
        soc_dir = cc.REPO / "data" / "ane-soc"
        for path in soc_dir.glob("*.json"):
            record = json.loads(path.read_text(encoding="utf-8"))
            known_chips.add(record["soc"].upper())
        prefixes = {v[0] for v in cc.SPEC_MAP.values()}
        for obs in observations:
            self.assertEqual(set(obs) - {"note"}, {"invariant", "values"})
            prefix, _, chip = obs["invariant"].rpartition("-")
            self.assertIn(prefix, prefixes)
            self.assertIn(chip, known_chips)
            (_metric, base), = obs["values"].items()
            self.assertIsInstance(base, int)
            self.assertGreaterEqual(base, 0)
            self.assertTrue(obs.get("note", "").strip())
        # observations are sorted and unique per invariant
        names = [o["invariant"] for o in observations]
        self.assertEqual(names, sorted(names))
        self.assertEqual(len(names), len(set(names)))


if __name__ == "__main__":
    unittest.main()
