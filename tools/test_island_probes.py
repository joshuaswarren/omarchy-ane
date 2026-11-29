#!/usr/bin/env python3
"""Self-test for tools/island_probes.py — the pack/unpack/compare
helpers behind the probe runner.

alloc's tile rounding, fp16 pack->unpack round-trip through the
strided surface, unpack_flat into compare (exact bits + padding
check), and the bool surface both ways. Host-run (numpy only).
"""
import importlib.util
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "island_probes", REPO / "tools/island_probes.py")
ip = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ip)

f16 = np.float16


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    d = dict(role="x", dtype="fp16", N=1, C=3, H=2, W=4,
             row_bytes=16)

    # alloc rounds the strided surface up to a tile
    check("alloc", ip.alloc(d) ==
          ((3 * 2 * 16) + 0x3FFF) & ~0x3FFF)
    d2 = dict(d, C=256)
    check("alloc tile", ip.alloc(d2) %
          0x4000 == 0 and ip.alloc(d2) >= 256 * 2 * 16)

    # fp16 round trip with row padding
    logical = np.arange(1 * 3 * 2 * 4, dtype=f16).reshape(1, 3, 2, 4)
    arr = ip.pack_fp16(d, logical)
    row_elems = 8
    # element (0,c,h,w) lands at c*H*row_elems + h*row_elems + w
    check("pack offset", arr[2 * 2 * 8 + 1 * 8 + 3] ==
          logical[0, 2, 1, 3])
    used = {c * 16 + h * 8 + w
            for c in range(3) for h in range(2) for w in range(4)}
    check("pack pad zero", all(
        arr[i] == 0 for i in range(len(arr)) if i not in used))

    with tempfile.NamedTemporaryFile(suffix=".f16") as f:
        arr.tofile(f.name)
        out, flat = ip.unpack_fp16(d, f.name)
    check("unpack", np.array_equal(out, logical))
    check("flat", np.array_equal(flat, arr))

    # compare: identical -> all exact, zero pad
    exact, pad = ip.compare_fp16_surface(
        d, logical, flat, logical.view(np.uint16).reshape(-1))
    check("compare exact", exact == logical.size)
    check("compare pad", pad == 0)
    # flip a used bit and a pad bit
    bad_bits = logical.view(np.uint16).reshape(-1).copy()
    bad_bits[0] ^= 1
    exact, _ = ip.compare_fp16_surface(d, logical, flat, bad_bits)
    check("compare one off", exact == logical.size - 1)
    flat2 = flat.copy()
    flat2[8 + 4] = 1                      # pad element of row 0
    _, pad = ip.compare_fp16_surface(d, logical, flat2, bad_bits)
    check("pad counted", pad == 1)

    # bool surface
    db = dict(role="mask", dtype="bool", N=1, C=2, H=2, W=3,
              row_bytes=8)
    logical_b = np.arange(12, dtype=np.uint8).reshape(1, 2, 2, 3)
    arrb = ip.pack_bool(db, logical_b)
    check("bool pack", arrb[1 * 2 * 8 + 1 * 8 + 2] ==
          logical_b[0, 1, 1, 2])
    usedb = {c * 16 + h * 8 + w
             for c in range(2) for h in range(2) for w in range(3)}
    check("bool pad", all(
        arrb[i] == 0 for i in range(len(arrb)) if i not in usedb))
    with tempfile.NamedTemporaryFile() as f:
        arrb.tofile(f.name)
        outb = ip.unpack_bool(db, f.name)
    check("bool round", np.array_equal(outb, logical_b))

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
