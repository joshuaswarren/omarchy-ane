#!/usr/bin/env python3
"""Host checks for tools/island_ref.py: the surface layout read/write
helpers and the pure reference computations (bmm, rms, select). All
ANEC headers, surfaces and islands are fabricated; nothing touches a
device, ane-run or a fixture dir."""

import struct
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import island_ref as ir


def desc(N, C, H, W, row_bytes=16, role="x"):
    return {"N": N, "C": C, "H": H, "W": W, "row_bytes": row_bytes,
            "role": role}


def test_read_anec_tiles(tmp_path):
    hdr = bytearray(0x1000)
    tiles = list(range(32))
    struct.pack_into("<32I", hdr, 0x28, *tiles)
    p = tmp_path / "prog.anec"
    p.write_bytes(hdr)
    assert ir.read_anec_tiles(str(p)) == tiles


def test_alloc_for_ch_alignment():
    # C*H*row_bytes rounds up to the 16 KiB tile
    assert ir.alloc_for_ch(desc(1, 1, 1, 1, 16)) == 0x4000
    assert ir.alloc_for_ch(desc(1, 2, 2, 1, 0x4000)) == 0x10000


def test_check_alloc_matches(tmp_path):
    hdr = bytearray(0x1000)
    struct.pack_into("<32I", hdr, 0x28, *([0] * 32))
    p = tmp_path / "prog.anec"
    island = {"channels": {5: desc(1, 1, 1, 1, 0x4000)}}
    # zero tiles -> layout-derived alloc 0x4000 cannot fit
    p.write_bytes(hdr)
    with pytest.raises(SystemExit):
        ir.check_alloc_matches(str(p), island)
    # one tile on ch5 covers it
    struct.pack_into("<I", hdr, 0x28 + 5 * 4, 1)
    p.write_bytes(hdr)
    ir.check_alloc_matches(str(p), island)  # no exit


def test_fp16_surface_roundtrip(tmp_path):
    d = desc(1, 2, 2, 3, row_bytes=16)  # 8 fp16 lanes per row, 3 valid
    p = tmp_path / "s.fp16"
    ir.write_fp16_surface(str(p), d, seed=7)
    assert p.stat().st_size == ir.alloc_for_ch(d)
    out = ir.read_fp16_surface(str(p), d)
    assert out.shape == (1, 2, 2, 3)
    # valid lanes carry the rng values; read back is exact (fp16 in/out)
    flat = np.fromfile(str(p), dtype=np.float16)
    base = (0 * 2 + 0) * 2 * 8  # row 0 of n0c0
    assert np.array_equal(flat[base:base + 3], out[0, 0, 0])


def test_bool_surface_roundtrip(tmp_path):
    d = desc(1, 1, 3, 4, row_bytes=8)
    p = tmp_path / "s.b"
    ir.write_bool_surface(str(p), d, seed=3)
    out = ir.read_bool_surface(str(p), d)
    assert out.shape == (1, 1, 3, 4)
    assert set(np.unique(out)) <= {0, 1}


def bmm_island():
    return {"channels": {
        4: desc(1, 1, 2, 3),          # out [1,1,M=2,N=3]
        5: desc(1, 1, 2, 3),          # w   [1,1,K=2,N=3]
        6: desc(1, 1, 2, 2),          # x   [1,1,M=2,K=2]
    }}


def test_bmm_reference(tmp_path):
    island = bmm_island()
    w_path, x_path, o_path = (tmp_path / n for n in ("w", "x", "o"))
    ir.write_fp16_surface(str(w_path), island["channels"][5], seed=1)
    ir.write_fp16_surface(str(x_path), island["channels"][6], seed=2)
    _, out = ir.bmm_reference(island, str(w_path), str(x_path), str(o_path))
    w = ir.read_fp16_surface(str(w_path), island["channels"][5]).astype(np.float64)
    x = ir.read_fp16_surface(str(x_path), island["channels"][6]).astype(np.float64)
    want = np.einsum("bcmk,bckn->bcmn", x, w)
    assert np.allclose(out, want, atol=1e-3)
    # the file holds valid lanes in the surface layout
    back = ir.read_fp16_surface(str(o_path), island["channels"][4])
    assert np.allclose(back, out, atol=1e-3)


def test_rms_reference(tmp_path):
    C = 4
    island = {"channels": {
        4: desc(1, C, 1, 4),
        5: desc(1, C, 1, 4),
    }}
    x_path, o_path = tmp_path / "x", tmp_path / "o"
    ir.write_fp16_surface(str(x_path), island["channels"][5], seed=5)
    # gamma file: fp16 lanes 32..32+C (per the baked layout the reader skips)
    g_path = tmp_path / "g"
    np.arange(0.5, 0.5 + 64, dtype=np.float16).tofile(str(g_path))
    arr, x, gamma, rscaled = ir.rms_reference(island, str(x_path), str(g_path), str(o_path))
    x64 = ir.read_fp16_surface(str(x_path), island["channels"][5]).astype(np.float64).reshape(-1)[:C]
    g64 = np.arange(0.5, 0.5 + 64)[32:32 + C].astype(np.float64)
    eps = 2 ** -17
    want = x64 * g64 / np.sqrt(np.mean(x64 ** 2) + eps * np.max(np.abs(x64)) ** 2)
    assert np.allclose(x, x64)
    assert np.allclose(arr[:C].astype(np.float64), want, rtol=1e-2, atol=1e-3)


def test_select_reference_runtime(tmp_path):
    island = {"channels": {
        4: desc(1, 1, 2, 2),
        5: desc(1, 1, 2, 2, role="a"),
        6: desc(1, 1, 2, 2, role="b"),
        7: desc(1, 1, 2, 2, role="cond"),
    }}
    files = {}
    for ch, name in ((5, "a"), (6, "b"), (7, "cond")):
        p = tmp_path / name
        files[ch] = str(p)
        if ch == 7:
            ir.write_bool_surface(str(p), island["channels"][ch], seed=9)
        else:
            ir.write_fp16_surface(str(p), island["channels"][ch], seed=ch)
    o_path = tmp_path / "o"
    ir.select_reference(island, files, str(o_path))
    a = ir.read_fp16_surface(files[5], island["channels"][5])
    b = ir.read_fp16_surface(files[6], island["channels"][6])
    cond = ir.read_bool_surface(files[7], island["channels"][7]).astype(bool)
    want = np.where(cond, a, b)
    back = ir.read_fp16_surface(str(o_path), island["channels"][4])
    assert np.array_equal(back, want.astype(np.float16))


def test_select_reference_constfill(tmp_path):
    # no "a" channel: a_fill_value substitutes a constant plane
    island = {"channels": {
        4: desc(1, 1, 2, 2),
        6: desc(1, 1, 2, 2, role="b"),
        7: desc(1, 1, 2, 2, role="cond"),
    }, "a_fill_value": 4.0}
    files = {}
    for ch, name in ((6, "b"), (7, "cond")):
        p = tmp_path / name
        files[ch] = str(p)
        (ir.write_bool_surface if ch == 7 else ir.write_fp16_surface)(
            str(p), island["channels"][ch], seed=ch)
    o_path = tmp_path / "o"
    ir.select_reference(island, files, str(o_path))
    b = ir.read_fp16_surface(files[6], island["channels"][6])
    cond = ir.read_bool_surface(files[7], island["channels"][7]).astype(bool)
    want = np.where(cond, np.float16(4.0), b)
    back = ir.read_fp16_surface(str(o_path), island["channels"][4])
    assert np.array_equal(back, want.astype(np.float16))


def test_in_arg_order():
    island = {"channels": {4: desc(1, 1, 1, 1), 5: desc(1, 1, 1, 1),
                           6: desc(1, 1, 1, 1), 7: desc(1, 1, 1, 1)}}
    # ch 4 (output) never maps to an input slot; ascending channel order
    assert ir.in_arg_order(island) == [(0, 5), (1, 6), (2, 7)]


# --- vectorized row packing parity ---------------------------------------------

def _scalar_pack(rows2d, alloc_elems, width, dtype):
    """The per-row loop the vectorized _pack_rows replaced, verbatim."""
    buf = np.zeros(alloc_elems, dtype=dtype)
    idx = 0
    for r in range(rows2d.shape[0]):
        base = r * width
        buf[base:base + rows2d.shape[1]] = rows2d[r]
        idx += rows2d.shape[1]
    return buf


def _scalar_unpack(flat, n_rows, width, W):
    out = np.zeros((n_rows, W), dtype=flat.dtype)
    for r in range(n_rows):
        out[r] = flat[r * width:r * width + W]
    return out


def test_pack_rows_is_byte_identical_to_the_scalar_loop():
    for (n_rows, W, width) in ((1, 5, 8), (3000, 128, 128), (17, 3, 96)):
        src = np.arange(n_rows * W, dtype=np.float16).reshape(n_rows, W)
        alloc = n_rows * width + 512  # alloc tail past the rows stays zero
        vec = ir._pack_rows(src, alloc, width, np.float16)
        ref = _scalar_pack(src, alloc, width, np.float16)
        assert np.array_equal(vec.view(np.uint8), ref.view(np.uint8))
        assert np.array_equal(ir._unpack_rows(vec, n_rows, width, W), src)


def test_pack_rows_bool_and_odd_widths_are_byte_identical():
    rng = np.random.default_rng(5)
    for (n_rows, W, width) in ((64, 375, 384), (7, 1, 16)):
        src = rng.integers(0, 2, n_rows * W).astype(np.uint8).reshape(n_rows, W)
        vec = ir._pack_rows(src, n_rows * width + 64, width, np.uint8)
        ref = _scalar_pack(src, n_rows * width + 64, width, np.uint8)
        assert np.array_equal(vec, ref)


def test_write_fp16_surface_file_bytes_match_the_scalar_layout(tmp_path):
    for n, c, h, w, rb in ((1, 2, 3, 5, 16), (1, 8, 375, 128, 256), (2, 1, 4, 7, 32)):
        d = desc(n, c, h, w, row_bytes=rb)
        p = tmp_path / f"surf-{n}-{c}-{h}-{w}-{rb}"
        ir.write_fp16_surface(str(p), d, seed=11)
        flat = np.fromfile(p, dtype=np.float16)
        # Scalar reference: rng content drawn identically, packed row by row.
        rng = np.random.default_rng(11)
        content = rng.uniform(-1.0, 1.0, n * c * h * w).astype(np.float16)
        want = _scalar_pack(content.reshape(n * c * h, w),
                            ir.alloc_for_ch(d) // 2, rb // 2, np.float16)
        assert np.array_equal(flat, want)
        assert np.array_equal(ir.read_fp16_surface(str(p), d),
                              content.reshape(n, c, h, w))


def test_pad_lanes_are_zero_matches_the_scalar_scan(tmp_path):
    d = dict(desc(1, 2, 3, 5, row_bytes=16), dtype="fp16")
    p = tmp_path / "x.surf"
    ir.write_fp16_surface(str(p), d, seed=1)
    flat = np.fromfile(p, dtype=np.float16)

    def scalar(d, flat):
        N, C, H, W = d["N"], d["C"], d["H"], d["W"]
        width = d["row_bytes"] // 2 if d["dtype"] == "fp16" else d["row_bytes"]
        for n in range(N):
            for c in range(C):
                for h in range(H):
                    base = ((n * C + c) * H + h) * width
                    pads = flat[base + W:base + width]
                    if pads.size and (pads != 0).any():
                        return False
        return True

    assert ir.pad_lanes_are_zero(flat, d) == scalar(d, flat)
    dirty = flat.copy()
    dirty[5] = np.float16(0.25)
    assert not ir.pad_lanes_are_zero(dirty, d) and not scalar(d, dirty)
    # A file short of the row span: the tail rows have no pads either way.
    short = flat[:20]  # 2.5 of the 6 rows' lanes
    assert ir.pad_lanes_are_zero(short, d) == scalar(d, short)
