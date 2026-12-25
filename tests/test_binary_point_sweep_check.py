#!/usr/bin/env python3
"""Host checks for the Workbook #334 sweep checker (receipts/2026-12-24-wb334-binary-point-audit/
check_sweep.py): the move test that decides whether a MacCfg slot carries the ANEBinaryPoint, and
the two readings it compares. Tiny in-memory cases; the compiler sweep fixture itself lives in
joshuaswarren/mil-hwx-compiler #124 and is not needed here."""

import contextlib
import io
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "receipts" / "2026-12-24-wb334-binary-point-audit"))

import ane_td_ne as ne
import check_sweep as cs


def compile_at(mac_texts):
    """A compile of one task: the per-B word lists of the sweep fixture, one entry per B."""
    return {b: list(words) for b, words in enumerate(mac_texts)}


# --- the move test ------------------------------------------------------------

def test_a_slot_that_changes_with_the_setting_moves():
    compiles = compile_at([["0x00103000", "0x82"], ["0x00103200", "0x82"], ["0x00103400", "0x82"]])
    assert cs.moves_at(compiles, 0) is True   # MacCfg follows B
    assert cs.moves_at(compiles, 1) is False  # KernelCfg does not


def test_an_omitted_word_and_a_real_zero_word_are_not_conflated():
    # one compile leaves the word out, another writes 0x0: two distinct MacCfg values, so it moves
    compiles = compile_at([[None], ["0x0"]])
    assert cs.moves_at(compiles, 0) is True
    assert cs.mac_at(compiles[0], 0) == ne.OMITTED_MACCFG  # absence reads as the sentinel
    assert cs.mac_at(compiles[1], 0) == 0                  # a written 0x0 stays itself, distinct


def test_a_slot_all_compiles_leave_out_does_not_move():
    assert cs.moves_at(compile_at([[None], [None], [None]]), 0) is False


def test_the_sentinel_word_counts_as_one_omitted_value():
    compiles = compile_at([[None], [None, "0x82"], ["0x00100000", "0x82"]])
    # slot 0: None and the compiler's "would be omitted" word are the same absence
    assert cs.mac_at(compiles[2], 0) == ne.OMITTED_MACCFG
    assert not cs.moves_at({0: [compiles[2][0]], 1: [None]}, 0)


# --- the two readings ---------------------------------------------------------

def test_the_old_reading_shows_a_setting_even_without_an_fp16_kernel():
    written = {"KernelCfg": 0x80, "MacCfg": 0x00103C00}  # int8 kernel compiled at B = 16
    assert cs.from_word_only(written, "h16") == 16          # what #943 showed
    assert ne.descriptor_binary_point(written, "h16") is None  # the rule shows none


def test_both_readings_agree_on_an_fp16_descriptor():
    written = {"KernelCfg": 0x82, "MacCfg": 0x00103C00}
    assert cs.from_word_only(written, "h16") == 16
    assert ne.descriptor_binary_point(written, "h16") == 16


@pytest.mark.parametrize("target,word,b", [
    ("h13", 0x00101000, 4), ("h15", 0x00100B00, 31), ("h16", 0x00103000, 4), ("h18", 0x00103F00, 19)])
def test_sweep_settings_survive_the_family_widths(target, word, b):
    written = {"KernelCfg": 0x82, "MacCfg": word}
    assert ne.descriptor_binary_point(written, target) == b
    assert cs.from_word_only(written, target) == b


# --- the oracle-corpus reader -------------------------------------------------

def oracle_json(words_by_task, kernel=0x82):
    """One .json the corpus() reader walks: task descriptors with an NE block of hex words."""
    descriptors = []
    for mac in words_by_task:
        words = {f"{ne.ne_base('h16') + 4 * 0:#x}": f"{kernel:#x}"}
        if mac is not None:
            words[f"{ne.ne_base('h16') + 4 * 1:#x}"] = f"{mac:#x}"
        descriptors.append({"blocks": {"ne": {"name": "ne", "words": words}}})
    return {"task_descriptors": descriptors}


def test_corpus_counts_the_kinds_across_the_tree(tmp_path, capsys):
    import json
    target = tmp_path / "h16"
    target.mkdir()
    (target / "one.json").write_text(json.dumps(oracle_json([0x00103C00, 0x00103C00])))   # fp16 at B = 16 twice
    (target / "two.json").write_text(json.dumps(oracle_json([0x00101000], kernel=0x80)))  # int8 kernel, same word
    (target / "three.json").write_text(json.dumps(oracle_json([0x00100B00, None])))       # fp16 at 31, one omitted
    with contextlib.redirect_stdout(io.StringIO()) as out:
        cs.corpus(tmp_path)
    lines = dict(line.split(" ", 1) for line in out.getvalue().strip().splitlines())
    assert set(lines) == set(ne.TARGETS)           # one line per target, in order
    assert lines["h13"] == "{}" and lines["h17"] == "{}"  # nothing written under the others
    # the int8 descriptor shows no setting whatever its word, and the fp16 one
    # without MacCfg reads 20 -- the default the omitted word stands for
    assert eval(lines["h16"]) == {"kernel fp16: 16": 2, "kernel other: -": 1,
                                  "kernel fp16: 31": 1, "kernel fp16: 20": 1}


def test_corpus_of_an_empty_tree_prints_one_empty_line_per_target(tmp_path, capsys):
    (tmp_path / "h13").mkdir()
    with contextlib.redirect_stdout(io.StringIO()) as out:
        cs.corpus(tmp_path)
    lines = out.getvalue().strip().splitlines()
    assert len(lines) == len(ne.TARGETS)
    assert all(line.split()[1:] == ["{}"] for line in lines)


def test_the_receipt_script_reports_a_bad_checkout_instead_of_raising():
    import subprocess
    script = ROOT / "receipts/2026-12-24-wb334-binary-point-audit/check_sweep.py"
    empty = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, check=False)
    assert empty.returncode == 1
    # the wrong argument count exits through sys.exit(__doc__), the docstring itself
    assert "check_sweep.py MIL_HWX_CHECKOUT" in empty.stderr

    missing = subprocess.run([sys.executable, str(script), str(ROOT / "no-such-checkout")],
                             capture_output=True, text=True, check=False)
    assert missing.returncode == 1
    assert "check_sweep: " in missing.stderr and "Traceback" not in missing.stderr
    too_many = subprocess.run([sys.executable, str(script), "a", "b", "c"],
                              capture_output=True, text=True, check=False)
    assert too_many.returncode == 1
    assert "check_sweep.py MIL_HWX_CHECKOUT" in too_many.stderr


# --- check_streams.py: the task-stream generator and the parser it feeds -------

import random
import struct

import check_streams as cst


def written_pairs(rows):
    return [(row["written"].get("KernelCfg"), row["written"].get("MacCfg")) for row in rows]


@pytest.mark.parametrize("target", ne.TARGETS)
def test_the_parser_recovers_every_pair_the_stream_generator_wrote(target):
    """The C++ oracle half of check_streams needs g++; this half needs neither: every (KernelCfg,
    MacCfg) the generator declares must come back out of split_tasks + ne_table, in order."""
    rng = random.Random(3341)
    recovered = 0
    for _ in range(120):
        blob, written, first_words = (cst.h13_stream(rng) if target == "h13"
                                      else cst.later_stream(target, rng))
        rows = ne.ne_table(ne.split_tasks(blob, target, first_words or None, len(written)), target)
        assert written_pairs(rows) == written
        for row in rows:
            point = ne.descriptor_binary_point(row["written"], target)
            assert point is None or isinstance(point, int)
        recovered += len(rows)
    assert recovered >= 120  # at least one task a stream


def task_words(target, records, extra_header=False):
    """One task: the target's zero header words, then (header, *values) register records."""
    words = [0] * ne.HEADER_WORDS[target]
    if extra_header:
        words[-1] = 3
        words.append(0xCAFEBABE)
    for record in records:
        words += list(record)
    words[0] = len(words) << 16
    return struct.pack(f"<{len(words)}I", *words)


def test_a_masked_record_can_write_maccfg_without_kernelcfg():
    # mask bit 1 alone: only the second NE word is written
    base = ne.ne_base("h16") // 4
    blob = task_words("h16", [(0x80000000 | (base + 1), 0x00103C00)])
    (task,) = ne.split_tasks(blob, "h16")
    (row,) = ne.ne_table([task], "h16")
    assert row["written"] == {"MacCfg": 0x00103C00}
    # no KernelCfg in the descriptor: the reading falls back to the B != 20 heuristic
    assert ne.descriptor_binary_point(row["written"], "h16") == 16


def test_single_register_records_recover_both_write_orders():
    base = ne.ne_base("h16") // 4
    for order in ((("KernelCfg", 0x82), ("MacCfg", 0x00101C00)), (("MacCfg", 0x00101C00), ("KernelCfg", 0x82))):
        slot = {"KernelCfg": 0, "MacCfg": 1}
        blob = task_words("h16", [(base + slot[name], value) for name, value in order])
        rows = ne.ne_table(ne.split_tasks(blob, "h16", None, 1), "h16")
        assert rows[0]["written"] == dict(order)


def test_a_task_with_a_fifth_header_word_and_trailing_records_is_read():
    base = ne.ne_base("h16") // 4
    blob = task_words("h16", [(base | 1 << 15, 0x82, 0x00103C00), ((base + 2) | 2 << 15, 1, 2, 3)],
                      extra_header=True)
    rows = ne.ne_table(ne.split_tasks(blob, "h16"), "h16")
    assert written_pairs(rows) == [(0x82, 0x00103C00)]
    assert ne.descriptor_binary_point(rows[0]["written"], "h16") == 16


def test_an_empty_frame_in_a_stream_is_skipped():
    base = ne.ne_base("h16") // 4
    blob = task_words("h16", [(base | 1 << 15, 0x82, 0x00103C00)])
    stream = blob + b"\0" * 16 + blob  # a 16-byte frame whose size field is 0 is not a task
    rows = ne.ne_table(ne.split_tasks(stream, "h16"), "h16")
    assert written_pairs(rows) == [(0x82, 0x00103C00), (0x82, 0x00103C00)]


def test_an_h13_stream_still_needs_its_first_size_and_count():
    blob, written, first_words = cst.h13_stream(random.Random(7))
    with pytest.raises(ValueError, match="first task and its task count"):
        ne.split_tasks(blob, "h13")
    rows = ne.ne_table(ne.split_tasks(blob, "h13", first_words, len(written)), "h13")
    assert written_pairs(rows) == written
# --- the sweep reader end to end ----------------------------------------------

def sweep_json():
    """Three tasks at two settings: a moving fp16 slot, a constant int8 slot, and a slot
    whose MacCfg is omitted at one setting and written 0x0 at the other, so it moves."""
    return {"cases": {"wb334": {"h16": {
        "sweep": {
            "4": ["0x00101000", "0x00102000", None],
            "16": ["0x00103C00", "0x00102000", "0x0"],
        },
        "tasks": [["0x82", "-"], ["0x80", "-"], ["0x82", "-"]],
    }}}}


def test_the_sweep_counts_both_readings_and_the_left_out_words(tmp_path, capsys):
    path = tmp_path / "binary_point_sweep.json"
    path.write_text(json.dumps(sweep_json()))
    cs.sweep(path)
    lines = capsys.readouterr().out.strip().splitlines()
    # six readings, two compiles of three tasks. The moving fp16 slot is right at B = 16
    # (0x00103C00) and wrong at B = 4 -- 0x00101000 is raw 16, B 36, the word for 4 on the
    # 5-bit family, not here. The constant int8 slot invents a setting in the old reading
    # and shows none under the rule. The last slot moves (None then 0x0): its omitted word
    # drops MacCfg entirely, so the old reading shows none where the rule invents the
    # default 20, and its written 0x0 gives 20 against a compile at 16. The omitted word
    # follows an earlier descriptor that wrote one, so it is also left out.
    assert lines[0] == "MacCfg alone (#943): {'WRONG NUMBER': 4, 'right': 1, 'shows none': 1}"
    # the constant int8 slot reads None and wants None: the rule agreeing with absence is
    # counted right, which is why a "shows none" only survives where a setting was wanted
    assert lines[1] == "this rule: {'WRONG NUMBER': 3, 'right': 3}"
    assert lines[2] == "MacCfg left out after an earlier descriptor of the program wrote another word: 1"
