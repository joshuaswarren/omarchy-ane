#!/usr/bin/env python3
"""tools/ane_td_ne.py: what `--diff` prints at its edges, the tool run as a script, and two refusals of its readers.

`--diff` is how a program that CoreML builds on a Mac would be compared with the one Linux runs
(receipts/2026-12-24-wb334-maccfg-offline, "What would settle it"). Each test here fails under a one-place change of
the tool that passed every test before. Streams built here or programs under fixtures/; no device is involved."""

import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests")]

import ane_td_ne as ne  # noqa: E402
from test_ane_td_ne import anec, h14_run, h14_stream, h14_task, table  # noqa: E402

TOOL = ROOT / "tools" / "ane_td_ne.py"
SELECT = "fixtures/h14-anec/island-b-select-runtime/program-0.anec"


def program(tmp_path, name, *records):
    task = h14_task(list(records))
    path = tmp_path / name
    path.write_bytes(anec(h14_stream(task), len(task), 1))
    return str(path)


def test_diff_says_on_stderr_that_a_program_writes_an_address_no_table_lists(tmp_path, capsys):
    """Exit 2 alone does not say why: a wrong --target and two programs that differ both end a
    comparison early. The line goes to stderr, and only when there is such an address."""
    known = program(tmp_path, "known.anec", h14_run(0xD00, 0x10082, 0x00101C00))
    odd = program(tmp_path, "odd.anec", h14_run(0xD00, 0x10082, 0x00101C00), h14_run(0x7000, 5))
    warning = "ane_td_ne: a program writes register addresses no block table lists\n"
    for first, second in ((known, odd), (odd, known), (odd, odd)):
        assert ne.main(["--target", "h14", first, "--diff", second]) == 2
        out, err = capsys.readouterr()
        assert err == warning and "every task descriptor writes the same NE words in both" in out
    assert ne.main(["--target", "h14", known, "--diff", known]) == 0
    assert capsys.readouterr().err == ""
    other = program(tmp_path, "other.anec", h14_run(0xD00, 0x10082, 0x00101000))
    assert ne.main(["--target", "h14", known, "--diff", other]) == 1
    assert capsys.readouterr().err == ""


def test_diff_shows_the_first_twenty_descriptors_that_differ_and_counts_all():
    left = table(*[{"MacCfg": 0x00101C00, "KernelCfg": 0x82} for _ in range(25)])
    right = table(*[{"MacCfg": 0x00101000, "KernelCfg": 0x82} for _ in range(25)])
    lines, differs = ne.difference(left, right)
    shown = [line for line in lines if line.split(":")[0].replace("task ", "", 1).isdigit()]
    assert differs and shown == [f"task {index}: MacCfg 0x00101c00 and 0x00101000" for index in range(20)]
    assert "task descriptors whose written word differs: MacCfg 25" in lines


def test_the_count_table_of_diff_has_no_word_first_and_then_the_words_in_rising_order():
    left = table({"MacCfg": 0x00103C00}, {"MacCfg": 0x00101C00}, {"MacCfg": 0x00100B00}, {}, {})
    right = table({}, {"MacCfg": 0x0012000C}, {"MacCfg": 0x0012000C}, {"MacCfg": 0x00100400}, {"MacCfg": 0x00101C00})
    lines, _ = ne.difference(left, right)
    assert lines[1:7] == ["MacCfg written | in the first | in the second", "- | 2 | 1", "0x00100400 | 0 | 1",
                          "0x00100b00 | 1 | 0", "0x00103c00 | 1 | 0", "0x0012000c | 0 | 2"]  # 0x00101c00: one each


def test_the_tool_runs_as_the_script_the_receipt_names(tmp_path):
    """The first command under Reproduce in receipts/2026-12-24-wb334-maccfg-offline/README.md."""
    readme = (ROOT / "receipts" / "2026-12-24-wb334-maccfg-offline" / "README.md").read_text()
    assert f"python3 tools/ane_td_ne.py --target h14 {SELECT} --tsv\n" in readme
    run = subprocess.run([sys.executable, str(TOOL), "--target", "h14", str(ROOT / SELECT), "--tsv"], cwd=tmp_path,
                         capture_output=True, text=True, timeout=60)
    assert (run.returncode, run.stderr) == (0, "")
    rows = [line.split("\t") for line in run.stdout.splitlines()]
    assert rows[0][0] == "task" and rows[0][-1] == "binary_point" and len(rows) == 1 + 5
    # the select island: tasks 0 and 2 write MacCfg 0x0012000c beside a kernel that is not fp16
    assert [row[2] for row in rows[1:]] == ["0x0012000c", "-", "0x0012000c", "-", "-"]
    assert [row[-1] for row in rows[1:]] == ["-"] * 5
    wrong = subprocess.run([sys.executable, str(TOOL), "--target", "h14", str(tmp_path / "none.anec")], cwd=tmp_path,
                           capture_output=True, text=True, timeout=60)
    assert wrong.returncode == 2 and wrong.stdout == "" and wrong.stderr.startswith("ane_td_ne: ")


def test_an_hwx_whose_segment_command_is_shorter_than_a_segment_is_refused():
    """A segment command names its sections after 72 bytes of its own. One of 16 bytes has none of
    them, and what follows it in the file is not its to read."""
    command = struct.pack("<2I", 0x19, 16) + bytes(8)
    data = struct.pack("<8I", ne.HWX_MAGIC, 0, 4, 0, 1, len(command), 0, 0) + command + bytes(256)
    with pytest.raises(ValueError, match="segment command at 0x20 is too short"):
        ne.read_stream(data)


@pytest.mark.parametrize("first_words, count", [(10, None), (None, 1), (10, 0), (0, 1)])
def test_an_h13_stream_is_not_split_with_only_one_of_its_two_numbers(first_words, count):
    with pytest.raises(ValueError, match="needs the size of its first task and its task count"):
        ne.split_tasks(bytes(40), "h13", first_words, count)
