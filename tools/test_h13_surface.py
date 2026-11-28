#!/usr/bin/env python3
"""Self-test for tools/h13_surface.py — strided fp16 pack/unpack.

surface_view strides, pack->unpack round-trip through a strided
surface with padding, buffer reuse across calls (padding stays
zero, stale bytes are not leaked), and unpack materializing a
dense copy. Host-run (numpy only).
"""
import importlib.util
import sys
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "h13_surface", REPO / "tools/h13_surface.py")
hs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hs)

f16 = np.float16


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    port = {"shape": (1, 4, 2, 3), "strides": [0, 64, 16, 2]}
    n, c, h, w = port["shape"]
    plane, row = port["strides"][1], port["strides"][2]
    alloc = c * plane  # one channel plane covers the whole surface

    # surface_view: element (0,i,j,k) sits at i*plane + j*row + k*2
    buf = np.zeros(alloc // 2, dtype=f16)
    view = hs.surface_view(buf, port)
    check("view shape", view.shape == (1, 4, 2, 3))
    check("view strides", view.strides == (c * plane, plane, row, 2))
    view[0, 2, 1, 0] = 7
    check("view offset", buf.tobytes()[2 * 64 + 16:2 * 64 + 18] ==
          np.float16(7).tobytes())

    # pack -> unpack round-trip
    dense = np.arange(n * c * h * w, dtype=f16).reshape(port["shape"])
    raw = hs.pack(dense, port, alloc)
    check("pack size", len(raw) == alloc)
    back = hs.unpack(raw, port)
    check("round trip", np.array_equal(back, dense))
    check("unpack dtype", back.dtype == f16)

    # padding stays zero (never written by pack)
    flat = np.frombuffer(raw, dtype=f16)
    used = {i * plane // 2 + j * row // 2 + k
            for i in range(c) for j in range(h) for k in range(w)}
    check("padding zero", all(
        flat[i] == 0 for i in range(len(flat)) if i not in used))

    # buffer reuse: a second pack overwrites every used element
    dense2 = dense + 100
    raw2 = hs.pack(dense2, port, alloc)
    check("reuse round trip", np.array_equal(hs.unpack(raw2, port),
                                             dense2))
    flat2 = np.frombuffer(raw2, dtype=f16)
    check("reuse padding zero", all(
        flat2[i] == 0 for i in range(len(flat2)) if i not in used))
    check("same buffer", raw2[:8] != raw[:8])  # contents changed

    # a different (shape/strides/alloc) key gets its own buffer
    port2 = {"shape": (1, 2, 1, 2), "strides": [0, 32, 8, 2]}
    hs.pack(np.ones((1, 2, 1, 2), dtype=f16), port2, 64)
    check("two cache entries", len(hs._buffers) == 2)

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
