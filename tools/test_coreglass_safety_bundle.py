#!/usr/bin/env python3
"""Controls for tools/coreglass_safety_bundle.py.

Builds synthetic repository trees in temporary directories: a clean tree
whose bundle was just refreshed must pass, and each failure shape the CI
gate exists for — an absent bundle, a hand-edited pack, a foreign schema,
a watched-surface edit after the refresh (stale), a moved watched-path
list — must fail. Run: python3 tools/test_coreglass_safety_bundle.py -v
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import coreglass_safety_bundle as csb

PACK = {
    "schema": "coreglass/spec-pack/v1",
    "pack": "ane-safety",
    "title": "synthetic test pack",
    "invariants": [{"id": "ANE-TEST", "kind": "limits", "statement": "x",
                    "prov": "documented", "source": "synthetic",
                    "metrics": {"a": {"min": 0, "max": 1}}}],
}
COMMIT = "0" * 40
COMMIT_DATE = "2026-12-25T12:04:34-06:00"


def make_tree(root: Path) -> None:
    """A minimal synthetic repo carrying every watched surface."""
    for rel in csb.WATCHED_PATHS:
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
    (cg / csb.PACK_NAME).write_text(json.dumps(PACK, indent=2) + "\n")
    return root / "coreglass-checkout"


class BundleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cg-safety-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "repo"
        self.root.mkdir()
        make_tree(self.root)
        self.coreglass = make_coreglass(self.tmp)

    def refresh(self) -> None:
        csb.refresh(self.root, self.coreglass, COMMIT, COMMIT_DATE)

    # -- the control that must always pass --------------------------------
    def test_freshly_refreshed_bundle_passes(self) -> None:
        self.refresh()
        self.assertEqual(csb.check(self.root), [])

    def test_refresh_records_pin_and_digest(self) -> None:
        meta = csb.refresh(self.root, self.coreglass, COMMIT, COMMIT_DATE)
        self.assertEqual(meta["coreglass_commit"], COMMIT)
        self.assertEqual(meta["coreglass_commit_date"], COMMIT_DATE)
        self.assertEqual(meta["schema"], csb.META_SCHEMA)
        self.assertEqual(meta["ane_spec_digest"], csb.spec_digest(self.root))
        self.assertEqual(meta["watched_paths"], list(csb.WATCHED_PATHS))

    def test_digest_is_deterministic(self) -> None:
        self.assertEqual(csb.spec_digest(self.root), csb.spec_digest(self.root))

    # -- absent ------------------------------------------------------------
    def test_missing_bundle_dir_fails_absent(self) -> None:
        failures = csb.check(self.root)
        self.assertEqual(len(failures), 1)
        self.assertIn("absent", failures[0])

    def test_missing_pack_file_fails_absent(self) -> None:
        self.refresh()
        (self.root / csb.BUNDLE_DIR / csb.PACK_NAME).unlink()
        self.assertTrue(any("absent" in f for f in csb.check(self.root)))

    def test_missing_meta_file_fails_absent(self) -> None:
        self.refresh()
        (self.root / csb.BUNDLE_DIR / csb.META_NAME).unlink()
        self.assertTrue(any("absent" in f for f in csb.check(self.root)))

    def test_hand_edited_pack_fails_absent(self) -> None:
        self.refresh()
        pack = self.root / csb.BUNDLE_DIR / csb.PACK_NAME
        pack.write_text(pack.read_text() + "\n# edited\n")
        self.assertTrue(any("absent" in f and "edited outside a refresh" in f
                            for f in csb.check(self.root)))

    def test_foreign_pack_schema_fails(self) -> None:
        self.refresh()
        bad = dict(PACK, schema="something/else")
        (self.root / csb.BUNDLE_DIR / csb.PACK_NAME).write_text(json.dumps(bad))
        self.assertTrue(any("absent" in f for f in csb.check(self.root)))

    def test_machine_incomplete_pack_fails_even_with_a_recomputed_hash(self) -> None:
        self.refresh()
        bad = json.loads(json.dumps(PACK))
        del bad["invariants"][0]["metrics"]
        pack_path = self.root / csb.BUNDLE_DIR / csb.PACK_NAME
        pack_path.write_text(json.dumps(bad))
        meta_path = self.root / csb.BUNDLE_DIR / csb.META_NAME
        meta = json.loads(meta_path.read_text())
        meta["packs"][csb.PACK_NAME]["sha256"] = csb._hash_file(pack_path)
        meta_path.write_text(json.dumps(meta))
        self.assertTrue(any("machine-checks" in f for f in csb.check(self.root)))

    def test_bad_meta_schema_fails(self) -> None:
        self.refresh()
        meta_path = self.root / csb.BUNDLE_DIR / csb.META_NAME
        meta = json.loads(meta_path.read_text())
        meta["schema"] = "forged"
        meta_path.write_text(json.dumps(meta))
        self.assertTrue(any("absent" in f for f in csb.check(self.root)))

    def test_non_object_meta_fails_cleanly(self) -> None:
        self.refresh()
        (self.root / csb.BUNDLE_DIR / csb.META_NAME).write_text("[]\n")
        failures = csb.check(self.root)
        self.assertTrue(any("root is not a JSON object" in f for f in failures), failures)

    def test_non_object_pack_fails_cleanly(self) -> None:
        self.refresh()
        pack_path = self.root / csb.BUNDLE_DIR / csb.PACK_NAME
        pack_path.write_text("[]\n")
        meta_path = self.root / csb.BUNDLE_DIR / csb.META_NAME
        meta = json.loads(meta_path.read_text())
        meta["packs"][csb.PACK_NAME]["sha256"] = csb._hash_file(pack_path)
        meta_path.write_text(json.dumps(meta))
        failures = csb.check(self.root)
        self.assertTrue(any("root is not a JSON object" in f for f in failures), failures)

    # -- stale -------------------------------------------------------------
    def test_watched_file_edit_after_refresh_fails_stale(self) -> None:
        self.refresh()
        note = self.root / "ane" / "spec-file"
        note.write_text(note.read_text() + "a driver behaviour changed\n")
        failures = csb.check(self.root)
        self.assertTrue(any("stale" in f for f in failures), failures)
        self.assertTrue(any("older than the last ANE change" in f for f in failures))

    def test_watched_file_added_after_refresh_fails_stale(self) -> None:
        self.refresh()
        (self.root / "ane" / "new-spec-file").write_text("new surface\n")
        self.assertTrue(any("stale" in f for f in csb.check(self.root)))

    def test_watched_file_deleted_after_refresh_fails_stale(self) -> None:
        (self.root / "rtkit" / "second-spec-file").write_text("kept\n")
        self.refresh()
        (self.root / "rtkit" / "spec-file").unlink()
        self.assertTrue(any("stale" in f for f in csb.check(self.root)))

    def test_unwatched_edit_does_not_fail(self) -> None:
        self.refresh()
        misc = self.root / "README.md"
        misc.write_text("unwatched documentation\n")
        self.assertEqual(csb.check(self.root), [])

    def test_rerefresh_after_edit_passes(self) -> None:
        self.refresh()
        note = self.root / "ane" / "spec-file"
        note.write_text("changed\n")
        self.assertTrue(csb.check(self.root))
        self.refresh()
        self.assertEqual(csb.check(self.root), [])

    def test_moved_watched_path_list_fails_stale(self) -> None:
        self.refresh()
        meta_path = self.root / csb.BUNDLE_DIR / csb.META_NAME
        meta = json.loads(meta_path.read_text())
        meta["watched_paths"] = list(csb.WATCHED_PATHS) + ["gone/"]
        meta_path.write_text(json.dumps(meta))
        self.assertTrue(any("stale" in f for f in csb.check(self.root)))

    def test_missing_watched_surface_is_an_error(self) -> None:
        self.refresh()
        shutil.rmtree(self.root / "ane")
        self.assertTrue(any("error" in f or "stale" in f for f in csb.check(self.root)))

    # -- refresh refuses foreign input -------------------------------------
    def test_refresh_refuses_foreign_pack(self) -> None:
        bad = dict(PACK, pack="not-ane-safety")
        (self.coreglass / "specs" / csb.PACK_NAME).write_text(json.dumps(bad))
        with self.assertRaises(SystemExit):
            csb.refresh(self.root, self.coreglass, COMMIT, COMMIT_DATE)

    def test_refresh_refuses_machine_incomplete_pack(self) -> None:
        bad = json.loads(json.dumps(PACK))
        bad["invariants"][0]["kind"] = "unrecognised-kind"
        (self.coreglass / "specs" / csb.PACK_NAME).write_text(json.dumps(bad))
        with self.assertRaises(SystemExit):
            csb.refresh(self.root, self.coreglass, COMMIT, COMMIT_DATE)

    def test_refresh_refuses_non_object_pack(self) -> None:
        (self.coreglass / "specs" / csb.PACK_NAME).write_text("[]\n")
        with self.assertRaises(SystemExit):
            csb.refresh(self.root, self.coreglass, COMMIT, COMMIT_DATE)

    def test_refresh_refuses_missing_pack(self) -> None:
        (self.coreglass / "specs" / csb.PACK_NAME).unlink()
        with self.assertRaises(SystemExit):
            csb.refresh(self.root, self.coreglass, COMMIT, COMMIT_DATE)

    # -- git-aware file enumeration -----------------------------------------
    def test_gitignored_build_artifacts_are_invisible(self) -> None:
        # A kernel build inside a dirty developer tree must digest the same
        # files as a clean CI checkout, or the gate could never go green.
        self._git_init()
        (self.root / ".gitignore").write_text("*.o\n*.ko\n.tmp_versions/\n")
        before = csb.spec_digest(self.root)
        (self.root / "ane" / "ane.o").write_bytes(b"object file")
        (self.root / "ane" / "ane.ko").write_bytes(b"module")
        (self.root / "ane" / ".tmp_versions").mkdir()
        (self.root / "ane" / ".tmp_versions" / "ane.mod").write_text("x")
        self.assertEqual(csb.spec_digest(self.root), before)

    def test_unstaged_new_spec_file_is_visible(self) -> None:
        # Not-yet-committed spec work must still move the digest: a developer
        # who refreshes before `git add` must not bake a bundle CI rejects.
        self._git_init()
        before = csb.spec_digest(self.root)
        (self.root / "ane" / "new-spec").write_text("untracked spec work\n")
        self.assertNotEqual(csb.spec_digest(self.root), before)

    def test_non_git_tree_falls_back_to_every_file(self) -> None:
        before = csb.spec_digest(self.root)
        (self.root / "ane" / "ane.o").write_bytes(b"object file")
        self.assertNotEqual(csb.spec_digest(self.root), before)

    def _git_init(self) -> None:
        import subprocess
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)

    # -- CLI ---------------------------------------------------------------
    def test_cli_check_exit_codes(self) -> None:
        self.assertEqual(csb.main(["--root", str(self.root), "check"]), 1)
        self.refresh()
        self.assertEqual(csb.main(["--root", str(self.root), "check"]), 0)

    def test_cli_deliberately_stale_bundle_exits_nonzero(self) -> None:
        self.refresh()
        (self.root / "ane" / "spec-file").write_text("deliberately stale spec surface\n")
        self.assertEqual(csb.main(["--root", str(self.root), "check"]), 1)

    def test_cli_refresh_with_explicit_commit(self) -> None:
        rc = csb.main(["--root", str(self.root), "refresh",
                       "--coreglass", str(self.coreglass),
                       "--commit", COMMIT, "--commit-date", COMMIT_DATE])
        self.assertEqual(rc, 0)
        self.assertEqual(csb.check(self.root), [])


class WorkflowWiring(unittest.TestCase):
    """The acceptance surface: an exactly named job on every pull request."""

    @classmethod
    def setUpClass(cls) -> None:
        repo = Path(__file__).resolve().parent.parent
        cls.text = (repo / ".github/workflows/coreglass-ane-safety-spec.yml").read_text()

    def test_the_ci_job_is_named_coreglass_ane_safety_spec(self) -> None:
        self.assertTrue(self.text.startswith("name: coreglass-ane-safety-spec\n"))
        self.assertIn("\n  coreglass-ane-safety-spec:\n", self.text)
        self.assertIn("    name: coreglass-ane-safety-spec\n", self.text)

    def test_the_job_runs_on_every_pull_request_without_a_paths_filter(self) -> None:
        self.assertIn("\n  pull_request:\n", self.text)
        trigger = self.text.split("\n  pull_request:\n", 1)[1]
        trigger = trigger.split("\n  workflow_dispatch:", 1)[0]
        self.assertNotIn("paths:", trigger)

    def test_the_job_runs_the_machine_checkable_controls_and_freshness_gate(self) -> None:
        self.assertIn("run: python3 tools/test_coreglass_safety_bundle.py -v", self.text)
        self.assertIn("run: python3 tools/coreglass_safety_bundle.py check", self.text)


if __name__ == "__main__":
    unittest.main()
