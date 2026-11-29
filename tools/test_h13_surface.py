#!/usr/bin/env python3
"""Self-test for tools/h13_surface.py: strided fp16 surface pack/unpack.

Covers surface_view shape/stride math, the pack cache (same key reuses the
zeroed buffer; overwritten view keeps padding zero), round-trip identity vs a
manual strided reference, and unpack reading back exactly the valid lanes.
Host-run: numpy only.
"""
import importlib.util
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("h13_surface", REPO / "tools/h13_surface.py")
hs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hs)

f16 = np.float16


def manual_pack(dense, port, alloc):
    """Independent strided write: what the surface layout should hold."""
    n, c, h, w = port["shape"]
    plane, row = port["strides"][1], port["strides"][2]
    buf = np.zeros(alloc // 2, dtype=f16)
    for ni in range(n):
        for ci in range(c):
            for hi in range(h):
                base = ni * c * plane // 2 + ci * plane // 2 + hi * row // 2
                buf[base:base + w] = dense[ni, ci, hi]
    return buf.tobytes()


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)
            print("FAIL", name)
        else:
            print("ok  ", name)

    port = {"shape": (1, 2, 3, 4), "strides": [0, 0x40, 0x10, 2]}
    # plane stride must hold a full row: c*plane >= h*row + w*2 -> 2*64 >= 3*16+8
    dense = np.arange(24, dtype=f16).reshape(port["shape"]) / 10
    view = hs.surface_view(np.zeros(0x200 // 2, dtype=f16), port)
    check("view shape", view.shape == port["shape"])
    check("view strides", view.strides == (2 * 0x40, 0x40, 0x10, 2))
    buf = np.zeros(0x200 // 2, dtype=f16)
    view2 = hs.surface_view(buf, port)
    view2[0, 1, 2, 0] = 7
    check("view offset", buf.tobytes()[0x40 + 2 * 0x10:0x40 + 2 * 0x10 + 2]
          == np.float16(7).tobytes())

    alloc = 0x400
    raw = hs.pack(dense, port, alloc)
    check("pack returns alloc bytes", len(raw) == alloc)
    check("pack matches manual strided write", raw == manual_pack(dense, port, alloc))
    check("pack padding stays zero", raw[0x200:] == bytes(alloc - 0x200))
    back = hs.unpack(raw, port)
    check("unpack round-trips dense", np.array_equal(back, dense))
    check("unpack returns a copy", back.flags.writeable and back.flags.owndata)
    check("unpack dtype", back.dtype == f16)

    dense2 = np.ones(port["shape"], dtype=f16) * -3
    raw2 = hs.pack(dense2, port, alloc)
    check("cache reuse overwrites every lane", np.array_equal(hs.unpack(raw2, port), dense2))
    check("cached buffer padding still zero", raw2[0x200:] == bytes(alloc - 0x200))
    check("same key same buffer", hs.pack(dense, port, alloc)[:2] == raw[:2])

    port2 = {"shape": (2, 1, 2, 8), "strides": [0, 0x80, 0x20, 2]}
    d3 = (np.arange(32, dtype=f16).reshape(port2["shape"]) + 1) / 7
    raw3 = hs.pack(d3, port2, 0x800)
    check("second shape packs independently", np.array_equal(hs.unpack(raw3, port2), d3))
    check("distinct keys get distinct buffers", hs.unpack(raw, port)[0, 0, 0, 0] == dense[0, 0, 0, 0])
    check("two cache entries", len(hs._buffers) == 2)

    if fails:
        print(f"{len(fails)} FAILURES")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
