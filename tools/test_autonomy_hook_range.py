#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren / mlx-omarchy contributors.

"""Tests for the pre-push privacy hook's push-range rule (2026-11-29).

A rebase push re-points a stale branch onto current main, so the old
remote..local range spans main's own commits - content already public on
origin/main - and every rebase push was refused as a false positive.
Owner decision: the scan range excludes origin/main; a secret in a commit
NOT on origin/main still refuses.

Builds a synthetic repository:

    main:    A  <-  M   (M contains a pattern-matching line, already public)
    branch:  A <- C1 (clean) <- C2 (clean)          rebased onto main: A M C1' C2'
    stale:   the old remote tip = A + C1 + C2 on the pre-rebase base

Asserts pushed_commits for the rebase push excludes M (so the push is clean)
and that a commit carrying a private line outside main is still flagged.
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "autonomy-hooks"))
import privacy_check as hook


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args],
                   check=True, capture_output=True)


def commit_file(repo, name, text):
    (Path(repo) / name).write_text(text)
    git(repo, "add", name)
    git(repo, "-c", "user.email=t@example.com",
        "-c", "user.name=t", "commit", "-m", f"add {name}: {text[:20]}")


class PushRangeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.repo = Path(self.tmp) / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        # the fleet installs global hook paths; this test only needs raw git
        git(self.repo, "config", "core.hooksPath", "/nonexistent")
        git(self.repo, "-c", "user.email=t@example.com",
            "-c", "user.name=t", "commit", "--allow-empty", "-m", "A base")
        commit_file(self.repo, "public-private-format.txt",
                    # assembled so no single source line matches the scanner
                    "documented pattern example: " + "/home/" + "jdoe/old-config\n")
        self.main_tip = subprocess.run(
            ["git", "-C", str(self.repo), "rev-parse", "main"],
            capture_output=True, text=True, check=True).stdout.strip()
        git(self.repo, "checkout", "-q", "-b", "stale", "main~1")
        commit_file(self.repo, "feature-clean.txt", "a clean feature file\n")
        self.old_tip = subprocess.run(
            ["git", "-C", str(self.repo), "rev-parse", "stale"],
            capture_output=True, text=True, check=True).stdout.strip()
        git(self.repo, "checkout", "-q", "-b", "rebased", "main")
        git(self.repo, "cherry-pick", "stale")
        self.new_tip = subprocess.run(
            ["git", "-C", str(self.repo), "rev-parse", "rebased"],
            capture_output=True, text=True, check=True).stdout.strip()
        git(self.repo, "update-ref", "refs/remotes/origin/main", self.main_tip)
        self.regexes = hook.compile_patterns(str(self.repo))

    def test_rebase_push_excludes_main_commits(self):
        commits = hook.pushed_commits(str(self.repo), self.new_tip, self.old_tip)
        main_pattern_commit = subprocess.run(
            ["git", "-C", str(self.repo), "rev-parse", "main"],
            capture_output=True, text=True, check=True).stdout.strip()
        self.assertNotIn(main_pattern_commit, commits,
                         "main's own commit must not be rescanned")
        self.assertEqual(len(commits), 1,
                         "only the cherry-picked commit is scanned")
        blocked = hook.scan_commits(str(self.repo), commits, self.regexes)
        self.assertFalse(blocked,
                         "a rebase push of clean commits must be clean")

    def test_secret_outside_main_still_refuses(self):
        commits = hook.pushed_commits(str(self.repo), self.new_tip, self.old_tip)
        blocked = hook.scan_commits(str(self.repo), commits, self.regexes)
        self.assertFalse(blocked, "precondition: the cherry-pick alone is clean")
        commit_file(self.repo, "feature-secret.txt",
                    "config path: " + "/home/" + "jdoe/secrets.key\n")
        secret_tip = subprocess.run(
            ["git", "-C", str(self.repo), "rev-parse", "rebased"],
            capture_output=True, text=True, check=True).stdout.strip()
        commits = hook.pushed_commits(str(self.repo), secret_tip, self.new_tip)
        blocked = hook.scan_commits(str(self.repo), commits, self.regexes)
        self.assertTrue(
            blocked,
            "the /home/... private line in a pushed commit must refuse")
        # and pin the old (unfixed) behavior would also have flagged M:
        everything = subprocess.run(
            ["git", "-C", str(self.repo), "rev-list",
             f"{self.old_tip}..{self.new_tip}"],
            capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(len(everything), 2,
                         "the raw range really does span main's commit")


if __name__ == "__main__":
    unittest.main()
