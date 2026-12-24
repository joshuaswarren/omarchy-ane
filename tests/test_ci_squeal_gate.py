"""Contract pins for the Squeal CI gate (tools/ci*/ci_squeal_gate.py).

The vacuous-skip hazard w99/w71 caught on coreglass#62: an EMPTY selected
list returned 0 - "skipping the full lane loop" - even when squeal's own
report said code 3 (narrow run matched nothing: no refs/squeal baseline
yet, or a diff outside the import graph). CI then passed having verified
nothing. These pins freeze the full exit-code contract, empty case first.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

GATE = (Path(__file__).resolve().parents[1]
        / "tools" / "ci" / "ci_squeal_gate.py")


def run_gate(report) -> int:
    import tempfile

    if isinstance(report, Path):
        report_path = report
    else:
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False) as handle:
            handle.write(report if isinstance(report, str) else json.dumps(report))
            report_path = Path(handle.name)
    return subprocess.run(
        [sys.executable, str(GATE), str(report_path)],
        capture_output=True, text=True).returncode


def test_empty_selection_falls_back_even_with_clean_code():
    assert run_gate({"selected": [], "code": 0}) == 3


def test_empty_selection_with_code_3_falls_back():
    assert run_gate({"selected": [], "code": 3}) == 3


def test_all_passed_skips_the_loop():
    assert run_gate({"selected": [
        {"path": "tests/test_a.py", "verdict": "passed"},
        {"path": "tests/test_b.py", "verdict": "skipped"},
    ], "code": 0}) == 0


def test_all_skipped_falls_back_even_with_clean_code():
    # every selected file skipped: nothing actually ran, so a clean code
    # proves nothing and only the full loop is evidence (wFW finding)
    assert run_gate({"selected": [
        {"path": "tests/test_a.py", "verdict": "skipped"},
        {"path": "tests/test_b.py", "verdict": "skipped"},
    ], "code": 0}) == 3


def test_any_failure_is_fatal_without_fallback():
    assert run_gate({"selected": [
        {"path": "tests/test_a.py", "verdict": "passed"},
        {"path": "tests/test_b.py", "verdict": "failed"},
    ], "code": 1}) == 1


def test_missing_selected_block_keeps_clean_code_shortcut():
    assert run_gate({"code": 0}) == 0
    assert run_gate({"code": 2}) == 3


def test_garbage_is_inconclusive():
    assert run_gate("not json") == 3


# What the pinned Squeal 0.1.812 wrote for a pull request that changes a driver
# source and one test file (main 00541092, 2026-12-24), cut to the fields a
# reader needs.
A_TEST_FILE_AND_A_DRIVER_SOURCE = {
    "changedPaths": ["ane/h18/ane_h18_main.c", "tests/test_ci_squeal_gate.py"],
    "code": 3,
    "unmatched": ["ane/h18/ane_h18_main.c"],
    "wholeGroup": False,
    "selected": [{"path": "tests/test_ci_squeal_gate.py", "project": "tests",
                  "verdict": "passed"}],
    "verdict": {"code": 3,
                "line": "Selected test files of group pytest have no verdict: "
                        "ane/h18/ane_h18_main.c selects no test file of any group"}}


def test_a_changed_path_that_selects_no_test_file_falls_back_though_the_file_that_ran_passed():
    # squeal itself calls this run inconclusive; one passing file does not
    # vouch for the driver source
    assert run_gate(A_TEST_FILE_AND_A_DRIVER_SOURCE) == 3
    passed = [{"path": "tests/test_a.py", "verdict": "passed"}]
    # the list alone decides, whatever code comes with it
    for unmatched in (["tools/ane-run.c"], "tools/ane-run.c"):
        assert run_gate({"selected": passed, "code": 0,
                         "unmatched": unmatched}) == 3, unmatched
    assert run_gate({"selected": passed, "code": 0, "unmatched": []}) == 0


def test_a_code_from_squeal_other_than_0_falls_back_though_every_selected_file_passed():
    passed = [{"path": "tests/test_a.py", "verdict": "passed"},
              {"path": "tests/test_b.py", "verdict": "passed"}]
    for code in (3, 1, 2, None, "0"):
        assert run_gate({"selected": passed, "code": code,
                         "unmatched": []}) == 3, code
    assert run_gate({"selected": passed}) == 3  # no code at all


def test_a_failure_still_fails_the_job_when_a_changed_path_selects_no_test_file():
    failed = [{"path": "tests/test_a.py", "verdict": "failed"}]
    assert run_gate({"selected": failed, "code": 1,
                     "unmatched": ["ane/h18/ane_h18_main.c"]}) == 1


def test_unmatched_paths_fall_back_when_the_report_has_no_selected_block():
    # whole-group and early-exit reports carry no "selected": a clean code 0
    # still does not vouch for a changed path that selected no test file
    assert run_gate({"code": 0, "unmatched": ["ane/h18/ane_h18_main.c"]}) == 3
    assert run_gate({"code": 0}) == 0  # a clean run with nothing unmatched
    assert run_gate({"code": 3, "unmatched": ["tools/ane-run.c"]}) == 3
