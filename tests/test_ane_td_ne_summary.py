#!/usr/bin/env python3
"""Host checks for the summary that tools/ane_td_ne.py prints: its columns, its order and its last lines. No device."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests")]

import ane_td_ne as ne
from test_ane_td_ne import anec, h14_run, h14_stream, h14_task, table


def cells(rows, target="h14", bits=None):
    """{MacCfg word as printed: the other columns of its line}, in the order of the lines."""
    lines = ne.summary(rows, target, bits)[2:]
    return {line.split(" | ")[0]: line.split(" | ")[1:] for line in lines if " | " in line}


def test_the_bits_option_reaches_the_summary(tmp_path, capsys):
    """MacCfg 0x600 has bits 9 and 10 set: 10:4 reads 1, 9:4 reads 3."""
    task = h14_task([h14_run(0xD00, 0x10082, 0x00000600)])
    program = tmp_path / "bits.anec"
    program.write_bytes(anec(h14_stream(task), len(task), 1))
    for option, label, value in ((["--bits", "10:4"], "bits 10 to 13", 1), (["--bits", "9:4"], "bits 9 to 12", 3), ([], "binary point", 26)):
        assert ne.main(["--target", "h14", str(program), *option]) == 0
        out = capsys.readouterr().out.splitlines()
        assert out[1].startswith(f"MacCfg written | task descriptors | {label} | ")
        assert out[2] == f"0x00000600 | 1 | {value} | 0 | 0x00010082 x1"


@pytest.mark.parametrize("target", ["h13", "h14", "h18"])
def test_a_program_that_writes_the_word_everywhere_says_nothing_about_leaving_it_out(target):
    lines = ne.summary(table({"MacCfg": 0x00100000}, {"MacCfg": 0x00100000}), target)
    assert "not writing MacCfg: 0 after an earlier descriptor wrote it, 0 before any did" in lines
    assert not any("leaves the word out" in line for line in lines)


def test_a_missing_word_has_no_bits():
    """An fp16 task that leaves MacCfg out has a binary point and no word to read bits from."""
    rows = table({"KernelCfg": 0x82})
    assert cells(rows)["-"][1] == "20" and cells(rows, bits=(10, 4))["-"][1] == "-"


def test_the_most_frequent_comes_first_and_ties_go_by_value_with_a_missing_word_first():
    fp16, other = {"KernelCfg": 0x82}, {"KernelCfg": 0x80}
    rows = table({"MacCfg": 0x00101C0C}, {}, {"MacCfg": 0x00101000}, {**other, "MacCfg": 0x00100000}, {**fp16, "MacCfg": 0x00100000},
                 {**fp16, "MacCfg": 0x00100000})
    assert list(cells(rows)) == ["0x00100000", "-", "0x00101000", "0x00101c0c"]
    assert cells(rows)["0x00100000"] == ["3", "20 x2, - x1", "3", "0x00000082 x2, 0x00000080 x1"]
    # the same number of each, met in falling order: a KernelCfg of 0 goes after a missing one
    kernels = table(*[{**kernel, "MacCfg": 0x00101C00} for kernel in ({"KernelCfg": 0x82}, {"KernelCfg": 0}, {})])
    assert cells(kernels)["0x00101c00"][1:] == ["16 x2, - x1", "0", "- x1, 0x00000000 x1, 0x00000082 x1"]
    points = table({**fp16, "MacCfg": 0x00100000}, {**other, "MacCfg": 0x00100000})
    assert cells(points)["0x00100000"][1] == "- x1, 20 x1"
    words = table({"MacCfg": 0}, {})
    assert list(cells(words)) == ["-", "0x00000000"]


def test_eight_unknown_addresses_are_named_and_all_are_counted():
    rows = table({"MacCfg": 0x00101C00})
    rows[0]["unknown"] = [0x7000 + 4 * index for index in range(9)]
    assert ne.summary(rows, "h14")[-1] == (
        "register addresses no block table lists: 9, first 0x07000, 0x07004, 0x07008, 0x0700c, 0x07010, 0x07014, 0x07018, 0x0701c "
        "(wrong --target, or a register this table does not know)")
