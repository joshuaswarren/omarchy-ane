#!/usr/bin/env python3
"""H18 program pack (ANEP) structure: what the emitter may write, what the
reader must refuse.

The kernel parser (ane_h18_prog_parse) and the userspace reader
(tools/ane_chain.parse_anep) enforce the same rules. These tests build a
minimal valid pack in Python, mutate exactly one field per case and pin the
ChainError reason, so a relaxed check fails here by name. The committed
fixture packs, built by the real emitter (hwx2anep), must always parse.
"""

import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from ane_chain import ChainError, parse_anep

MAGIC = 0x50454E41
TABLES = 0x20 + 4 * 0x20          # header + 2 section + 2 buffer records
SEC0 = (1, 0x20, 0xA0)            # id, size, offset
SEC1 = (2, 0x30, 0xC0)
DATA_OFF, DATA_SIZE = 0xF0, 0x20  # initial data of input buffer 5
FSIZE = DATA_OFF + DATA_SIZE       # 0x110
BIG = 0xFFFFFFFFFFFFFFFF


def _sec_rec(i):
    return 0x20 + i * 0x20


def _io_rec(i):
    return 0x20 + (2 + i) * 0x20


def build_pack(sec0=SEC0, sec1=SEC1, data=(DATA_OFF, DATA_SIZE)):
    """The minimal valid pack the C harness builds (make_min_anep)."""
    buf = bytearray(FSIZE)
    struct.pack_into("<4I", buf, 0, MAGIC, 1, 2, 2)
    struct.pack_into("<Q", buf, 16, FSIZE)
    for rec, (sid, size, off) in ((_sec_rec(0), sec0), (_sec_rec(1), sec1)):
        struct.pack_into("<I", buf, rec, sid)
        struct.pack_into("<QQ", buf, rec + 8, size, off)
        buf[off:off + size] = bytes([0x11 + sid]) * size
    struct.pack_into("<IIQQQQ", buf, _io_rec(0), 5, 0, 0x4000, data[0], data[1], 0)
    struct.pack_into("<IIQQQQ", buf, _io_rec(1), 4, 1, 0x4000, 0, 0, 0)
    buf[data[0]:data[0] + data[1]] = b"\xaa" * data[1]
    return bytes(buf)


def patch(pack, off, val, fmt="<Q"):
    buf = bytearray(pack)
    struct.pack_into(fmt, buf, off, val)
    return bytes(buf)


# (the parser's reason, the byte offset mutated, the value written, its format)
REFUSALS = [
    # section against section
    ("two sections overlap", _sec_rec(1) + 16, SEC0[2], "<Q"),
    ("two sections overlap", _sec_rec(1) + 16, SEC0[2] + 0x10, "<Q"),
    ("a section record is out of range", _sec_rec(1) + 16, SEC0[2] + SEC0[1] - 1, "<Q"),
    # section against the file, alignment, id
    ("a section record is out of range", _sec_rec(1) + 8, FSIZE - SEC1[2] + 1, "<Q"),
    ("a section record is out of range", _sec_rec(1) + 8, 0, "<Q"),
    ("a section record is out of range", _sec_rec(1) + 8, BIG, "<Q"),
    ("a section record is out of range", _sec_rec(1) + 16, BIG, "<Q"),
    ("a section record is out of range", _sec_rec(1) + 16, SEC1[2] + 8, "<Q"),
    ("a section record is out of range", _sec_rec(1) + 16, TABLES - 1, "<Q"),
    ("a section record is out of range", _sec_rec(1), 10, "<I"),
    ("two sections with the same id", _sec_rec(1), 1, "<I"),
    # buffer data against the sections
    ("a buffer's initial data overlaps a section", _io_rec(0) + 16, SEC0[2] + 8, "<Q"),
    ("a buffer's initial data overlaps a section", _io_rec(0) + 16, SEC1[2], "<Q"),
    # buffer data against the tables and the file
    ("a buffer record is out of range", _io_rec(0) + 16, 0x40, "<Q"),
    ("a buffer record is out of range", _io_rec(0) + 16, TABLES - 1, "<Q"),
    ("a buffer record is out of range", _io_rec(0) + 16, BIG, "<Q"),
    ("a buffer record is out of range", _io_rec(0) + 24, DATA_SIZE + 1, "<Q"),
    ("a buffer record is out of range", _io_rec(0) + 24, BIG, "<Q"),
    ("a buffer record is out of range", _io_rec(0) + 24, 0x4001, "<Q"),
    # a zero filled buffer carries a zero data offset
    ("a buffer record is out of range", _io_rec(1) + 16, DATA_OFF, "<Q"),
    ("a buffer record is out of range", _io_rec(1) + 16, BIG, "<Q"),
    # buffer id, direction, size
    ("two buffers with the same id", _io_rec(1), 5, "<I"),
    ("a buffer record is out of range", _io_rec(1) + 4, 3, "<I"),
    ("a buffer record is out of range", _io_rec(1) + 8, 0, "<Q"),
]


@pytest.mark.parametrize("why,off,val,fmt", REFUSALS,
                         ids=[f"{i}-{why}" for i, (why, *_ ) in enumerate(REFUSALS)])
def test_reader_refuses(why, off, val, fmt):
    with pytest.raises(ChainError, match=why):
        parse_anep(patch(build_pack(), off, val, fmt))


def test_valid_pack_round_trips():
    secs, ios = parse_anep(build_pack())
    assert secs == [SEC0, SEC1]
    assert ios == [(5, 0, 0x4000, DATA_OFF, DATA_SIZE), (4, 1, 0x4000, 0, 0)]


def test_touching_sections_are_not_an_overlap():
    """The emitter writes sections back to back: one ends where the next
    starts, and that is how every real pack is laid out."""
    secs, _ = parse_anep(build_pack())
    assert secs[0][2] + secs[0][1] == secs[1][2]


def test_two_buffers_data_disjoint_then_one_shared_byte():
    """The output buffer takes its own initial data right behind the input's
    data (accepted); moved one byte earlier it shares a byte (refused)."""
    pack = bytearray(build_pack())
    pack += b"\xbb" * 0x10
    struct.pack_into("<Q", pack, 16, FSIZE + 0x10)
    struct.pack_into("<QQ", pack, _io_rec(1) + 16, FSIZE, 0x10)
    assert parse_anep(bytes(pack))[1][1][3:] == (FSIZE, 0x10)
    struct.pack_into("<Q", pack, _io_rec(1) + 16, FSIZE - 1)
    with pytest.raises(ChainError, match="two buffers' initial data overlap"):
        parse_anep(bytes(pack))


def test_header_and_tables():
    pack = build_pack()
    with pytest.raises(ChainError, match="shorter than its header"):
        parse_anep(pack[:0x10])
    # a truncated file is caught by the header size first, as the kernel does
    with pytest.raises(ChainError, match="header size"):
        parse_anep(pack[:0x80])
    # a header that claims the short size: the tables then run past the end
    with pytest.raises(ChainError, match="record tables do not fit"):
        parse_anep(patch(pack[:0x80], 16, 0x80))
    with pytest.raises(ChainError, match="not an ANEP file"):
        parse_anep(patch(pack, 0, 0x5151454E, "<I"))
    with pytest.raises(ChainError, match="header size"):
        parse_anep(pack[:-1])
    with pytest.raises(ChainError, match="count out of range"):
        parse_anep(patch(pack, 8, 10, "<I"))
    with pytest.raises(ChainError, match="count out of range"):
        parse_anep(patch(pack, 12, 17, "<I"))
    with pytest.raises(ChainError, match="count out of range"):
        parse_anep(patch(pack, 12, 0, "<I"))


def test_the_committed_fixture_packs_parse_and_follow_the_rules():
    """Every real pack the emitter wrote: inside the file, disjoint, ids in
    range, output buffers zero filled, within the driver's limits."""
    packs = sorted((ROOT / "tests" / "fixtures").glob("h18-*/pack*.anep"))
    assert len(packs) >= 4
    for pack in packs:
        secs, ios = parse_anep(pack.read_bytes())
        n = pack.stat().st_size
        tables = 0x20 + (len(secs) + len(ios)) * 0x20
        assert len(secs) == len({s[0] for s in secs})
        for sid, size, off in secs:
            assert 1 <= sid <= 9 and 0 < size <= 0xa000000
            assert off % 16 == 0 and tables <= off and off + size <= n
        for a in secs:
            for b in secs:
                if a is not b:
                    assert not (a[2] < b[2] + b[1] and b[2] < a[2] + a[1])
        for bid, dirn, size, doff, dsize in ios:
            assert dirn in (0, 1, 2) and 0 < size <= 0xa000000
            assert dsize <= size and (dsize or not doff)
            if dirn == 1:
                assert (doff, dsize) == (0, 0)
            for sid, size, off in secs:
                assert not (dsize and doff < off + size and off < doff + dsize)
