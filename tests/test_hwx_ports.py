#!/usr/bin/env python3
"""Host checks for tools/hwx_ports.py over fabricated HWX/ANEC/task-stream
blobs — no staged packages.

Layouts (from the tool):
  HWX: <5I> header at 0 (magic BEEFFACE, subtype 5, ncmds), command records
       at +32: <2I> cmd/size. cmd 4 kind 4 = 64-slot IOVA table; kind 3 =
       tensor descriptor; 0x40 = LC name record; 0x19 = segment sections.
  ANEC: 0x1000 header — stream_size@0x10, kernel_bytes@0x18, inputCount@0x20,
        tiles@0x28(32I); task stream follows. A task record is `words` u32s
       (count in the high u16 of word0); dense headers at index 8 or 9.
"""

import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import hwx_ports as hp  # noqa: E402


def seg_cmd(seg, entries):
    rec = bytearray(72 + 80 * len(entries))  # record-relative (header at 0)
    rec[8:24] = seg.encode().ljust(16, b"\0")
    struct.pack_into("<I", rec, 64, len(entries))
    for i, (name, addr, length) in enumerate(entries):
        struct.pack_into("<16s16s2Q", rec, 72 + i * 80,
                         name.encode(), b"", addr, length)
    struct.pack_into("<2I", rec, 0, 0x19, len(rec))
    return bytes(rec)


def name_cmd(addr, name):
    rec = bytearray(max(0x19 + len(name), 0x20))  # parser wants size >= 0x20
    struct.pack_into("<Q", rec, 0x10, addr)
    rec[0x18:0x18 + len(name) + 1] = name.encode() + b"\0"
    struct.pack_into("<2I", rec, 0, 0x40, len(rec))
    return bytes(rec)


def slots_cmd(slot_list):
    rec = bytearray(0x10 + 64 * 0x10)  # one 16-byte record per BAR slot
    struct.pack_into("<I", rec, 8, 4)
    for i, a in enumerate(slot_list):
        struct.pack_into("<Q", rec, 0x10 + i * 0x10, a)
    struct.pack_into("<2I", rec, 0, 4, len(rec))
    return bytes(rec)


def tensor_cmd(symbol, binding, ecode, shape, strides, surf):
    rec = bytearray(0x78 + 64)
    struct.pack_into("<I", rec, 8, 3)
    struct.pack_into("<I", rec, 0x14, binding)
    struct.pack_into("<I", rec, 0x20, 0x78)
    struct.pack_into("<I", rec, 0x24, ecode)
    struct.pack_into("<4I", rec, 0x28, *shape)
    struct.pack_into("<4Q", rec, 0x50, *strides)
    struct.pack_into("<Q", rec, 0x70, surf)
    rec[0x78:0x78 + len(symbol)] = symbol.encode()
    struct.pack_into("<2I", rec, 0, 4, len(rec))
    return bytes(rec)


def hwx(cmds):
    hdr = struct.pack("<5I", 0xBEEFFACE, 0, 5, 0, len(cmds)) + b"\0" * 12
    return hdr + b"".join(cmds)


TEXT, CONST, IN_A, OUT_A = 0x1000, 0x2000, 0x10000, 0x20000


def good_hwx():
    return hwx([
        seg_cmd("__TEXT", [("__text", TEXT, 0x800), ("__const", CONST, 0x400)]),
        seg_cmd("__DATA", [("__data", IN_A, 0x4000), ("__data2", OUT_A, 0x4000)]),
        name_cmd(IN_A, "x"), name_cmd(OUT_A, "y"),
        slots_cmd([TEXT, CONST, 0, 0, IN_A, OUT_A]),
        tensor_cmd("x", 1, 5, [1, 1, 1, 4], [8, 8, 8, 2], 0x1000),
        tensor_cmd("y@output", 2, 5, [1, 1, 1, 4], [8, 8, 8, 2], 0x1000),
    ])


def task(words):
    rec = struct.pack(f"<{len(words)}I", *words)
    return rec + b"\0" * (-len(rec) % 16)


def bar_ref(slot, register, offset):
    """Dense record, bit29 BAR ref: slot 28:23, reg 14:0, 2 payload words."""
    hdr = (1 << 29) | (slot << 23) | (1 << 15) | (register // 4)
    return [hdr, offset & 0xFFFFFFFF, offset >> 32]


def anec(stream, kernel_bytes, input_count, tiles):
    hdr = bytearray(0x1000)
    struct.pack_into("<Q", hdr, 0x10, len(stream))
    struct.pack_into("<Q", hdr, 0x18, kernel_bytes)
    struct.pack_into("<I", hdr, 0x20, input_count)
    struct.pack_into("<32I", hdr, 0x28, *tiles)
    return bytes(hdr) + stream


def good_anec():
    tw = [14 << 16, 0, 0, 0, 0, 0, 0, 0]
    tw += bar_ref(4, 0x1110, 0)        # srcA on slot 4 (input x)
    tw += bar_ref(5, 0x1508, 0)        # dst on slot 5 (output y)
    tiles = [0] * 32
    tiles[4] = tiles[5] = 1            # one 16 KiB tile each
    return anec(task(tw), 0x400, 1, tiles)


def good_mil(tmp_path):
    p = tmp_path / "model.mil"
    p.write_text("""program(1.0)
{
    func main<ios16>(tensor<fp16, [4]> x) {
        tensor<fp16, [4]> y = add(x = x, y = x)[];
    } -> (y);
}
""")
    return p


class TestHelpers:
    def test_round_up(self):
        assert hp.round_up(0x4000) == 0x4000
        assert hp.round_up(0x4001) == 0x8000
        assert hp.round_up(0) == 0

    def test_register_class(self):
        assert hp.register_class(0x1110) == "srcA"
        assert hp.register_class(0x1508) == "dst"
        assert hp.register_class(0x1908) == "kdma"
        assert hp.register_class(0x9999) is None

    def test_mil_dtypes(self, tmp_path):
        d = hp._mil_dtypes(good_mil(tmp_path))
        assert d == {"x": "fp16", "y": "fp16"}

    def test_ambiguity_fields(self):
        group = [{"name": "a", "bar_slot": 4}, {"name": "b", "bar_slot": 5}]
        e = hp.ambiguity("prog_999", "input", [1, 4], [8, 2], group)
        assert e["ports"] == ["a", "b"] and e["bar_slots"] == [4, 5]
        assert "resolved_by" not in e
        e2 = hp.ambiguity("prog_020", "input", [1, 4], [8, 2], group)
        assert "Prog20Map" in e2["resolved_by"]


class TestParseHwx:
    def test_full_parse(self):
        h = hp.parse_hwx(good_hwx())
        assert h["slots"] == [TEXT, CONST, 0, 0, IN_A, OUT_A]
        assert h["sections"][TEXT] == ("__TEXT", "__text", 0x800)
        assert h["names"][IN_A] == "x"
        assert h["tensors"]["y"]["output_symbol"] is True
        assert h["tensors"]["y"]["binding"] == 2
        assert h["tensors"]["x"]["shape"] == [1, 1, 1, 4]

    def test_bad_magic(self):
        with pytest.raises(ValueError, match="not an H14"):
            hp.parse_hwx(b"\0" * 64)

    def test_no_descriptor(self):
        blob = hwx([seg_cmd("__TEXT", [("__text", TEXT, 0x800)])])
        with pytest.raises(ValueError, match="no H14 program descriptor"):
            hp.parse_hwx(blob)


class TestTaskRecords:
    def test_refs_and_tasks(self):
        tw = [14 << 16, 0, 0, 0, 0, 0, 0, 0]
        tw += bar_ref(4, 0x1508, 0x200)
        tw += bar_ref(5, 0x1110, 0)
        blob = anec(task(tw), 0x400, 1, [0] * 32)
        got = list(hp.task_records(blob))
        assert got == [(0, [(4, 0x1508, 0x200), (5, 0x1110, 0)], [])]

    def test_unbarred_base_words(self):
        # dense sequential write of 1 word to TileDMA dst base (no BAR ref)
        tw = [10 << 16, 0, 0, 0, 0, 0, 0, 0]
        tw += [(0 << 15) | (0x1508 // 4), 0xDEAD]
        blob = anec(task(tw), 0x400, 1, [0] * 32)
        [(task_i, refs, unbarred)] = hp.task_records(blob)
        assert refs == [] and unbarred == [0x1508]

    def test_masked_write_expands(self):
        # bit31 set: mask write, bit0 of mask -> register+4 also written
        tw = [10 << 16, 0, 0, 0, 0, 0, 0, 0]
        tw += [0x80000000 | (1 << 15) | (0x1508 // 4), 1, 2]
        [(t, refs, unbarred)] = hp.task_records(anec(task(tw), 0, 0, [0] * 32))
        assert 0x150C in unbarred and 0x1508 in unbarred


class TestDerive:
    def test_happy_path(self, tmp_path):
        t = hp.derive_program("prog_000",
                              _write(tmp_path, "m.hwx", good_hwx()),
                              _write(tmp_path, "p.anec", good_anec()),
                              good_mil(tmp_path))
        assert t["exceptions"] == []
        ports = {p["name"]: p for p in t["ports"]}
        assert ports["x"]["direction"] == "input" and ports["x"]["channel"] == 5
        assert ports["y"]["direction"] == "output" and ports["y"]["channel"] == 4
        cov = {c["bar_slot"]: c for c in t["dma_coverage"]}
        assert "srcA" in cov[4]["dma_classes"]
        assert "dst" in cov[5]["dma_classes"]

    def test_unreferenced_port_flagged(self, tmp_path):
        # task stream references only slot 5 -> input x is never used
        tw = [11 << 16, 0, 0, 0, 0, 0, 0, 0] + bar_ref(5, 0x1508, 0)
        tiles = [0] * 32
        tiles[4] = tiles[5] = 1
        t = hp.derive_program("prog_000",
                              _write(tmp_path, "m.hwx", good_hwx()),
                              _write(tmp_path, "p.anec", anec(task(tw), 0x400, 1, tiles)),
                              good_mil(tmp_path))
        assert any("never referenced" in e for e in t["exceptions"])

    def test_input_written_flagged(self, tmp_path):
        tw = [14 << 16, 0, 0, 0, 0, 0, 0, 0]
        tw += bar_ref(4, 0x1508, 0)      # dst on the input slot
        tw += bar_ref(5, 0x1508, 0)
        tiles = [0] * 32
        tiles[4] = tiles[5] = 1
        t = hp.derive_program("prog_000",
                              _write(tmp_path, "m.hwx", good_hwx()),
                              _write(tmp_path, "p.anec", anec(task(tw), 0x400, 1, tiles)),
                              good_mil(tmp_path))
        assert any("is written by task DMA" in e for e in t["exceptions"])


def _write(tmp_path, name, data):
    p = tmp_path / name
    p.write_bytes(data)
    return p
