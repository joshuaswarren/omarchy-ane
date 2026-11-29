#!/usr/bin/env python3
"""Self-test for tools/island_ref.py pure functions (no device, no ane-run).

Covers the ANEC tiles[] reader, the allocation agreement check (pass and
fail paths), fp16/bool surface write+read round-trips through the padded
row layout, and the three numpy references (bmm einsum, rms with eps/max_abs
scaling and gamma file offset, select runtime + constfill) against
independent recomputation on mini island descriptors.
"""
import importlib.util
import struct
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("island_ref", REPO / "tools/island_ref.py")
ir = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ir)

f16 = np.float16

BMM = {"kind": "bmm", "channels": {
    5: dict(role="w", dtype="fp16", N=1, C=2, H=3, W=4, row_bytes=16),
    6: dict(role="x", dtype="fp16", N=1, C=2, H=5, W=3, row_bytes=8),
    4: dict(role="out", dtype="fp16", N=1, C=2, H=5, W=4, row_bytes=16),
}}
RMS = {"kind": "rms", "channels": {
    5: dict(role="x", dtype="fp16", N=1, C=6, H=1, W=1, row_bytes=2),
    4: dict(role="out", dtype="fp16", N=1, C=6, H=1, W=1, row_bytes=2),
}}
SEL_RT = {"kind": "select", "channels": {
    5: dict(role="b", dtype="fp16", N=1, C=2, H=2, W=3, row_bytes=8),
    6: dict(role="a", dtype="fp16", N=1, C=2, H=2, W=3, row_bytes=8),
    7: dict(role="cond", dtype="bool", N=1, C=2, H=2, W=3, row_bytes=4),
    4: dict(role="out", dtype="fp16", N=1, C=2, H=2, W=3, row_bytes=8),
}}
SEL_FILL = {"kind": "select", "a_fill_value": -np.inf, "channels": {
    5: dict(role="b", dtype="fp16", N=1, C=2, H=2, W=3, row_bytes=8),
    6: dict(role="cond", dtype="bool", N=1, C=2, H=2, W=3, row_bytes=4),
    4: dict(role="out", dtype="fp16", N=1, C=2, H=2, W=3, row_bytes=8),
}}


def surface_ref(path, desc, dtype):
    """Independent layout read: base = ((n*C+c)*H+h) * row_units, W lanes."""
    N, C, H, W = desc["N"], desc["C"], desc["H"], desc["W"]
    flat = np.fromfile(path, dtype=dtype)
    out = np.zeros((N, C, H, W), dtype=dtype)
    step = desc["row_bytes"] // (2 if dtype == f16 else 1)
    for n in range(N):
        for c in range(C):
            for h in range(H):
                out[n, c, h] = flat[((n * C + c) * H + h) * step : ((n * C + c) * H + h) * step + W]
    return out


def write_anec(path, tiles):
    hdr = bytearray(0x1000)
    struct.pack_into("<32I", hdr, 0x28, *tiles)
    Path(path).write_bytes(bytes(hdr))


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)
            print("FAIL", name)
        else:
            print("ok  ", name)

    with tempfile.TemporaryDirectory() as tmp:
        # tiles[] reader + alloc agreement
        tiles = [0] * 32
        d = BMM["channels"][6]
        alloc = ir.alloc_for_ch(d)
        check("alloc_for_ch rounds to 16K", alloc == (d["C"] * d["H"] * d["row_bytes"] + 0x3FFF) & ~0x3FFF)
        for ch, desc in BMM["channels"].items():
            tiles[ch] = (ir.alloc_for_ch(desc) + 0x3FFF) // 0x4000
        p = Path(tmp, "good.anec"); write_anec(p, tiles)
        ir.check_alloc_matches(str(p), BMM)  # must not raise
        check("sufficient tiles pass", True)
        tiles[6] -= 1
        p2 = Path(tmp, "short.anec"); write_anec(p2, tiles)
        try:
            ir.check_alloc_matches(str(p2), BMM)
            check("insufficient tiles fail", False)
        except SystemExit:
            check("insufficient tiles fail", True)

        # fp16 surface round-trip + padding
        xf = Path(tmp, "x.surf")
        ir.write_fp16_surface(str(xf), d, seed=7)
        got = ir.read_fp16_surface(str(xf), d)
        ref = surface_ref(xf, d, f16)
        check("fp16 write/read round-trip", np.array_equal(got, ref))
        check("fp16 rows zero-padded", np.fromfile(xf, dtype=f16).size == alloc // 2)
        flat = np.fromfile(xf, dtype=f16)
        check("fp16 pad lanes zero", flat[3] == 0)  # row_bytes//2=4 lanes, W=3 valid
        # bool surface round-trip
        bd = SEL_RT["channels"][7]
        bf = Path(tmp, "cond.surf")
        ir.write_bool_surface(str(bf), bd, seed=3)
        gb = ir.read_bool_surface(str(bf), bd)
        check("bool write/read round-trip", np.array_equal(gb, surface_ref(bf, bd, np.uint8)))
        check("bool values are 0/1", set(np.unique(gb)) <= {0, 1})

        # bmm reference vs independent einsum
        wf, xf2, of = Path(tmp, "w.surf"), Path(tmp, "x2.surf"), Path(tmp, "o.surf")
        ir.write_fp16_surface(str(wf), BMM["channels"][5], seed=11)
        ir.write_fp16_surface(str(xf2), BMM["channels"][6], seed=13)
        _, out = ir.bmm_reference(BMM, str(wf), str(xf2), str(of))
        w = surface_ref(wf, BMM["channels"][5], f16).astype(np.float64)
        x = surface_ref(xf2, BMM["channels"][6], f16).astype(np.float64)
        want = np.einsum("bcmk,bckn->bcmn", x, w)
        check("bmm matches einsum", np.allclose(out, want, atol=1e-3))
        check("bmm out file has out alloc bytes", of.stat().st_size == ir.alloc_for_ch(BMM["channels"][4]))

        # rms reference vs manual formula
        xd = RMS["channels"][5]
        xr, gr, orr = Path(tmp, "rx.surf"), Path(tmp, "g.bin"), Path(tmp, "ro.surf")
        ir.write_fp16_surface(str(xr), xd, seed=17)
        gamma = np.zeros(32 + 6, dtype=f16); gamma[32:] = np.linspace(0.5, 1.5, 6)
        gamma.tofile(gr)
        _, xv, gv, rscaled = ir.rms_reference(RMS, str(xr), str(gr), str(orr))
        xin = surface_ref(xr, xd, f16).astype(np.float64).reshape(-1)[:6]
        mean_sq = np.sum(xin * xin) / 6
        want_r = np.sqrt(mean_sq + 2 ** -17 * np.max(np.abs(xin)) ** 2)
        check("rms scale formula", abs(rscaled - want_r) < 1e-9)
        check("rms out = x*gamma/rscaled", np.allclose(
            surface_ref(orr, RMS["channels"][4], f16).reshape(-1)[:6],
            (xin * gv / rscaled).astype(f16).astype(np.float64), atol=1e-3))

        # select runtime: cond ? a : b
        af, bf2, cf, sf = Path(tmp, "a.surf"), Path(tmp, "b.surf"), Path(tmp, "c.surf"), Path(tmp, "s.surf")
        ir.write_fp16_surface(str(af), SEL_RT["channels"][6], seed=19)
        ir.write_fp16_surface(str(bf2), SEL_RT["channels"][5], seed=23)
        ir.write_bool_surface(str(cf), SEL_RT["channels"][7], seed=29)
        ir.select_reference(SEL_RT, {6: str(af), 5: str(bf2), 7: str(cf)}, str(sf))
        a = surface_ref(af, SEL_RT["channels"][6], f16)
        b = surface_ref(bf2, SEL_RT["channels"][5], f16)
        c = surface_ref(cf, SEL_RT["channels"][7], np.uint8).astype(bool)
        check("select runtime = cond?a:b", np.array_equal(
            surface_ref(sf, SEL_RT["channels"][4], f16), np.where(c, a, b)))

        # select constfill: a is a constant, only b + cond in files
        bf3, cf3, sf3 = Path(tmp, "b3.surf"), Path(tmp, "c3.surf"), Path(tmp, "s3.surf")
        ir.write_fp16_surface(str(bf3), SEL_FILL["channels"][5], seed=31)
        ir.write_bool_surface(str(cf3), SEL_FILL["channels"][6], seed=37)
        ir.select_reference(SEL_FILL, {5: str(bf3), 6: str(cf3)}, str(sf3))
        b3 = surface_ref(bf3, SEL_FILL["channels"][5], f16)
        c3 = surface_ref(cf3, SEL_FILL["channels"][6], np.uint8).astype(bool)
        check("select constfill = cond?-inf:b", np.array_equal(
            surface_ref(sf3, SEL_FILL["channels"][4], f16), np.where(c3, -np.inf, b3)))

    if fails:
        print(f"{len(fails)} FAILURES")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
