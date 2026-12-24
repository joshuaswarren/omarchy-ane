#!/usr/bin/env python3
"""receipts/2026-12-23-m1max-lean-job-fixed-cost/per_program_exec.py: its readers, and that its checked-in output is
what it prints from the driver ring dumps in this repo.

That output holds the M1 Max's time per lean job (17.3 to 54.2 us). The bound on a cost per submit in the encoder's
gap to macOS (receipts/2026-12-24-wb334-maccfg-offline) is computed from it, and so is the fixed 13 to 15 us per job
of the receipt itself. Nothing tied the file to the dumps. Rings built here, or the ones under receipts/; no device
is involved and nothing is measured."""

import contextlib
import gzip
import importlib.util
import io
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "receipts" / "2026-12-23-m1max-lean-job-fixed-cost" / "per_program_exec.py"
OUT = SCRIPT.with_name("out.txt")
spec = importlib.util.spec_from_file_location("per_program_exec", SCRIPT)
ppe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ppe)

N = len(ppe.NAMES)
HEAD = "# ane_timeline: seq submit_ns start_ns end_ns tasks rc tmst aux\n"


def entry(seq, submit, start, end, tasks=1, rc=0):
    return f"{seq} {submit} {start} {end} {tasks} {rc} 3473846127 6\n"


def passes(count, first_seq=100, lead=0, tasks=1, rc=0):
    """Ring lines of `count` passes after `lead` entries of an earlier, cut pass. Program k runs for
    k + 1 us and is submitted k us after the one before it ended; a pass starts 1 ms after the last."""
    lines, seq, clock = [], first_seq, 1_000_000
    for _ in range(lead):
        lines.append(entry(seq, clock, clock + 100, clock + 900_000, tasks, rc))  # 0.9 ms: not a program's time
        seq, clock = seq + 2, clock + 1_000_000
    for _ in range(count):
        clock += 1_000_000
        for k in range(N):
            submit = clock + 1000 * k
            start = submit + 2000
            clock = start + 1000 * (k + 1)
            lines.append(entry(seq, submit, start, clock, tasks, rc))
            seq += 2
    return lines


def leg(tmp_path, name, lines, head=HEAD):
    path = tmp_path / name
    with gzip.open(path, "wt") as handle:
        handle.write(head + "".join(reversed(lines)))  # the driver prints the newest entry first
    return str(path)


def test_a_ring_is_its_numbered_lines_in_the_order_of_their_sequence(tmp_path):
    lines = [entry(7, 10, 20, 30), "9 0x28 50 60 3 -5 0 0\n", "11 70 80 90 1\n", "ring 1 2 3 4 5\n", "\n",
             "13 100 110 120 1 0\n"]  # six fields are a whole entry: the two after them are not read
    assert ppe.ring(leg(tmp_path, "a.timeline.gz", lines)) == [
        [7, 10, 20, 30, 1, 0], [9, 40, 50, 60, 3, -5], [13, 100, 110, 120, 1, 0]]
    assert ppe.ring(leg(tmp_path, "empty.timeline.gz", [])) == []


def test_each_program_gets_its_own_time_and_the_gap_is_inside_a_pass(tmp_path):
    """One pass: the 19 gaps are 1 to 19 us, median 10. The time from the last job of a pass to the
    first of the next is not a gap between jobs, and with it the median would be another."""
    execs, gap, legs = ppe.per_program([leg(tmp_path, "one.timeline.gz", passes(1))])
    assert execs == [float(k + 1) for k in range(N)] and gap == 10.0 and legs == 1
    execs, gap, legs = ppe.per_program([leg(tmp_path, f"{i}.timeline.gz", passes(3, lead=0)) for i in range(2)])
    assert execs == [float(k + 1) for k in range(N)] and gap == 10.0 and legs == 2


def test_the_entries_of_a_cut_pass_at_the_head_of_a_ring_are_dropped(tmp_path):
    """A leg ends on a pass boundary, so what does not fill a pass is the oldest part of the ring."""
    for lead in (1, 7, N - 1):
        execs, _, _ = ppe.per_program([leg(tmp_path, f"lead{lead}.timeline.gz", passes(2, lead=lead))])
        assert execs == [float(k + 1) for k in range(N)], lead


def test_a_leg_with_a_list_or_a_failed_job_or_an_empty_ring_is_not_a_serial_leg(tmp_path):
    good = leg(tmp_path, "good.timeline.gz", passes(1))
    listed = passes(1)
    listed[5] = entry(110, 1, 2, 9_000_000, tasks=2)
    failed = passes(1)
    failed[5] = entry(110, 1, 2, 9_000_000, rc=-110)
    others = [leg(tmp_path, "list.timeline.gz", listed), leg(tmp_path, "failed.timeline.gz", failed),
              leg(tmp_path, "empty.timeline.gz", [])]
    execs, _, legs = ppe.per_program(others + [good])
    assert legs == 1 and execs == [float(k + 1) for k in range(N)]
    with pytest.raises(AssertionError, match="no serial leg found"):
        ppe.per_program(others)
    # a serial leg that holds no whole pass gives no program a time
    with pytest.raises(AssertionError, match="no serial leg found"):
        ppe.per_program([leg(tmp_path, "short.timeline.gz", passes(1)[:N - 1])])


def test_a_tree_named_on_the_command_line_is_the_one_read(tmp_path, monkeypatch):
    """A tree without the dumps has no leg to read: the script stops, and prints no table from another tree."""
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), str(tmp_path)])
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed), pytest.raises(AssertionError, match="no serial leg found"):
        ppe.main()
    assert printed.getvalue() == ""


def test_the_checked_in_output_is_what_the_script_prints_from_the_ring_dumps(monkeypatch):
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), str(ROOT)])
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        assert ppe.main() == 0
    assert printed.getvalue() == OUT.read_text()


def test_the_command_of_the_readme_prints_it_too(tmp_path):
    assert f"python3 {SCRIPT.relative_to(ROOT)} > out.txt" in SCRIPT.with_name("README.md").read_text()
    run = subprocess.run([sys.executable, str(SCRIPT)], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert (run.returncode, run.stdout, run.stderr) == (0, OUT.read_text(), "")


def test_the_two_ends_of_the_range_the_gap_bound_quotes_and_the_sets_they_are_from():
    """17.3 us is the shortest program of the fast set, 54.2 us the longest of the first. The 20
    programs are 8 short and 12 long ones in every set, and the three slower sets are slower by 11.5
    to 15.5 us on every one of them."""
    table = [line.split("\t") for line in OUT.read_text().split("\n\n")[0].splitlines()]
    assert table[0][4:] == ppe.NAMES and [row[0] for row in table[1:]] == [label for label, _, _ in ppe.SETS]
    assert [int(row[1]) for row in table[1:]] == [12, 20, 12, 28]  # legs
    times = {row[0][0]: dict(zip(ppe.NAMES, map(float, row[4:]))) for row in table[1:]}
    assert min((us, name, label) for label, row in times.items() for name, us in row.items()) == (17.3, "s0", "D")
    assert max((us, name, label) for label, row in times.items() for name, us in row.items()) == (54.2, "d2", "A")
    short = {name for name, us in times["D"].items() if us < 30}
    assert len(short) == 8
    for label in "ABC":
        assert {name for name, us in times[label].items() if us < 40} == short
        slower = [round(times[label][name] - times["D"][name], 1) for name in ppe.NAMES]
        assert 11.5 <= min(slower) and max(slower) <= 15.5, (label, slower)
