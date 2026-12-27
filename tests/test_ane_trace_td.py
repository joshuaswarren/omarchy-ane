#!/usr/bin/env python3
"""Host checks for tools/ane_trace_td.py: the ATD1 trace reader, the
per-call record grouping and the take-time interpolation. The binary
trace and the TD word layouts are fabricated; no device is involved."""

import struct
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_trace_td as td

CALL, ACK, TD, EVENT, GATE, DONE = 1, 2, 3, 4, 5, 6


def write_trace(path, recs, cap=64, dropped=0, calls=None):
    n = len(recs)
    hdr = struct.pack("<6I", 0x31445441, 16, cap, n, dropped,
                      n if calls is None else calls)
    hdr += b"\0" * (32 - len(hdr))   # records start at offset 32
    body = b"".join(struct.pack("<QIHH", *r) for r in recs)
    path.write_bytes(hdr + body)


def test_read_trace(tmp_path):
    recs = [(1000, 0xABC, CALL, 7), (2000, 0, ACK, 7)]
    p = tmp_path / "t.atd"
    write_trace(p, recs, cap=64, dropped=3, calls=7)
    hdr, out = td.read_trace(str(p))
    assert hdr == {"cap": 64, "n": 2, "dropped": 3, "calls": 7}
    assert out == recs


def test_read_trace_rejects_bad_magic(tmp_path):
    p = tmp_path / "t.atd"
    p.write_bytes(struct.pack("<6I", 0xDEAD, 16, 64, 0, 0, 0))
    with pytest.raises(AssertionError):
        td.read_trace(str(p))


def test_per_call_groups_and_splits():
    # call 9: CALL, ACK, TDs from nid 4 (own) plus a stale nid 7 sample,
    # EVENT w=1 (fin), DONE
    recs = [
        (1_000, 0, CALL, 9),
        (2_000, 0, ACK, 9),
        (3_000, (7 << 16) | 1, TD, 9),          # stale nid 7 sample
        (4_000, (4 << 16) | 0, TD, 9),          # nid 4, last-taken idx 0
        (5_000, (4 << 16) | 2, TD, 9),          # nid 4, idx 2
        (6_000, 1, EVENT, 9),
        (7_000, 3, DONE, 9),
    ]
    cls = td.per_call(recs)
    assert len(cls) == 1
    cl = cls[0]
    assert cl["call"] == 9
    assert cl["t_call"] == 1_000 and cl["ack"] == 2_000
    assert cl["own"] == [(4_000, 0), (5_000, 2)]   # (time, index)
    assert cl["stale"] == [(7 << 16) | 1]
    assert cl["fin"] == 6_000
    assert cl["done"] == (7_000, 3)
    # a call without an ACK is dropped
    assert td.per_call([(1_000, 0, CALL, 5), (2_000, (1 << 16), TD, 5)]) == []


def test_take_times_interpolates():
    cl = {"ack": 0, "own": [(1_000_000, 2)]}
    times = td.take_times(cl, 3)
    # tasks 0,1,2 spread evenly over (ack, first TD]: 1/3, 2/3, 1.0 ms
    assert np.allclose(times, [1 / 3, 2 / 3, 1.0])
    # a later sample extends only indices past the previous one
    cl2 = {"ack": 0, "own": [(1_000_000, 0), (2_000_000, 2)]}
    times2 = td.take_times(cl2, 3)
    assert times2[0] == pytest.approx(1.0)
    assert times2[1] == pytest.approx(1.5)
    assert times2[2] == pytest.approx(2.0)


# --- census(): the ANEC task-descriptor reader --------------------------------

def pack_stream(*tasks):
    """Concatenate 16-byte-aligned task descriptors of word lists."""
    out = b""
    for words in tasks:
        out = out + struct.pack(f"<{len(words)}I", *words)
        out = out + b"\0" * ((-len(out)) % 16)
    return out


def one_ne_task(idx=0):
    """Eight header words, then five single-word register writes: sizes and the NE marker.
    tw[0] carries the task index in its low half and the word count in its high half."""
    header = [idx, 0, 0, 0, 0, 0, 0, 0]          # tw[7] & 3 != 3: eight header words
    def record(address, value):                   # count-of-one write: (address/4) | 0 << 15
        return [address // 4, value]
    words = header
    for address, value in ((0x00, (4 << 16) | 8), (0x0C, 8), (0x10, 2), (0x14, (4 << 16) | 4),
                           (0x3C, 0x100000)):
        words = words + record(address, value)
    words[0] |= len(words) << 16
    return words


def write_anec(path, stream, td_size=None):
    head = bytearray(0x1000)
    struct.pack_into("<Q", head, 0x10, len(stream) if td_size is None else td_size)
    path.write_bytes(bytes(head) + stream)


def test_census_reads_sizes_and_the_ne_marker(tmp_path):
    path = tmp_path / "prog.anec"
    write_anec(path, pack_stream(one_ne_task(idx=3)))
    rows = td.census(path)
    assert len(rows) == 1
    row = rows[0]
    assert row["idx"] == 3 and row["ne"] is True
    assert row["inC"] == 8 and row["outC"] == 2 and row["outW"] == 4 and row["outH"] == 4
    assert row["macs"] == 8 * 2 * 4 * 4
    assert row["sbytes"] == 0 and row["dbytes"] == 0  # no DMA enable bits were set


def test_census_refuses_a_descriptor_cut_off_in_its_stream(tmp_path):
    path = tmp_path / "cut.anec"
    words = one_ne_task()
    stream = struct.pack(f"<{len(words) - 1}I", *words[:-1])  # ends inside the declared words
    write_anec(path, stream)
    with pytest.raises(ValueError, match="cut off"):
        td.census(path)


def test_census_refuses_a_descriptor_whose_words_run_past_the_stream(tmp_path):
    path = tmp_path / "short.anec"
    words = one_ne_task()
    stream = pack_stream(words[:6])               # header declares more words than follow
    write_anec(path, stream)
    with pytest.raises(ValueError, match="cut off"):
        td.census(path)


def test_census_skips_an_empty_slot(tmp_path):
    path = tmp_path / "gap.anec"
    stream = pack_stream([0] * 4, one_ne_task(idx=1))  # one zeroed 16-byte slot: an empty task
    write_anec(path, stream)
    rows = td.census(path)
    assert [row["idx"] for row in rows] == [1]


def test_main_rejects_the_wrong_number_of_arguments(capsys):
    assert td.main([]) == 2
    assert td.main(["a", "b", "c"]) == 2
    captured = capsys.readouterr()
    assert "usage" in captured.err


def test_main_names_a_missing_or_bad_file_without_a_traceback(tmp_path, capsys):
    assert td.main([str(tmp_path / "absent.bin")]) == 2
    assert "ane_trace_td:" in capsys.readouterr().err
    bad = tmp_path / "bad.bin"
    bad.write_bytes(b"nope")
    assert td.main([str(bad)]) == 2
    assert "ane_trace_td:" in capsys.readouterr().err
