# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""The promotion workflow fails on a release manifest with fewer than four families (G48).

Runs the commands of promotion.yml's release-families job, read from the
workflow itself, with a stub gh that serves the manifest attached to the release.
"""
import json
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/promotion.yml"
THREE = ROOT / "tools/fixtures/release_manifest/three_families.json"
GH = """#!/bin/sh
[ "$1 $2 $3" = "release download v9.9.9" ] || exit 2
case "$*" in *"--pattern release-manifest.json"*--clobber*) ;; *) exit 2 ;; esac
cp attached.json release-manifest.json
"""


def four_families():
    manifest = json.loads(THREE.read_text())
    manifest["families"]["M6"] = {"default_on": True, "default_on_socs": ["t8152"]}
    return json.dumps(manifest)


def run_job(tmp_path, attached, uploaded):
    """Run the job's commands in order: `attached` is on the release (None: the run
    cut no release), `uploaded` is the run's artifact."""
    job = re.search(r"^  release-families:\n((?:    .*\n|\n)+)", WORKFLOW.read_text(), re.M).group(1)
    assert "continue-on-error" not in job
    commands = re.findall(r"^        run: (.+)$", job, re.M)
    assert len(commands) == 2, commands
    # Only the download is conditional, and only on this run having cut a release.
    assert re.findall(r"^        if: (.+)$", job, re.M) == ["needs.release.outputs.tag != ''"]
    assert job.index("        if: ") < job.index(commands[0]) < job.index("      - name: the manifest has")
    if attached is None:
        del commands[0]

    (tmp_path / "tools").symlink_to(ROOT / "tools")
    (tmp_path / "release-manifest.json").write_text(uploaded)
    (tmp_path / "attached.json").write_text(attached or "")
    stub = tmp_path / "bin/gh"
    stub.parent.mkdir()
    stub.write_text(GH)
    stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{stub.parent}:{os.environ['PATH']}", "TAG": "v9.9.9",
           "GITHUB_REPOSITORY": "t/repo"}
    return subprocess.run(["bash", "-e", "-c", "\n".join(commands)], cwd=tmp_path, env=env,
                          capture_output=True, text=True)


def test_three_attached_families_fail_the_pipeline(tmp_path):
    # The uploaded copy has all four, so only the attached manifest can fail the job.
    run = run_job(tmp_path, attached=THREE.read_text(), uploaded=four_families())
    assert run.returncode == 1, run
    assert 'got M6="missing"' in run.stderr


def test_three_uploaded_families_fail_a_dispatch_without_a_release(tmp_path):
    run = run_job(tmp_path, attached=None, uploaded=THREE.read_text())
    assert run.returncode == 1, run
    assert 'got M6="missing"' in run.stderr


def test_four_attached_families_pass_the_pipeline(tmp_path):
    run = run_job(tmp_path, attached=four_families(), uploaded=THREE.read_text())
    assert run.returncode == 0, run
