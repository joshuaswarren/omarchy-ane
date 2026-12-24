#!/usr/bin/env python3
"""Host checks for the Workbook #334 sweep checker (receipts/2026-12-24-wb334-binary-point-audit/
check_sweep.py): the move test that decides whether a MacCfg slot carries the ANEBinaryPoint, and
the two readings it compares. Tiny in-memory cases; the compiler sweep fixture itself lives in
joshuaswarren/mil-hwx-compiler #124 and is not needed here."""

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
