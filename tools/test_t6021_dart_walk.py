#!/usr/bin/env python3
"""Self-test for tools/t6021_dart_walk.py pure functions.

pte_pa decodes an io-pgtable-dart u64 PTE (pa = (pte & GENMASK(37,10)) << 4).
walk runs the three-level walk (pgd[iova>>36], mid[iova>>25], leaf[iova>>14],
11 bits per level, 16 KiB tables) over a synthetic in-memory table, returning
the leaf PA only when every level is populated and the leaf keeps VALID bit0.
kreader's coverage check raises on a physical address outside its segments
without touching /proc/kcore. Host-run (stdlib only).
"""
import importlib.util
import struct
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("t6021_dart_walk", REPO / "tools/t6021_dart_walk.py")
dw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dw)

PAGE = 0x4000
TABLE_PA = 0x2000000
MID_PA = 0x2100000
LEAF_PA = 0x2200000
PAGE_PA = 0x4300000


def make_pte(pa, valid=1):
    # encode a pte whose pte_pa() round-trips: pa is 16 KiB aligned
    return (pa >> 4) | valid


def build_mem(entries):
    """{pa: 8 bytes} -> kread closure."""
    def kread(pa, n):
        assert n == 8
        if pa not in entries:
            return b"\0" * 8
        return entries[pa]
    return kread


def map_iova(l1, l2, lf, leaf_pte):
    ents = {}
    ents[TABLE_PA + 8 * l1] = struct.pack("<Q", make_pte(MID_PA))
    ents[MID_PA + 8 * l2] = struct.pack("<Q", make_pte(LEAF_PA))
    ents[LEAF_PA + 8 * lf] = struct.pack("<Q", leaf_pte)
    return build_mem(ents)


def main():
    fails = []

    def check(name, got, want):
        if got != want:
            fails.append(f"{name}: got {got!r} want {want!r}")

    # pte_pa: pa = (pte & GENMASK(37,10)) << 4, flag bits below bit10 survive
    check("pte_pa raw decode", dw.pte_pa(0x430001), PAGE_PA)
    check("pte_pa decode", dw.pte_pa(make_pte(PAGE_PA)), PAGE_PA)
    check("pte_pa keeps bits 10+", dw.pte_pa(0x3FFF), 0x3C000)
    check("pte_pa flag bits masked", dw.pte_pa(make_pte(PAGE_PA) | 0x3FF), PAGE_PA)
    check("pte_pa top bits masked", dw.pte_pa(make_pte(PAGE_PA) | (1 << 60)), PAGE_PA)

    # walk: a full map returns the leaf PA
    iova = (1 << 36) | (2 << 25) | (3 << 14)
    kread = map_iova(1, 2, 3, make_pte(PAGE_PA))
    check("walk mapped", dw.walk(kread, TABLE_PA, iova), PAGE_PA)

    # offset bits below the leaf index do not change the result
    check("walk offset ignored",
          dw.walk(kread, TABLE_PA, iova | 0x3FFF), PAGE_PA)
    check("walk iova bit14 uses next index",
          dw.walk(kread, TABLE_PA, iova + PAGE), None)

    # empty at each level -> None
    check("walk empty pgd", dw.walk(build_mem({}), TABLE_PA, iova), None)
    kread = map_iova(1, 2, 3, make_pte(PAGE_PA))
    other = (1 << 36) | (5 << 25) | (3 << 14)
    check("walk empty mid", dw.walk(kread, TABLE_PA, other), None)
    other = (1 << 36) | (2 << 25) | (7 << 14)
    check("walk empty leaf", dw.walk(kread, TABLE_PA, other), None)

    # leaf present but VALID clear -> None
    kread = map_iova(1, 2, 3, make_pte(PAGE_PA) & ~1)
    check("walk leaf invalid", dw.walk(kread, TABLE_PA, iova), None)

    # upper iova indexes select different table slots
    iova_max = (0x7FF << 36) | (0x7FF << 25) | (0x7FF << 14)
    kread = map_iova(0x7FF, 0x7FF, 0x7FF, make_pte(0x5800000))
    check("walk max indices", dw.walk(kread, TABLE_PA, iova_max), 0x5800000)
    check("walk zero iova unmapped", dw.walk(kread, TABLE_PA, 0), None)

    # kreader: a pa outside the segments raises before touching /proc/kcore
    kread = dw.kreader([(0x1000, 0x100, 0x800)])
    try:
        kread(0x5000, 8)
        fails.append("kreader uncovered pa: no ValueError")
    except ValueError:
        pass
    try:
        kread(0x1000, 0x200)  # base covered, end not
        fails.append("kreader overhang pa: no ValueError")
    except ValueError:
        pass

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
