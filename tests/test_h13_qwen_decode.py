#!/usr/bin/env python3
"""Host checks for tools/h13_qwen_decode.py: the ANEC bind walk, the
state port pairing and the Deferred reshape stub. Requires
MIL_HWXC_DIR pointing at a mil-hwx-compiler checkout (the module
refuses to import without it); skipped where that is unset."""

import os
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

pytestmark = pytest.mark.skipif(
    not os.environ.get("MIL_HWXC_DIR"),
    reason="h13_qwen_decode imports h13_run_linux from MIL_HWXC_DIR")

import h13_qwen_decode as h13


def test_deferred_reshape_returns_self():
    d = h13.Deferred()
    assert d.reshape(2, 3) is d
    assert d.reshape((4,)) is d


def test_state_pairs_exactly_once():
    pr = {"states": [{"in_port": "s_in", "out_port": "s_out",
                      "in_shape": [1, 2]}]}
    in_ports = [{"name": "x"}, {"name": "s_in"}, {"name": "y"}]
    out_ports = [{"name": "z"}, {"name": "s_out"}]
    assert h13.state_pairs(pr, in_ports, out_ports, 0) == [(1, 1, (1, 2))]

    # missing dst surface -> Refuse
    bad_out = [{"name": "z"}, {"name": "other"}]
    with pytest.raises(Exception):
        h13.state_pairs(pr, in_ports, bad_out, 0)

    # duplicate in-port name -> Refuse (not exactly one match)
    dup_in = [{"name": "s_in"}, {"name": "s_in"}, {"name": "y"}]
    with pytest.raises(Exception):
        h13.state_pairs(pr, dup_in, out_ports, 0)


def make_anec(tasks):
    """Fabricate the ANEC bytes walk() parses: header fields, tiles[32]
    at 0x28, then task records chained by next-offset at +28."""
    data = bytearray()
    offsets = []
    for i, t in enumerate(tasks):
        offsets.append(len(data))
        data += t
    for i, off in enumerate(offsets[:-1]):
        struct.pack_into("<I", data, off + 28, offsets[i + 1])
    hdr = bytearray(0x1000)
    struct.pack_into("<QIIQQII", hdr, 0,
                     0, len(tasks[0]) if tasks else 0, len(tasks),
                     len(data), 0, 1, 1)   # first=task0 bytes; src_count=1 dst_count=1
    return bytes(hdr) + bytes(data)


def task(sel_bits, regs, next_size=None):
    """A task record: w(7..9) header words, then packed reg headers.
    w(8) = sel (src/dst channel selects), w(9)&3 decides the +1 index.
    regs: {header_word: [values...]}."""
    words = [0] * 10
    words[8] = sel_bits
    words[9] = 0
    for h, vals in regs.items():
        words.append(h)
        words += vals
    # w(1): ((sz/4)-1) in bits 16..24, the byte size the walk reads for
    # the following task's slice
    words[1] = (((len(words)) - 1) << 16)
    buf = bytearray(struct.pack(f"<{len(words)}I", *words))
    return bytes(buf)


def test_walk_picks_src_and_dst():
    # channel selects in w(8): bits 0-5 src ch A, 6-11 src ch B, 12-17 dst
    # the walk marks a channel only when its reg (0x13800/0x13804/0x17800)
    # holds a value != 0x8880 and the channel has tiles
    sel = (5 & 31) | ((6 & 31) << 6) | ((7 & 31) << 12)
    # reg header: cnt-1 in bits 31:26, base in bits 25:0.  One reg each.
    def reg_hdr(base, cnt):
        return ((cnt - 1) << 26) | base
    t = task(sel, {
        reg_hdr(0x13800, 1): [0x1000],   # src ch5 active
        reg_hdr(0x13804, 1): [0x8880],   # src ch6 inactive (sentinel)
        reg_hdr(0x17800, 1): [0x2000],   # dst ch7 active
    })
    anec = bytearray(make_anec([t]))
    tiles = [0] * 32
    tiles[5] = tiles[6] = tiles[7] = 1
    struct.pack_into("<32I", anec, 40, *tiles)
    srcs, dsts, out_tiles = h13.walk(bytes(anec))
    assert 5 in srcs
    assert 7 in dsts
    assert 6 not in srcs and 6 not in dsts
    assert tuple(out_tiles) == tuple(tiles)
