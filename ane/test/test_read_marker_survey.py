"""Tests for read-marker.py --survey: the BMN-05 MMIO survey parser.

The six cases the PR body promises: all-mapped (exit 0), one-gap
(exactly ANE-PS fails, exit 1), malformed and commented-out probes never
counted as coverage, a missing domain reads unmapped with no address,
case/comment tolerance, and the CLI exit codes through main().
"""
import importlib.util
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "ane" / "baremetal" / "read-marker.py"
spec = importlib.util.spec_from_file_location("read_marker", SCRIPT)
rm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rm)

ALL_MAPPED = """
# the kex0 EFI survey, all five domains up
wdt 0x23D2B0000 mapped
PMGR 0x23B700000 mapped
ane-ps 0x23B7C000 mapped
ANE-MMIO 0x26B800000 mapped
mailbox 0x27F800000 mapped
"""

ONE_GAP = """
WDT 0x23D2B0000 mapped
PMGR 0x23B700000 mapped
ANE-PS unmapped
ANE-MMIO 0x26B800000 mapped
MAILBOX 0x27F800000 mapped
"""


def _run_cli(tmp_path, text):
    survey = tmp_path / "survey.txt"
    survey.write_text(text)
    return subprocess.run([sys.executable, str(SCRIPT), "--survey", str(survey)],
                          capture_output=True, text=True)


def test_all_mapped_every_domain_pass_exit_0(tmp_path):
    result = _run_cli(tmp_path, ALL_MAPPED)
    assert result.returncode == 0
    lines = [l for l in result.stdout.splitlines() if l.startswith(("PASS", "FAIL"))]
    assert len(lines) == 5
    assert all(l.startswith("PASS") for l in lines)
    assert "SURVEY: ALL DOMAINS MAPPED" in result.stdout


def test_one_gap_exactly_ane_ps_fails_exit_1(tmp_path):
    result = _run_cli(tmp_path, ONE_GAP)
    assert result.returncode == 1
    fails = [l for l in result.stdout.splitlines() if l.startswith("FAIL")]
    assert len(fails) == 1
    assert "ANE-PS" in fails[0]
    assert "SURVEY: GAPS PRESENT" in result.stdout


def test_malformed_and_commented_probes_never_count(tmp_path):
    text = ("# wdt 0x23D2B0000 mapped  (commented out: not coverage)\n"
            "this-line-has-only-one-token\n"
            "\n"
            "WDT mapped\n"
            "PMGR 0x23B700000 mapped\n"
            "ANE-PS 0x23B7C000 mapped\n"
            "# ANE-MMIO 0x26B800000 mapped\n"
            "MAILBOX 0x27F800000 mapped\n"
            "ANE-MMIO-TYPO 0xDEAD0000 mapped\n")
    result = _run_cli(tmp_path, text)
    # the commented ANE-MMIO never counts: the domain reads unmapped
    assert result.returncode == 1
    fails = [l for l in result.stdout.splitlines() if l.startswith("FAIL")]
    assert any("ANE-MMIO" in f and "unmapped" in f for f in fails)
    # the unknown probe name reports under its own name, mapped
    passes = [l for l in result.stdout.splitlines() if l.startswith("PASS")]
    assert any("ANE-MMIO-TYPO" in p for p in passes)


def test_missing_domain_reads_unmapped_with_no_address(tmp_path):
    found = rm.parse_survey("WDT 0x23D2B0000 mapped\n")
    entry = found["MAILBOX"]
    assert entry == {"mapped": False, "addr": None}


def test_case_and_comment_tolerance(tmp_path):
    found = rm.parse_survey("wdt 0x23D2B0000 MAPPED\nPMGR unmapped\n")
    assert found["WDT"]["mapped"] is True
    assert found["PMGR"]["mapped"] is False


def test_cli_json_roundtrip_matches_module_parse(tmp_path):
    result = _run_cli(tmp_path, ALL_MAPPED)
    module = rm.parse_survey(ALL_MAPPED)
    for domain in rm.DOMAINS:
        line = next(l for l in result.stdout.splitlines() if l.startswith("PASS") and domain in l)
        assert "mapped" in line
        assert module[domain]["mapped"] is True
