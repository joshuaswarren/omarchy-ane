#!/usr/bin/env python3
"""Controls for tools/coreglass_numerics_bundle.py.

Builds synthetic repository trees in temporary directories: a clean tree
whose bundle was just refreshed must pass, and each failure shape the CI
gate exists for — an absent bundle, a hand-edited pack, a foreign schema,
a watched-surface edit after the refresh (stale), a moved watched-path
list — must fail. Run: python3 tools/test_coreglass_numerics_bundle.py -v
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import coreglass_numerics_bundle as cnb

def _invariants() -> list[dict]:
    """Every invariant the real pack must carry, in machine-checkable shape."""
    return [
        {"id": "NUM-BIT-DETERMINISM", "kind": "ulp", "statement": "s",
         "prov": "policy", "source": "synthetic", "dtypes": ["f16"], "max_ulp": 0},
        {"id": "NUM-ULP-ACCURACY", "kind": "ulp", "statement": "s",
         "prov": "policy", "source": "synthetic", "dtypes": ["f16"], "max_ulp": 1},
        {"id": "NUM-ULP-BATCH", "kind": "ulp", "statement": "s",
         "prov": "policy", "source": "synthetic", "dtypes": ["f16"], "max_ulp": 1},
        {"id": "NUM-KL-TOP-K", "kind": "limits", "statement": "s",
         "prov": "policy", "source": "synthetic",
         "metrics": {"kl_nats": {"min": 0, "max": 1}}},
        {"id": "RND-F16-NEAREST-EVEN", "kind": "rounding", "statement": "s",
         "prov": "documented", "source": "synthetic", "format": "f16",
         "mode": "nearest-even", "vectors": [{"input": "0x1.002p+0", "bits": "0x3c00"}]},
        {"id": "RND-F32-NEAREST-EVEN", "kind": "rounding", "statement": "s",
         "prov": "documented", "source": "synthetic", "format": "f32",
         "mode": "nearest-even", "vectors": [{"input": "0x1.000001p+0", "bits": "0x3f800000"}]},
        {"id": "RND-BF16-LOW-BITS-CLEAR", "kind": "representable", "statement": "s",
         "prov": "documented", "source": "synthetic", "format": "bf16"},
        {"id": "RND-ANE-ACCUMULATOR", "kind": "fixed-point", "statement": "s",
         "prov": "modeled", "source": "synthetic",
         "b_min": 4, "b_max": 31, "overflow_exponent": 31, "product_unit_exponent": 48},
    ]


PACK = {
    "schema": "coreglass/spec-pack/v1",
    "pack": "numerics",
    "title": "synthetic test pack",
    "invariants": _invariants(),
}
COMMIT = "0" * 40
COMMIT_DATE = "2026-12-25T12:04:34-06:00"


def make_tree(root: Path) -> None:
    """A minimal synthetic repo carrying every watched surface."""
    for rel in cnb.WATCHED_PATHS:
        p = root / rel
        if rel.endswith("/"):
            p.mkdir(parents=True, exist_ok=True)
            (p / "spec-file").write_text(f"content of {rel}\n")
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"content of {rel}\n")


def make_coreglass(root: Path) -> Path:
    cg = root / "coreglass-checkout" / "specs"
    cg.mkdir(parents=True)
    (cg / cnb.PACK_NAME).write_text(json.dumps(PACK, indent=2) + "\n")
    return root / "coreglass-checkout"


class BundleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cg-numerics-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "repo"
        self.root.mkdir()
        make_tree(self.root)
        self.coreglass = make_coreglass(self.tmp)

    def refresh(self) -> dict:
        return cnb.refresh(self.root, self.coreglass, COMMIT, COMMIT_DATE)

    # -- the control that must always pass --------------------------------

    def test_freshly_refreshed_bundle_passes(self) -> None:
        self.refresh()
        self.assertEqual(cnb.check(self.root), [])

    def test_refresh_records_pin_and_digest(self) -> None:
        meta = self.refresh()
        self.assertEqual(meta["coreglass_commit"], COMMIT)
        self.assertEqual(meta["coreglass_commit_date"], COMMIT_DATE)
        self.assertEqual(meta["numerics_spec_digest"], cnb.spec_digest(self.root))
        self.assertEqual(meta["watched_paths"], list(cnb.WATCHED_PATHS))
        self.assertEqual(meta["schema"], cnb.META_SCHEMA)

    def test_the_vendored_pack_is_byte_identical_to_the_source(self) -> None:
        self.refresh()
        vendored = (self.root / cnb.BUNDLE_DIR / cnb.PACK_NAME).read_bytes()
        source = (self.coreglass / "specs" / cnb.PACK_NAME).read_bytes()
        self.assertEqual(vendored, source)

    def test_digest_is_deterministic(self) -> None:
        self.assertEqual(cnb.spec_digest(self.root), cnb.spec_digest(self.root))

    # -- absent: the bundle is missing or was edited outside a refresh ----

    def test_missing_bundle_dir_fails_absent(self) -> None:
        failures = cnb.check(self.root)
        self.assertEqual(len(failures), 1)
        self.assertIn("absent:", failures[0])
        self.assertIn("numerics/rounding spec bundle is missing", failures[0])

    def test_missing_pack_file_fails_absent(self) -> None:
        self.refresh()
        (self.root / cnb.BUNDLE_DIR / cnb.PACK_NAME).unlink()
        failures = cnb.check(self.root)
        self.assertEqual(len(failures), 1)
        self.assertIn("absent:", failures[0])

    def test_missing_meta_file_fails_absent(self) -> None:
        self.refresh()
        (self.root / cnb.BUNDLE_DIR / cnb.META_NAME).unlink()
        failures = cnb.check(self.root)
        self.assertEqual(len(failures), 1)
        self.assertIn("absent:", failures[0])

    def test_hand_edited_pack_fails_absent(self) -> None:
        self.refresh()
        pack_path = self.root / cnb.BUNDLE_DIR / cnb.PACK_NAME
        edited = json.loads(pack_path.read_text())
        edited["invariants"][0]["max_ulp"] = 5  # quietly loosen the tolerance
        pack_path.write_text(json.dumps(edited, indent=2) + "\n")
        failures = cnb.check(self.root)
        self.assertTrue(any("edited outside a refresh" in f for f in failures))

    def test_foreign_pack_schema_fails(self) -> None:
        foreign = dict(PACK)
        foreign["pack"] = "ane-safety"
        (self.coreglass / "specs" / cnb.PACK_NAME).write_text(json.dumps(foreign))
        with self.assertRaises(SystemExit):
            self.refresh()

    def test_machine_incomplete_pack_fails_even_with_a_recomputed_hash(self) -> None:
        broken = json.loads(json.dumps(PACK))
        del broken["invariants"][0]["max_ulp"]  # an ulp invariant with no bound
        (self.coreglass / "specs" / cnb.PACK_NAME).write_text(json.dumps(broken))
        with self.assertRaises(SystemExit):
            self.refresh()

    def test_a_pack_that_lost_an_invariant_fails_the_machine_checks(self) -> None:
        broken = json.loads(json.dumps(PACK))
        broken["invariants"] = [
            inv for inv in broken["invariants"] if inv["id"] != "RND-ANE-ACCUMULATOR"]
        (self.coreglass / "specs" / cnb.PACK_NAME).write_text(json.dumps(broken))
        with self.assertRaises(SystemExit):
            self.refresh()

    def test_bad_meta_schema_fails(self) -> None:
        self.refresh()
        meta_path = self.root / cnb.BUNDLE_DIR / cnb.META_NAME
        meta = json.loads(meta_path.read_text())
        meta["schema"] = "omarchy-ane/coreglass-safety-bundle/v1"  # the other gate's
        meta_path.write_text(json.dumps(meta))
        failures = cnb.check(self.root)
        self.assertEqual(len(failures), 1)
        self.assertIn("absent:", failures[0])
        self.assertIn(cnb.META_SCHEMA, failures[0])

    def test_non_object_meta_fails_cleanly(self) -> None:
        self.refresh()
        (self.root / cnb.BUNDLE_DIR / cnb.META_NAME).write_text("[]")
        failures = cnb.check(self.root)
        self.assertEqual(len(failures), 1)
        self.assertIn("not a JSON object", failures[0])

    def test_non_object_pack_fails_cleanly(self) -> None:
        self.refresh()
        pack_path = self.root / cnb.BUNDLE_DIR / cnb.PACK_NAME
        pack_path.write_text("[]")
        pack_meta = json.loads((self.root / cnb.BUNDLE_DIR / cnb.META_NAME).read_text())
        pack_meta["packs"][cnb.PACK_NAME]["sha256"] = cnb._hash_file(pack_path)
        (self.root / cnb.BUNDLE_DIR / cnb.META_NAME).write_text(json.dumps(pack_meta))
        failures = cnb.check(self.root)
        self.assertTrue(any("not a JSON object" in f for f in failures))

    # -- stale: a watched surface changed without a refresh ---------------

    def test_watched_file_edit_after_refresh_fails_stale(self) -> None:
        self.refresh()
        (self.root / "tools/ane_accumulator.py").write_text("TOP = 1 << 30\n")
        failures = cnb.check(self.root)
        self.assertEqual(len(failures), 1)
        self.assertIn("stale:", failures[0])
        self.assertIn("tools/coreglass_numerics_bundle.py refresh", failures[0])

    def test_watched_file_added_after_refresh_fails_stale(self) -> None:
        self.refresh()
        (self.root / "receipts/2026-12-24-ane-accumulator-rule/extra.json").write_text("{}\n")
        self.assertNotEqual(cnb.check(self.root), [])

    def test_watched_file_deleted_after_refresh_fails_stale(self) -> None:
        self.refresh()
        (self.root / "tests/ane_f16_add_harness.c").unlink()
        self.assertNotEqual(cnb.check(self.root), [])

    def test_unwatched_edit_does_not_fail(self) -> None:
        self.refresh()
        (self.root / "docs/t6021-ane-bringup-findings.md").write_text("unwatched\n")
        self.assertEqual(cnb.check(self.root), [])

    def test_rerefresh_after_edit_passes(self) -> None:
        self.refresh()
        (self.root / "docs/ane-binary-point.md").write_text("revised\n")
        self.assertNotEqual(cnb.check(self.root), [])
        self.refresh()
        self.assertEqual(cnb.check(self.root), [])

    def test_moved_watched_path_list_fails_stale(self) -> None:
        self.refresh()
        meta_path = self.root / cnb.BUNDLE_DIR / cnb.META_NAME
        meta = json.loads(meta_path.read_text())
        meta["watched_paths"] = list(cnb.WATCHED_PATHS) + ["tools/island_ref.py"]
        meta_path.write_text(json.dumps(meta))
        failures = cnb.check(self.root)
        self.assertTrue(any("watched-path list" in f for f in failures))

    def test_missing_watched_surface_is_an_error(self) -> None:
        (self.root / "docs/ane-binary-point.md").unlink()
        with self.assertRaisesRegex(KeyError, "watched path missing"):
            cnb.spec_digest(self.root)

    # -- refresh refusals --------------------------------------------------

    def test_refresh_refuses_missing_pack(self) -> None:
        with self.assertRaises(SystemExit):
            cnb.refresh(self.root, self.tmp / "nowhere", COMMIT, COMMIT_DATE)

    # -- the digest sees the repo like git does ---------------------------

    def test_gitignored_build_artifacts_are_invisible(self) -> None:
        self.refresh()
        receipt = self.root / "receipts/2026-12-24-ane-accumulator-rule"
        (receipt / "rows.json").write_text("{}\n")
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True)
        baseline = cnb.spec_digest(self.root)
        (receipt / "rows.json.dump").write_text("build junk\n")
        (self.root / ".gitignore").write_text("*.dump\n")
        self.assertEqual(cnb.spec_digest(self.root), baseline)

    def test_non_git_tree_falls_back_to_every_file(self) -> None:
        digest = cnb.spec_digest(self.root)
        self.assertEqual(len(digest), 64)


class RefreshCli(unittest.TestCase):
    def test_cli_refresh_with_explicit_commit(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="cg-numerics-cli-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        root = tmp / "repo"
        root.mkdir()
        make_tree(root)
        coreglass = make_coreglass(tmp)
        done = subprocess.run(
            [sys.executable, str(Path(cnb.__file__)), "--root", str(root),
             "refresh", "--coreglass", str(coreglass), "--commit", COMMIT,
             "--commit-date", COMMIT_DATE],
            capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("refreshed", done.stdout)
        check = subprocess.run(
            [sys.executable, str(Path(cnb.__file__)), "--root", str(root), "check"],
            capture_output=True, text=True, check=False)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertIn("present and current", check.stdout)


class WorkflowWiring(unittest.TestCase):
    """The acceptance surface: an exactly named job on every pull request."""

    @classmethod
    def setUpClass(cls) -> None:
        repo = Path(__file__).resolve().parent.parent
        cls.text = (repo / ".github/workflows/coreglass-numerics-spec.yml").read_text()

    def test_the_ci_job_is_named_coreglass_numerics_spec(self) -> None:
        self.assertTrue(self.text.startswith("name: coreglass-numerics-spec\n"))
        self.assertIn("\n  coreglass-numerics-spec:\n", self.text)
        self.assertIn("    name: coreglass-numerics-spec\n", self.text)

    def test_the_job_runs_on_every_pull_request_without_a_paths_filter(self) -> None:
        self.assertIn("\n  pull_request:\n", self.text)
        trigger = self.text.split("\n  pull_request:\n", 1)[1]
        trigger = trigger.split("\n  workflow_dispatch:", 1)[0]
        self.assertNotIn("paths:", trigger)

    def test_the_job_runs_the_controls_and_the_freshness_gate(self) -> None:
        self.assertIn("run: python3 tools/test_coreglass_numerics_bundle.py -v", self.text)
        self.assertIn("run: python3 tools/coreglass_numerics_bundle.py check", self.text)
        self.assertIn("cmp specs/coreglass/numerics.json", self.text)

    def test_the_job_still_judges_the_claims(self) -> None:
        self.assertIn("run: python3 tools/coreglass_numerics_claims.py --out evidence.json",
                      self.text)
        self.assertIn("python3 -m coreglass check-specs evidence.json", self.text)


if __name__ == "__main__":
    unittest.main()
