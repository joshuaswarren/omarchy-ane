#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""tools/ane_verify.py: batch-K decode verification - S rows packed
into one call, per-row picks against the draft, longest accepted prefix
plus the bonus pick."""

import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_verify
from ane_chain import ChainError
from ane_verify import (Verifier, accept_prefix, argmax_fp16, rows_pack,
                        rows_unpack)


def _fp16_row(winner, width=64):
    vals = [0.0] * width
    vals[winner] = 1.0
    return struct.pack("<%de" % width, *vals)


def test_accept_prefix_full_and_partial():
    accepted, bonus = accept_prefix([10, 11, 12, 13], [10, 11, 12, 13])
    assert accepted == [10, 11, 12, 13] and bonus is None
    accepted, bonus = accept_prefix([10, 11, 12, 13], [10, 11, 99, 7])
    assert accepted == [10, 11] and bonus == 99
    accepted, bonus = accept_prefix([10, 11], [77, 11])
    assert accepted == [] and bonus == 77


def test_rows_pack_unpack_roundtrip():
    rows = [b"a" * 8, b"b" * 8, b"c" * 8]
    packed = rows_pack(rows)
    assert packed == b"a" * 8 + b"b" * 8 + b"c" * 8
    assert rows_unpack(packed, 3) == rows
    with pytest.raises(ChainError):
        rows_pack([b"x" * 8, b"y" * 4])
    with pytest.raises(ChainError):
        rows_unpack(b"12345", 2)


def test_argmax_fp16():
    assert argmax_fp16(_fp16_row(4, 6)) == 4


def test_argmax_fp16_refuses_bad_rows():
    # An empty row must refuse like the module's other malformed inputs,
    # not crash max(); an odd byte count must refuse, not silently drop
    # the last byte and argmax a misread logits row.
    for bad in (b"", b"\x00", b"\x00" * 3):
        with pytest.raises(ChainError):
            argmax_fp16(bad)


def test_argmax_fp16_refuses_nan_logits():
    # A leading NaN makes max() return NaN and index() raises a bare
    # ValueError (NaN != NaN); a NaN anywhere else silently biases the
    # pick. Corrupted engine output refuses by name either way.
    for pos in (0, 3, 63):
        vals = [0.0] * 64
        vals[pos] = float("nan")
        row = struct.pack("<64e", *vals)
        with pytest.raises(ChainError, match="NaN"):
            argmax_fp16(row)


class VerifySession:
    """call_multi that returns one fp16 logit row per candidate, each
    row's winner pinned by the test."""

    def __init__(self, winners):
        self.winners = winners
        self.calls = []

    def call_multi(self, handle, inputs, outputs):
        self.calls.append((handle, inputs, outputs))
        return (50, 0x5, [b"".join(_fp16_row(w, 64) for w in self.winners)])


def test_verify_batches_k_rows_in_one_call():
    s = VerifySession([5, 6, 7, 8])
    v = Verifier(s, 0x42, in_sid=1, out_sid=2, out_len=4 * 128)
    rows = [b"r%d" % i * 16 for i in range(4)]
    out = v.verify([5, 6, 7, 8], rows)
    assert out.accepted == [5, 6, 7, 8] and out.bonus is None
    assert len(s.calls) == 1
    ins, outs = s.calls[0][1], s.calls[0][2]
    assert [sid for sid, _d in ins] == [1]
    assert len(ins[0][1]) == sum(len(r) for r in rows)
    assert outs == [(2, 4 * 128)]
    assert out.picks == [5, 6, 7, 8]


def test_verify_mismatch_yields_bonus():
    s = VerifySession([5, 6, 42, 9])
    v = Verifier(s, 0x42, 1, 2, 4 * 64)
    out = v.verify([5, 6, 7, 8], [b"r%d" % i * 16 for i in range(4)])
    assert out.accepted == [5, 6] and out.bonus == 42


def test_verify_k_bounds():
    s = VerifySession([1])
    v = Verifier(s, 0x42, 1, 2, 128)
    with pytest.raises(ChainError):
        v.verify([], [])
    with pytest.raises(ChainError):
        v.verify([1] * 9, [b"x"] * 9)
    with pytest.raises(ChainError):
        v.verify([1, 2], [b"x"])
