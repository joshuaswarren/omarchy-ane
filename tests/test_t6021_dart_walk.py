#!/usr/bin/env python3
"""Host checks for tools/t6021_dart_walk.py. No /dev/mem, no /proc/kcore.

walk() takes a kread callable, so the three-level io-pgtable is fabricated
as a {pa: u64} memory dict. kcore_segments/kreader get their ELF input
through a patched module `open` that serves a tmp file.
"""

import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import t6021_dart_walk as dw  # noqa: E402

MASK = (1 << 38) - (1 << 10)


def enc(pa, valid=1):
    """Encode a table/leaf PTE for a 16-byte-multiple pa."""
    return ((pa >> 4) & MASK) | valid


class Mem:
    def __init__(self, words):
        self.words = words

    def kread(self, pa, n):
        assert n == 8
        return struct.pack("<Q", self.words.get(pa, 0))


def table(entry_iova, leaf_pa):
    """A pgd->mid->leaf chain that maps exactly entry_iova -> leaf_pa."""
    pgd_pa, mid_pa = 0x1_0000_0000, 0x1_0000_4000
    l1_i = (entry_iova >> 36) & 0x7FF
    l2_i = (entry_iova >> 25) & 0x7FF
    lf_i = (entry_iova >> 14) & 0x7FF
    words = {
        pgd_pa + 8 * l1_i: enc(mid_pa),
        mid_pa + 8 * l2_i: enc(0x1_0000_8000),
        0x1_0000_8000 + 8 * lf_i: enc(leaf_pa),
    }
    return pgd_pa, Mem(words).kread


class TestWalk:
    def test_entry_alias_maps(self):
        pgd_pa, kread = table(dw.ENTRY_IOVA, 0x8_0000_0000)
        assert dw.walk(kread, pgd_pa, dw.ENTRY_IOVA) == 0x8_0000_0000

    def test_missing_pgd_unmapped(self):
        pgd_pa, kread = table(dw.ENTRY_IOVA, 0x8_0000_0000)
        assert dw.walk(kread, pgd_pa, dw.ENTRY_IOVA + 0x4000) is None

    def test_missing_mid_unmapped(self):
        # same l1 entry, different l2 index -> mid word 0
        pgd_pa, kread = table(dw.ENTRY_IOVA, 0x8_0000_0000)
        iova = dw.ENTRY_IOVA | (1 << 25)
        assert dw.walk(kread, pgd_pa, iova) is None

    def test_leaf_not_valid_unmapped(self):
        pgd_pa, kread = table(dw.ENTRY_IOVA, 0x8_0000_0000)
        lf_i = (dw.ENTRY_IOVA >> 14) & 0x7FF
        words = {0x1_0000_8000 + 8 * lf_i: enc(0x9_0000_0000, valid=0)}
        # rebuild full chain with the invalid leaf
        l1_i = (dw.ENTRY_IOVA >> 36) & 0x7FF
        l2_i = (dw.ENTRY_IOVA >> 25) & 0x7FF
        words[pgd_pa + 8 * l1_i] = enc(0x1_0000_4000)
        words[0x1_0000_4000 + 8 * l2_i] = enc(0x1_0000_8000)
        assert dw.walk(Mem(words).kread, pgd_pa, dw.ENTRY_IOVA) is None


class TestPtePa:
    def test_round_trip(self):
        for pa in (0x1_0000_0000, 0x8_0000_0000, 0x3_FFFF_0000):
            assert dw.pte_pa(enc(pa)) == pa

    def test_fw_iova_leaf(self):
        # leaf pa must stay inside the 38-bit field the decoder claims
        pa = 0x2_0000_0000
        assert dw.pte_pa(enc(pa)) == pa


def elf_with_loads(loads):
    """A minimal ELF64 header + program headers for kcore_segments."""
    hdr = bytearray(64)
    hdr[:4] = b"\x7fELF"
    hdr[4] = 2
    struct.pack_into("<Q", hdr, 0x20, 64)            # e_phoff
    struct.pack_into("<HH", hdr, 0x36, 56, len(loads))  # phentsize, phnum
    phs = b""
    for p_type, p_offset, p_paddr, p_filesz in loads:
        ph = bytearray(56)
        struct.pack_into("<I", ph, 0, p_type)
        struct.pack_into("<QQQQQ", ph, 8, p_offset, 0, p_paddr, p_filesz, 0)
        phs += bytes(ph)
    return bytes(hdr) + phs


def patched_open(tmp, payload):
    real_open = open

    def fake(path, mode="r", *a, **kw):
        if path == "/proc/kcore":
            return real_open(tmp, mode.replace("r", "rb") if "b" not in mode else mode)
        return real_open(path, mode, *a, **kw)
    return fake


class TestKcore:
    def test_segments_parsed(self, tmp_path, monkeypatch):
        f = tmp_path / "kcore"
        f.write_bytes(elf_with_loads([
            (1, 0x1000, 0x1_0000_0000, 0x8000),
            (4, 0x9000, 0, 0),          # PT_NOTE ignored
            (1, 0xA000, 0x8_0000_0000, 0x4000),
        ]) + b"\0" * 0x8000)
        monkeypatch.setattr(dw, "open", patched_open(str(f), None), raising=False)
        segs = dw.kcore_segments()
        assert segs == [(0x1_0000_0000, 0x8000, 0x1000),
                        (0x8_0000_0000, 0x4000, 0xA000)]

    def test_kreader_reads_and_refuses(self, tmp_path, monkeypatch):
        data = elf_with_loads([(1, 0x1000, 0x1_0000_0000, 0x4000)])
        data += b"\0" * (0x1000 - len(data))
        data += struct.pack("<Q", 0xDEADBEEF) + b"\0" * (0x4000 - 8)
        f = tmp_path / "kcore"
        f.write_bytes(data)
        monkeypatch.setattr(dw, "open", patched_open(str(f), None), raising=False)
        kread = dw.kreader([(0x1_0000_0000, 0x4000, 0x1000)])
        assert struct.unpack("<Q", kread(0x1_0000_0000, 8))[0] == 0xDEADBEEF
        with pytest.raises(ValueError, match="not covered"):
            kread(0x9_0000_0000, 8)
