#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""Controls for tools/release_manifest.py, synthetic trees only except the
last class. A freshly written manifest must pass both `check` and `gate`, and
each failure shape the CI four-family gate exists for — an absent manifest, a
stale one, a missing family, a false or non-boolean default_on, a malformed
or foreign-schema file — must fail. Run: python3 tools/test_release_manifest.py -v
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

import release_manifest as rm

HEADER = """\
# Device tree overlays the package installs.
# PREFIX  SOURCE                          STATE
"""

# The real table's shape, including the rows that must not count: the
# t6021 uboot-serial opt-in overlay and the t6002 die-1 row.
ROWS = (
    ("t8103", "t8103-ane.dts", "enabled"),
    ("t6000", "t6000-ane.dts", "enabled"),
    ("t6001", "t6001-ane.dts", "enabled"),
    ("t6002", "t6002-ane.dts", "enabled"),
    ("t8112", "t8112-ane.dts", "enabled"),
    ("t6020", "t6020-ane.dts", "enabled"),
    ("t6021", "t6021-ane.dts", "enabled"),
    ("t6021", "t6021-uboot-serial-stdin.dts", "opt-in"),
    ("t6022", "t6022-ane.dts", "enabled"),
    ("t6002", "t6002-ane-die1.dts", "enabled"),
)


def make_tree(root: Path, states: dict | None = None) -> Path:
    """A synthetic repo whose overlays table is ROWS with per-row overrides."""
    states = states or {}
    lines = [HEADER]
    for prefix, src, state in ROWS:
        lines.append(f"{prefix} {src} {states.get((prefix, src), state)}\n")
    overlays = root / rm.OVERLAYS
    overlays.parent.mkdir(parents=True, exist_ok=True)
    overlays.write_text("".join(lines))
    return root


def manifest_with(edits) -> dict:
    """A well-formed manifest dict with edits applied to a copy."""
    data = json.loads(json.dumps({
        "schema": rm.SCHEMA,
        "source": {"overlays": rm.OVERLAYS, "overlays_sha256": "0" * 64},
        "families": {name: {"default_on": True} for name in rm.FAMILIES},
    }))
    edits(data)
    return data


class TreeCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="release-manifest-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = make_tree(self.tmp / "repo")
        self.path = self.tmp / "release-manifest.json"

    def write(self) -> None:
        self.assertEqual(rm.write(self.root, self.path), [])

    # -- the controls that must always pass --------------------------------
    def test_freshly_written_manifest_passes_check_and_gate(self) -> None:
        self.write()
        self.assertEqual(rm.check(self.root, self.path), [])
        self.assertEqual(rm.gate(self.path), [])

    def test_render_is_deterministic(self) -> None:
        self.assertEqual(rm.render(self.root), rm.render(self.root))

    def test_every_family_is_default_on_when_every_chip_is_enabled(self) -> None:
        data = rm.generate(self.root)
        self.assertEqual(set(data["families"]), set(rm.FAMILIES))
        for name, fam in data["families"].items():
            self.assertIs(fam["default_on"], True, name)
            self.assertTrue(all(fam["chips"].values()), name)

    def test_opt_in_and_die1_rows_never_count_but_do_no_harm(self) -> None:
        # ROWS already carries both; the control above proves they do not
        # count against a family whose die-0 rows are enabled.
        data = rm.generate(self.root)
        self.assertNotIn("t6021-uboot-serial-stdin", json.dumps(data["families"]))

    # -- generation semantics ----------------------------------------------
    def test_one_opt_in_chip_drops_its_family_only(self) -> None:
        make_tree(self.root, {("t6021", "t6021-ane.dts"): "opt-in"})
        data = rm.generate(self.root)
        self.assertIs(data["families"]["t602x"]["default_on"], False)
        self.assertIs(data["families"]["t602x"]["chips"]["t6021"], False)
        self.assertIs(data["families"]["t602x"]["chips"]["t6020"], True)
        for name in ("t8103", "t600x", "t8112"):
            self.assertIs(data["families"][name]["default_on"], True, name)

    def test_die1_row_alone_never_makes_a_chip_default_on(self) -> None:
        make_tree(self.root, {("t6002", "t6002-ane.dts"): "opt-in"})
        # t6002-ane-die1.dts stays enabled: die 1 cannot cover die 0.
        data = rm.generate(self.root)
        self.assertIs(data["families"]["t600x"]["chips"]["t6002"], False)
        self.assertIs(data["families"]["t600x"]["default_on"], False)

    # -- staleness -----------------------------------------------------------
    def test_missing_table_row_makes_the_committed_manifest_stale(self) -> None:
        self.write()
        make_tree(self.root, {("t8112", "t8112-ane.dts"): "opt-in"})
        failures = rm.check(self.root, self.path)
        self.assertEqual(len(failures), 1)
        self.assertIn("stale", failures[0])

    def test_absent_manifest_fails_check_absent(self) -> None:
        failures = rm.check(self.root, self.path)
        self.assertEqual(len(failures), 1)
        self.assertIn("absent", failures[0])

    # -- the gate ------------------------------------------------------------
    def test_absent_manifest_fails_gate(self) -> None:
        failures = rm.gate(self.path)
        self.assertEqual(len(failures), 1)
        self.assertIn("absent", failures[0])

    def gate_of(self, data) -> list:
        self.path.write_text(json.dumps(data) + "\n")
        return rm.gate(self.path)

    def test_manifest_with_all_four_default_on_passes(self) -> None:
        self.assertEqual(self.gate_of(manifest_with(lambda d: None)), [])

    def test_missing_family_fails_by_name(self) -> None:
        failures = self.gate_of(manifest_with(lambda d: d["families"].pop("t8112")))
        self.assertEqual(len(failures), 1)
        self.assertIn("t8112", failures[0])
        self.assertIn("missing", failures[0])

    def test_false_default_on_fails_by_name(self) -> None:
        def edit(d):
            d["families"]["t600x"]["default_on"] = False
        failures = self.gate_of(manifest_with(edit))
        self.assertEqual(len(failures), 1)
        self.assertIn("t600x", failures[0])
        self.assertIn("default_on", failures[0])

    def test_missing_default_on_key_fails_closed(self) -> None:
        def edit(d):
            del d["families"]["t8103"]["default_on"]
        failures = self.gate_of(manifest_with(edit))
        self.assertEqual(len(failures), 1)
        self.assertIn("t8103", failures[0])

    def test_truthy_non_boolean_default_on_fails_closed(self) -> None:
        def edit(d):
            d["families"]["t602x"]["default_on"] = "yes"
        failures = self.gate_of(manifest_with(edit))
        self.assertEqual(len(failures), 1)
        self.assertIn("t602x", failures[0])

    def test_two_bad_families_fail_together(self) -> None:
        def edit(d):
            d["families"].pop("t600x")
            d["families"]["t602x"]["default_on"] = False
        failures = self.gate_of(manifest_with(edit))
        self.assertEqual(len(failures), 2)

    def test_malformed_json_fails(self) -> None:
        self.path.write_text("{not json\n")
        failures = rm.gate(self.path)
        self.assertEqual(len(failures), 1)
        self.assertIn("not valid JSON", failures[0])

    def test_foreign_schema_fails(self) -> None:
        failures = self.gate_of(manifest_with(lambda d: d.update(schema="other/v9")))
        self.assertEqual(len(failures), 1)
        self.assertIn("schema", failures[0])

    def test_families_must_be_an_object(self) -> None:
        failures = self.gate_of(manifest_with(lambda d: d.update(families=[])))
        self.assertEqual(len(failures), 1)
        self.assertIn("families", failures[0])


class RealTree(unittest.TestCase):
    """The committed release-manifest.json of this checkout: the same steps
    the CI job runs, so a forgotten regeneration fails locally first."""

    def test_committed_manifest_is_fresh(self) -> None:
        self.assertEqual(rm.check(rm.REPO, rm.REPO / rm.MANIFEST), [])

    def test_committed_manifest_passes_the_four_family_gate(self) -> None:
        self.assertEqual(rm.gate(rm.REPO / rm.MANIFEST), [])


if __name__ == "__main__":
    unittest.main()
