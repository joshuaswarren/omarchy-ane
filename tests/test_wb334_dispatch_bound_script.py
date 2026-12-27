#!/usr/bin/env python3
"""receipts/2026-12-24-wb334-maccfg-offline/dispatch_bound.py as its README runs it, and three edges of its readers
that tests/test_wb334_dispatch_bound.py leaves open: each test here fails under a one-place change of the script that
passed before. Arithmetic over files in this repo; nothing is measured."""

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "receipts" / "2026-12-24-wb334-maccfg-offline" / "dispatch_bound.py"
OUT = SCRIPT.with_name("dispatch_bound.out.txt")
spec = importlib.util.spec_from_file_location("dispatch_bound", SCRIPT)
db = importlib.util.module_from_spec(spec)
spec.loader.exec_module(db)


def test_the_command_of_the_readme_prints_the_checked_in_output(tmp_path):
    """`python3 receipts/.../dispatch_bound.py`, with no argument: the tree is the one the script is in,
    wherever it is run from."""
    assert "python3 receipts/2026-12-24-wb334-maccfg-offline/dispatch_bound.py\n" in SCRIPT.with_name("README.md").read_text()
    run = subprocess.run([sys.executable, str(SCRIPT)], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert (run.returncode, run.stdout, run.stderr) == (0, OUT.read_text(), "")


def test_a_tree_named_on_the_command_line_is_the_one_read(tmp_path, capsys):
    assert db.main(["dispatch_bound.py", str(ROOT)]) == 0
    assert capsys.readouterr() == (OUT.read_text(), "")
    for cited in (db.PAIRS, db.COLD_START, db.LEAN_JOBS):
        (tmp_path / cited).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / cited, tmp_path / cited)
    pairs = tmp_path / db.PAIRS
    pairs.write_text(pairs.read_text().replace("| 199.04 ms |", "| 205.21 ms |").replace("1.45 times", "1.49 times"))
    assert db.main(["dispatch_bound.py", str(tmp_path)]) == 0
    printed = capsys.readouterr().out
    assert "gap to macOS: 67.82 ms." in printed and "61.65" not in printed  # 205.21 - 137.39


def test_a_table_whose_ratio_is_not_its_quotient_stops_the_report(tmp_path, capsys):
    """199.04 / 137.39 is 1.45. A pairs file that prints another ratio has a wrong cell somewhere, and
    no figure is printed from it."""
    for cited in (db.PAIRS, db.COLD_START, db.LEAN_JOBS):
        (tmp_path / cited).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / cited, tmp_path / cited)
    pairs = tmp_path / db.PAIRS
    assert pairs.read_text().count("| 137.39 ms | 1.45 times |") == 1
    pairs.write_text(pairs.read_text().replace("| 137.39 ms | 1.45 times |", "| 137.39 ms | 1.47 times |"))
    with pytest.raises(ValueError, match="'Linux takes' is not Linux / macOS for .*clock level 5"):
        db.report(tmp_path)
    assert db.main(["dispatch_bound.py", str(tmp_path)]) == 1
    out, err = capsys.readouterr()
    assert out == "" and err.startswith("dispatch_bound: docs/parakeet-encoder-pairs.md: 'Linux takes' is not")


def test_a_quotient_half_a_unit_from_the_printed_ratio_is_not_reported():
    """249 / 200 is 1.245: two decimals print it as 1.24 or as 1.25, and both are the same quotient."""
    assert db.inconsistencies({"x": (249.0, 200.0, 1.25), "y": (249.0, 200.0, 1.24)}) == []
    assert db.inconsistencies({"x": (249.0, 200.0, 1.26), "y": (249.0, 200.0, 1.23)}) == ["x", "y"]


@pytest.mark.parametrize("row", [
    "| chip | 150.00 us | 100.00 ms | 1.50 times | 66.7 percent |",   # Linux not in ms
    "| chip | 150.00 ms | 100.00 us | 1.50 times | 66.7 percent |",   # macOS not in ms
    "| chip | 150.00 ms | 100.00 ms | 1.50 x | 66.7 percent |",       # no ratio
    "| chip | 150.00 ms | 100.00 ms | 1.50 times |"])                 # four cells
def test_a_row_is_taken_only_with_both_times_in_ms_and_a_ratio(row):
    with pytest.raises(ValueError, match="no row of the form"):
        db.encoder_pairs(row + "\n")
    good = "| chip | 150.00 ms | 100.00 ms | 1.50 times | 66.7 percent |\n"
    assert db.encoder_pairs(row + "\n" + good) == {"chip": (150.0, 100.0, 1.5)}
