#!/usr/bin/env python3
"""packaging/omarchy-ane-smoke call-loop classification.

The ABI-3 case is issue #869: an in-tree ane_t6021 bound on T8112 reports
ABI 3, the packaged H14 .anec cannot load there ("not an HWX container"),
and the smoke must report exit 2 (unavailable), not a 0/20 bit-exact FAIL.
"""
import importlib.machinery
import importlib.util
import stat
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "omarchy_ane_smoke", ROOT / "packaging" / "omarchy-ane-smoke",
    loader=importlib.machinery.SourceFileLoader(
        "omarchy_ane_smoke", str(ROOT / "packaging" / "omarchy-ane-smoke")))
smoke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(smoke)


def runner(tmp_path, text):
    script = tmp_path / "omarchy-ane-run"
    script.write_text(f"#!/bin/sh\necho '{text}' >&2\nexit 1\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


def calls(tmp_path, stderr_text):
    return smoke.calls(runner(tmp_path, stderr_text),
                       tmp_path / "program-0.anec", "t8112",
                       time.monotonic() + 30, 30)


def test_abi3_program_rejection_is_unavailable(tmp_path):
    with pytest.raises(smoke.Unavailable, match="ABI cannot load"):
        calls(tmp_path, "omarchy-ane-run: not an HWX container")


def test_abi3_port_table_rejection_is_unavailable(tmp_path):
    with pytest.raises(smoke.Unavailable, match="no program"):
        calls(tmp_path, "port tables are not used on the ABI-3 HWX path")


def test_abi3_bo_init_rejection_is_unavailable(tmp_path):
    # rjianwei's #869 follow-up: the 0.5.14-1 packaged binary on an ABI-3
    # H14 node reports "LIBANE: ERR: DRM_IOCTL_ANE_BO_INIT failed with
    # 0xffffffff" before any program load -- the same unavailable
    # combination, so it must classify exit 2, not a 0/20 FAIL.
    with pytest.raises(smoke.Unavailable, match="ABI cannot load"):
        calls(tmp_path,
              "LIBANE: ERR: DRM_IOCTL_ANE_BO_INIT failed with 0xffffffff")


def test_generic_failure_reports_runner_stderr(tmp_path):
    _, _, exact, problem, _ = calls(tmp_path, "ane_t6021: exec timed out")
    assert exact == 0
    assert "output surface has 0 bytes" in problem
    assert "runner: omarchy-ane-run" not in problem  # stub echoes bare text
    assert "exec timed out" in problem
