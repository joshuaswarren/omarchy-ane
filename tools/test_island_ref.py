#!/usr/bin/env python3
"""Self-test for tools/island_ref.py — surface layout + references.

alloc math, fp16/bool surface write->read round-trips through the
row-stride-padded layout, bmm/rms/select reference computations on
tiny synthetic islands, read_anec_tiles header parse, and
check_alloc_matches/in_arg_order. Host-run (numpy only).
"""
import importlib.util
import struct
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "island_ref", REPO / "tools/island_ref.py")
ir = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ir)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    # alloc: C*H*row_bytes rounded up to 16K tiles
    d = dict(N=1, C=2, H=3, W=4, row_bytes=16, plane_bytes=96)
    check("alloc", ir.alloc_for_ch(d) == 0x4000)
    check("alloc big", ir.alloc_for_ch(dict(d, C=8, H=375, row_bytes=768)) ==
          ((8 * 375 * 768 + 0x3FFF) & ~0x3FFF))

    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)

        # fp16 surface round-trip with row padding (row_bytes > W*2)
        desc = dict(N=1, C=2, H=3, W=4, row_bytes=16, plane_bytes=48)
        ir.write_fp16_surface(t / "x.surf", desc, 7)
        arr = ir.read_fp16_surface(t / "x.surf", desc)
        check("fp16 shape", arr.shape == (1, 2, 3, 4))
        rng = np.random.default_rng(7)
        want = rng.uniform(-1.0, 1.0, 1 * 2 * 3 * 4).astype(np.float16)
        check("fp16 values", np.array_equal(
            arr.reshape(-1), want.reshape(-1)))
        check("fp16 file size",
              (t / "x.surf").stat().st_size == ir.alloc_for_ch(desc))

        # bool surface round-trip
        ir.write_bool_surface(t / "c.surf", desc, 3)
        barr = ir.read_bool_surface(t / "c.surf", desc)
        rng = np.random.default_rng(3)
        bwant = np.concatenate(
            [rng.integers(0, 2, 4).astype(np.uint8)
             for _ in range(1 * 2 * 3)])
        check("bool values", np.array_equal(barr.reshape(-1), bwant))

        # bmm_reference on a tiny island: x[B,M,K] @ w[B,K,N]
        isl = {"kind": "bmm", "channels": {
            5: dict(role="w", N=1, C=1, H=2, W=3, row_bytes=8),   # w [K=2,N=3]
            6: dict(role="x", N=1, C=1, H=2, W=2, row_bytes=8),   # x [M=2,K=2]
            4: dict(role="out", N=1, C=1, H=2, W=3, row_bytes=8)}}
        for ch in (5, 6):
            ir.write_fp16_surface(t / f"ch{ch}", isl["channels"][ch], ch)
        w = ir.read_fp16_surface(t / "ch5", isl["channels"][5]).astype(np.float64)
        x = ir.read_fp16_surface(t / "ch6", isl["channels"][6]).astype(np.float64)
        ir.bmm_reference(isl, t / "ch5", t / "ch6", t / "out")
        got = ir.read_fp16_surface(t / "out", isl["channels"][4]).astype(np.float64)
        want_out = np.einsum("bcmk,bckn->bcmn", x, w)
        check("bmm", np.allclose(got, want_out, atol=1e-3))

        # rms_reference with explicit gamma file
        isl_r = {"channels": {
            5: dict(role="x", N=1, C=4, H=1, W=4, row_bytes=8),
            4: dict(role="out", N=1, C=4, H=1, W=4, row_bytes=8)}}
        ir.write_fp16_surface(t / "rx", isl_r["channels"][5], 11)
        np.array([0.0] * 32 + [2.0] * 4, dtype=np.float16).tofile(t / "g")
        arr, xv, gv, rscaled = ir.rms_reference(
            isl_r, t / "rx", t / "g", t / "rout")
        x = ir.read_fp16_surface(t / "rx", isl_r["channels"][5]) \
            .astype(np.float64).reshape(-1)[:4]
        gamma = np.array([2.0] * 4)
        ms = np.sum(x * x) / 4
        want_r = np.sqrt(ms + 2 ** -17 * np.max(np.abs(x)) ** 2)
        check("rms scale", abs(rscaled - want_r) < 1e-9)
        check("rms out", np.allclose(arr[:4],
                                     (x * gamma / want_r).astype(np.float16),
                                     atol=1e-3))
        check("rms gamma read", np.allclose(gv, gamma))

        # select_reference: runtime cond + a fill_value arm
        isl_s = {"channels": {
            5: dict(role="b", N=1, C=1, H=1, W=4, row_bytes=8),
            6: dict(role="a", N=1, C=1, H=1, W=4, row_bytes=8),
            7: dict(role="cond", N=1, C=1, H=1, W=4, row_bytes=8),
            4: dict(role="out", N=1, C=1, H=1, W=4, row_bytes=8)}}
        ir.write_fp16_surface(t / "sa", isl_s["channels"][6], 5)
        ir.write_fp16_surface(t / "sb", isl_s["channels"][5], 6)
        ir.write_bool_surface(t / "sc", isl_s["channels"][7], 7)
        a = ir.read_fp16_surface(t / "sa", isl_s["channels"][6])
        b = ir.read_fp16_surface(t / "sb", isl_s["channels"][5])
        cond = ir.read_bool_surface(t / "sc", isl_s["channels"][7]).astype(bool)
        ir.select_reference(isl_s, {5: t / "sb", 6: t / "sa", 7: t / "sc"},
                            t / "sout")
        got = ir.read_fp16_surface(t / "sout", isl_s["channels"][4])
        check("select", np.array_equal(got, np.where(cond, a, b)))

        # constfill arm: cond absent -> cond_fill_value=0 -> returns b
        isl_cf = dict(isl_s, cond_fill_value=0)
        isl_cf["channels"] = {k: v for k, v in isl_s["channels"].items()
                              if k != 7}
        ir.select_reference(isl_cf, {5: t / "sb", 6: t / "sa"}, t / "sout2")
        got = ir.read_fp16_surface(t / "sout2", isl_s["channels"][4])
        check("select fill", np.array_equal(got, b))

        # read_anec_tiles + check_alloc_matches
        hdr = bytearray(0x1000)
        struct.pack_into("<32I", hdr, 0x28,
                         *([0] * 4 + [8] + [64] + [64] + [0] * 25))
        (t / "p.anec").write_bytes(bytes(hdr))
        tiles = ir.read_anec_tiles(t / "p.anec")
        check("tiles", tiles[4] == 8 and tiles[5] == 64)
        isl_t = {"channels": {5: dict(role="w", C=8, H=375, row_bytes=768)}}
        try:
            ir.check_alloc_matches(t / "p.anec", isl_t)
            fails.append("alloc under not refused")
        except SystemExit:
            pass
        struct.pack_into("<I", hdr, 0x28 + 5 * 4, 141)
        (t / "p.anec").write_bytes(bytes(hdr))
        try:
            ir.check_alloc_matches(t / "p.anec", isl_t)
        except SystemExit:
            fails.append("alloc fit refused")

        # rms_kernel_gamma from kernel.bin at 0x1080
        blob = bytearray(0x3000)
        blob[0x1080:0x1080 + 8] = np.array([1.0, 2.0, 3.0, 4.0],
                                          np.float16).tobytes()
        (t / "kernel.bin").write_bytes(bytes(blob))
        g = ir.rms_kernel_gamma(t / "p.anec", 4)
        check("kernel gamma", np.allclose(g, [1, 2, 3, 4]))

    # in_arg_order: non-4 channels in ascending id order, slots 0..n
    check("arg order", ir.in_arg_order(isl_s) ==
          [(0, 5), (1, 6), (2, 7)])

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
