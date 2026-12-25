#!/usr/bin/env python3
"""tables.py (receipts/2026-12-17-ane-block-colocate) used to die with raw
AttributeError/ZeroDivisionError/FileNotFoundError tracebacks on malformed
data directories - a runs.txt without its rounds header, rounds=0, a missing
per-run file, a run file without its wall line, or a zero wall time. Every
shape must refuse by name instead, and a broken directory must exit cleanly
(1) rather than traceback."""
import importlib.util
import pathlib
import subprocess
import sys
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "receipts" / "2026-12-17-ane-block-colocate" / "scripts" / "tables.py"
spec = importlib.util.spec_from_file_location("colocate_tables", SCRIPT)
tb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tb)

RUNS = "rounds 3\nrun 1 arm=K rc=0 busy_ns=9000 jobs=9\nrun 2 arm=P rc=0 busy_ns=6000 jobs=9\n"
RUN_K = "total wall 30.00 ms / 3 rounds\n"
RUN_P = "total wall 12.00 ms / 3 rounds\n"


def fixture(tmp_path, runs=RUNS, run_k=RUN_K, run_p=RUN_P):
    host = tmp_path / "base-m1"
    host.mkdir()
    (host / "runs.txt").write_text(runs)
    if run_k is not None:
        (host / "run1-K.txt").write_text(run_k)
    if run_p is not None:
        (host / "run2-P.txt").write_text(run_p)
    return host


def test_well_formed_data_parses(monkeypatch, tmp_path):
    fixture(tmp_path)
    monkeypatch.setattr(tb, "DATA", tmp_path)
    arms = tb.arms("base-m1")
    assert arms["K"][0] == pytest.approx([10000.0])       # 30 ms / 3 rounds -> us
    assert arms["P"][1] == pytest.approx([2.0])           # 6000 ns -> us, over 3 rounds


def test_a_missing_rounds_header_is_refused_by_name(monkeypatch, tmp_path):
    fixture(tmp_path, runs="run 1 arm=K rc=0 busy_ns=1 jobs=1\n")
    monkeypatch.setattr(tb, "DATA", tmp_path)
    with pytest.raises(ValueError, match="no 'rounds N' header"):
        tb.arms("base-m1")


def test_zero_rounds_is_refused_not_divided_by(monkeypatch, tmp_path):
    fixture(tmp_path, runs="rounds 0\nrun 1 arm=K rc=0 busy_ns=1 jobs=1\n")
    monkeypatch.setattr(tb, "DATA", tmp_path)
    with pytest.raises(ValueError, match="rounds must be positive"):
        tb.arms("base-m1")


def test_a_missing_run_file_is_refused_by_name(monkeypatch, tmp_path):
    fixture(tmp_path, run_p=None)
    monkeypatch.setattr(tb, "DATA", tmp_path)
    with pytest.raises(ValueError, match="missing per-run file"):
        tb.arms("base-m1")


def test_a_run_file_without_its_wall_line_is_refused(monkeypatch, tmp_path):
    fixture(tmp_path, run_k="something else entirely\n")
    monkeypatch.setattr(tb, "DATA", tmp_path)
    with pytest.raises(ValueError, match="no 'total wall N ms / N rounds' line"):
        tb.arms("base-m1")


def test_zero_wall_rounds_are_refused_not_divided_by(monkeypatch, tmp_path):
    fixture(tmp_path, run_k="total wall 30.00 ms / 0 rounds\n")
    monkeypatch.setattr(tb, "DATA", tmp_path)
    with pytest.raises(ValueError, match="wall rounds must be positive"):
        tb.arms("base-m1")


def test_zero_wall_time_is_refused_before_the_share_division(monkeypatch, tmp_path):
    fixture(tmp_path, run_k="total wall 0.00 ms / 3 rounds\n")
    monkeypatch.setattr(tb, "DATA", tmp_path)
    with pytest.raises(ValueError, match="wall time must be positive"):
        tb.arms("base-m1")


def test_a_broken_data_directory_exits_cleanly(tmp_path):
    """The __main__ contract: a named stderr line and exit 1, no traceback."""
    fixture(tmp_path, runs="no header here\n")
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "--data", str(tmp_path)],
        capture_output=True, text=True, check=False, timeout=120)
    assert r.returncode == 1
    assert "no 'rounds N' header" in r.stderr
    assert "Traceback" not in r.stderr, r.stderr


def test_data_without_a_value_exits_cleanly():
    """`tables.py --data` with nothing after it must refuse by name, not
    IndexError past the end of argv."""
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "--data"],
        capture_output=True, text=True, check=False, timeout=120)
    assert r.returncode == 1
    assert "--data needs a directory" in r.stderr
    assert "Traceback" not in r.stderr, r.stderr
