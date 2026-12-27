#!/usr/bin/env python3
"""Host checks for receipts/2026-12-24-wb334-maccfg-offline/dispatch_bound.py: its three readers, its
arithmetic, and that the figures it reads are still the ones in the files it cites."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "receipts" / "2026-12-24-wb334-maccfg-offline" / "dispatch_bound.py"
spec = importlib.util.spec_from_file_location("dispatch_bound", SCRIPT)
db = importlib.util.module_from_spec(spec)
spec.loader.exec_module(db)

TABLE = """# title

| Chip | Linux | macOS | Linux takes | Share |
|---|---|---|---|---|
| small | 150.00 ms | 100.00 ms | 1.50 times | 66.7 percent |
| big | 400.00 ms | 100.00 ms | 4.00 times | 25.0 percent |
| big, level 5 | 300.00 ms | 100.00 ms | 3.00 times | 33.3 percent |

| another | table | with | five | cells |
"""


def jobs(label, value, legs=12):
    return "\t".join([label, str(legs), "0.0", "0.0"] + [f"{value + index:.1f}" for index in range(db.PROGRAMS)])


def test_the_pairs_table_is_read_by_its_units():
    assert db.encoder_pairs(TABLE) == {"small": (150.0, 100.0, 1.5), "big": (400.0, 100.0, 4.0),
                                       "big, level 5": (300.0, 100.0, 3.0)}
    with pytest.raises(ValueError, match="no row of the form"):
        db.encoder_pairs("| a | b |\n|---|---|\n| 1 | 2 |\n")


def test_a_printed_ratio_that_is_not_the_quotient_is_reported():
    pairs = db.encoder_pairs(TABLE)
    assert db.inconsistencies(pairs) == []
    pairs["big"] = (400.0, 100.0, 3.9)
    assert db.inconsistencies(pairs) == ["big"]
    assert db.inconsistencies({"x": (199.04, 137.39, 1.45)}) == []  # 1.4487 prints as 1.45
    assert db.inconsistencies({"x": (199.04, 137.39, 1.46)}) == ["x"]


def test_the_task_descriptor_count_must_be_the_only_one_in_the_file():
    assert db.task_descriptors("bundle x, 458,018,816 B, 13,701 task descriptors). Nine") == 13701
    assert db.task_descriptors("12 task descriptors and again 12 task descriptors") == 12
    for text in ("no count here", "5 task descriptors, later 6 task descriptors"):
        with pytest.raises(ValueError, match="expected one task-descriptor count"):
            db.task_descriptors(text)


def test_lean_job_rows_are_the_ones_with_twenty_program_columns():
    text = "\n".join(["set\tlegs\tsum_exec_us\tgap_us\t" + "\t".join(f"p{index}" for index in range(db.PROGRAMS)),
                      jobs("A row 2", 30.0), jobs("D row 2, arm O", 17.3), "",
                      "set minus D, us per program", "A row 2\t+14.7 / +14.9 / +15.5\tshort +14.9\tlong +14.9"])
    sets = db.lean_jobs(text)
    assert [label for label, _ in sets] == ["A row 2", "D row 2, arm O"]
    assert sets[1][1][0] == 17.3 and len(sets[0][1]) == db.PROGRAMS
    with pytest.raises(ValueError, match="no row"):
        db.lean_jobs("set\tlegs\nA\t12\t1.0\n")


def test_the_arithmetic():
    pairs = db.encoder_pairs(TABLE)
    sets = [("A", [50.0] * 19 + [60.0]), ("D", [20.0] + [40.0] * 19)]
    numbers = db.bound(pairs, 10000, sets, "big, level 5", "small")
    assert numbers["gap_ms"] == pytest.approx(200.0)
    assert numbers["gap_us_per_descriptor"] == pytest.approx(20.0)        # 200 ms over 10,000
    assert numbers["linux_us_per_descriptor"] == pytest.approx(30.0)      # 300 ms over 10,000
    assert (numbers["shortest_job_us"], numbers["longest_job_us"]) == (20.0, 60.0)
    assert numbers["longest_job_share_percent"] == pytest.approx(0.03)    # 60 us of 200,000 us
    assert numbers["beyond_reference_ms"] == pytest.approx(150.0)         # 300 - 100 * 1.5
    assert numbers["beyond_reference_us_per_descriptor"] == pytest.approx(15.0)
    same = db.bound(pairs, 10000, sets, "small", "small")
    assert same["beyond_reference_ms"] == pytest.approx(0.0)


@pytest.mark.parametrize("linux", [100.0, 99.0])
def test_there_is_no_dispatch_share_without_a_positive_gap(linux):
    pairs = db.encoder_pairs(TABLE)
    pairs["big, level 5"] = (linux, 100.0, linux / 100.0)
    with pytest.raises(ValueError, match="positive Linux-to-macOS gap"):
        db.bound(pairs, 10000, [("A", [50.0] * db.PROGRAMS)], "big, level 5", "small")


@pytest.mark.parametrize("cell", ["0.00 ms", "-3.20 ms"])
def test_a_non_positive_printed_time_is_refused_at_parse_not_divided_by(cell):
    bad = TABLE.replace("| small | 150.00 ms | 100.00 ms |", f"| small | 150.00 ms | {cell} |")
    with pytest.raises(ValueError, match="non-positive encoder time"):
        db.encoder_pairs(bad)


def test_a_zero_task_descriptor_count_is_refused_not_divided_by():
    with pytest.raises(ValueError, match="task-descriptor count must be positive"):
        db.task_descriptors("the example shows 0 task descriptors")


def test_bound_also_refuses_a_non_positive_descriptor_count():
    pairs = db.encoder_pairs(TABLE)
    sets = [("A", [50.0] * db.PROGRAMS)]
    for count in (0, -1):
        with pytest.raises(ValueError, match="task-descriptor count must be positive"):
            db.bound(pairs, count, sets, "big, level 5", "small")


def test_missing_reference_rows_are_a_named_error_not_stopiteration():
    pairs = db.encoder_pairs(TABLE)
    del pairs["big, level 5"]  # no M1 Max row at all
    with pytest.raises(ValueError, match="expected a non-M1-Max row"):
        db.select_rows(pairs)
    pairs = db.encoder_pairs(TABLE)
    del pairs["small"]  # only M1 Max rows: no reference chip
    with pytest.raises(ValueError, match="expected a non-M1-Max row"):
        db.select_rows(pairs)


def test_the_committed_figures_and_what_follows_from_them():
    """The receipt's README quotes these. If a cited file changes, this fails and the README is stale."""
    pairs = db.encoder_pairs((ROOT / db.PAIRS).read_text())
    assert pairs == {"13-inch M1": (138.65, 111.56, 1.24), "16-inch M1 Max": (289.60, 137.39, 2.11),
                     "16-inch M1 Max, clock level 5 (the default since 0.5.7)": (199.04, 137.39, 1.45)}
    assert db.inconsistencies(pairs) == []
    descriptors = db.task_descriptors((ROOT / db.COLD_START).read_text())
    assert descriptors == 13701
    sets = db.lean_jobs((ROOT / db.LEAN_JOBS).read_text())
    assert len(sets) == 4 and all(len(programs) == 20 for _, programs in sets)
    numbers = db.bound(pairs, descriptors, sets, "16-inch M1 Max, clock level 5 (the default since 0.5.7)", "13-inch M1")
    assert round(numbers["gap_ms"], 2) == 61.65
    assert (numbers["shortest_job_us"], numbers["longest_job_us"]) == (17.3, 54.2)
    # the pre-registered criterion: one submit's cost is under 1 percent of the gap
    assert numbers["longest_job_share_percent"] < 1.0
    assert round(numbers["longest_job_share_percent"], 3) == 0.088
    assert round(numbers["gap_us_per_descriptor"], 2) == 4.50
    assert round(numbers["linux_us_per_descriptor"], 2) == 14.53
    assert round(numbers["beyond_reference_ms"], 2) == 28.29
    assert round(numbers["beyond_reference_us_per_descriptor"], 2) == 2.06


def test_the_checked_in_output_is_what_the_script_prints(tmp_path):
    out = SCRIPT.with_name("dispatch_bound.out.txt").read_text()
    assert out == "\n".join(db.report(ROOT)) + "\n"
    assert db.main(["dispatch_bound.py", str(tmp_path)]) == 1  # a tree without the cited files


def test_the_report_run_exits_zero_on_the_real_tree():
    """The failure exit is 1; the success exit is what a rerun of the receipt gives."""
    assert db.main(["dispatch_bound.py", str(ROOT)]) == 0
