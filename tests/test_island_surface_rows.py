#!/usr/bin/env python3
"""Host checks for the vectorized strided-surface rows: island_probes,
island_real.pack_surface and island_golden's reference unpacks now go
through island_ref._pack_rows/_unpack_rows instead of per-(n,c,h) Python
slice loops. Every check pins the retired loop's output verbatim."""

import sys
import tempfile
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import island_golden as ig
import island_probes as ip
import island_real as ilr


def ref_pack(d, logical, dtype):
    """The retired per-(n,c,h) row loop, verbatim."""
    N, C, H, W = d["N"], d["C"], d["H"], d["W"]
    row_elems = d["row_bytes"] // (2 if dtype == np.float16 else 1)
    arr = np.zeros(ip.alloc(d) // (2 if dtype == np.float16 else 1), dtype=dtype)
    lg = np.asarray(logical, dtype=dtype).reshape(N, C, H, W)
    for n in range(N):
        for c in range(C):
            base = (n * C + c) * H * row_elems
            for h in range(H):
                arr[base + h * row_elems:base + h * row_elems + W] = lg[n, c, h]
    return arr


def ref_unpack(d, flat, dtype):
    N, C, H, W = d["N"], d["C"], d["H"], d["W"]
    row_elems = d["row_bytes"] // (2 if dtype == np.float16 else 1)
    out = np.zeros((N, C, H, W), dtype=dtype)
    for n in range(N):
        for c in range(C):
            base = (n * C + c) * H * row_elems
            for h in range(H):
                out[n, c, h] = flat[base + h * row_elems:base + h * row_elems + W]
    return out


def ref_pad_count(d, flat):
    row_elems = d["row_bytes"] // 2
    rows = d["N"] * d["C"] * d["H"]
    pad_nonzero = sum(
        int((flat[row * row_elems + d["W"]:(row + 1) * row_elems] != 0).sum())
        for row in range(rows)
    )
    pad_nonzero += int((flat[rows * row_elems:] != 0).sum())
    return pad_nonzero


def ref_device_full(dev_flat, cd):
    N, C, H, W = cd["N"], cd["C"], cd["H"], cd["W"]
    rb = cd["row_bytes"]
    out = np.zeros((N, C, H, W), dtype=np.float64)
    for n in range(N):
        for c in range(C):
            for h in range(H):
                base = ((n * C + c) * H + h) * (rb // 2)
                out[n, c, h] = dev_flat[base:base + W].astype(np.float64)
    return out


DESCS = [
    dict(N=1, C=8, H=375, W=128, row_bytes=256),   # deep island surface
    dict(N=1, C=8, H=375, W=375, row_bytes=768),   # wide lanes + pad
    dict(N=1, C=4, H=64, W=96, row_bytes=256),     # multi-channel
    dict(N=1, C=2048, H=1, W=1, row_bytes=64),     # rms channel shape
    dict(N=1, C=1, H=1, W=4, row_bytes=16),        # minimal
]


@pytest.mark.parametrize("d", DESCS)
def test_pack_unpack_fp16_parity(d, tmp_path):
    rng = np.random.default_rng(3)
    logical = rng.uniform(-1, 1, (d["N"], d["C"], d["H"], d["W"])).astype(np.float16)
    packed = ip.pack_fp16(d, logical)
    want = ref_pack(d, logical, np.float16)
    assert packed.dtype == want.dtype
    assert np.array_equal(packed.view(np.uint8), want.view(np.uint8))
    p = tmp_path / "s.f16"
    packed.tofile(p)
    out, flat = ip.unpack_fp16(d, p)
    assert np.array_equal(out, logical)
    assert np.array_equal(out, ref_unpack(d, flat, np.float16))


@pytest.mark.parametrize("d", DESCS)
def test_pack_unpack_bool_parity(d, tmp_path):
    rng = np.random.default_rng(5)
    logical = (rng.random((d["N"], d["C"], d["H"], d["W"])) < 0.7).astype(np.uint8)
    packed = ip.pack_bool(d, logical)
    assert np.array_equal(packed, ref_pack(d, logical, np.uint8))
    p = tmp_path / "s.u8"
    packed.tofile(p)
    out = ip.unpack_bool(d, p)
    assert np.array_equal(out, logical)


def test_compare_pad_scan_parity():
    d = dict(N=1, C=4, H=8, W=6, row_bytes=32)  # 16 elems/row, 6 valid
    rng = np.random.default_rng(11)
    rows, re = d["N"] * d["C"] * d["H"], d["row_bytes"] // 2
    logical = rng.uniform(-1, 1, (d["N"], d["C"], d["H"], d["W"])).astype(np.float16)
    bits = logical.view(np.uint16).reshape(-1)
    # clean packed flat + a tail
    flat = ip.pack_fp16(d, logical)
    assert ip.compare_fp16_surface(d, logical, flat, bits) == \
        (int((bits == bits).sum()), ref_pad_count(d, flat))
    # dirty pads: flip pad lanes of rows 1 and 3, plus a nonzero tail
    dirty = flat.copy()
    dirty[1 * re + d["W"]:2 * re] = 1
    dirty[3 * re + d["W"] + 2] = 3
    got = ip.compare_fp16_surface(d, logical, dirty, bits)
    assert got[1] == ref_pad_count(d, dirty) == (re - d["W"]) + 1
    # truncated flat: the old loop counted only the pad bytes present
    for cut in (0, re + d["W"] + 3, 2 * re + 1, rows * re - 1):
        part = dirty[:cut]
        assert ip.compare_fp16_surface(d, logical, part, bits)[1] == \
            ref_pad_count(d, part)


@pytest.mark.parametrize("d", DESCS[:3])
def test_island_real_pack_surface_parity(d, tmp_path):
    rng = np.random.default_rng(9)
    shape = (d["N"], d["C"], d["H"], d["W"])
    for dtype, name in ((np.float16, "fp16"), (np.uint8, "bool")):
        desc = dict(d, dtype=name)
        if name == "bool":
            arr = rng.integers(0, 2, size=shape, dtype=dtype)
        else:
            arr = rng.uniform(-1, 1, shape).astype(dtype)
        p = tmp_path / f"s-{name}.bin"
        ilr.pack_surface(p, arr, desc)
        want = ref_pack(desc, arr, dtype)
        np.testing.assert_array_equal(np.fromfile(p, dtype=np.uint8), want.view(np.uint8))


def test_island_real_pack_surface_casts_like_the_loop(tmp_path):
    # setitem-cast semantics survive: a float64 logical packs to fp16 surface bytes
    d = dict(N=1, C=2, H=3, W=4, row_bytes=16, dtype="fp16")
    arr = np.arange(24, dtype=np.float64).reshape(1, 2, 3, 4) * 0.5
    p = tmp_path / "s.bin"
    ilr.pack_surface(p, arr, d)
    assert np.fromfile(p, dtype=np.float16).tobytes() == \
        ref_pack(d, arr, np.float16).tobytes()


@pytest.mark.parametrize("d", DESCS[:3])
def test_golden_device_full_array_parity(d):
    rng = np.random.default_rng(13)
    flat = rng.uniform(-1, 1, d["N"] * d["C"] * d["H"] *
                       d["row_bytes"] // 2).astype(np.float16)
    cd = dict(d, dtype="fp16")
    assert np.array_equal(ig.device_full_array(flat, cd), ref_device_full(flat, cd))


def test_golden_synth_surface_parity():
    for dtype, recipe in (("fp16", "post_ln"), ("fp16", "post_softmax"),
                          ("bool", "mask_broadcast")):
        for d in DESCS[:3]:
            desc = dict(d, dtype=dtype)
            got = ig.synth_surface(desc, recipe, "x", 42)
            # same seed drives the same rng draws; only the packing changed
            want = ref_synth_surface(desc, recipe, 42)
            assert np.array_equal(got.view(np.uint8), want.view(np.uint8))


def ref_synth_surface(desc, recipe, seed):
    """synth_surface's recipes verbatim with the retired pack loop."""
    rng = np.random.default_rng(seed)
    N, C, H, W = desc["N"], desc["C"], desc["H"], desc["W"]
    row_bytes = desc["row_bytes"]
    if desc["dtype"] == "fp16":
        if recipe == "post_ln":
            raw = rng.standard_normal((N, C, H, W)).astype(np.float16) * np.float16(0.5)
            raw = np.clip(raw.astype(np.float32), -3.0, 3.0).astype(np.float16)
        elif recipe == "post_softmax":
            logits = rng.standard_normal((N, C, H, W)).astype(np.float32) * 1.5
            logits -= logits.max(axis=-1, keepdims=True)
            exp = np.exp(logits)
            probs = exp / exp.sum(axis=-1, keepdims=True)
            raw = probs.astype(np.float16)
        return ref_pack(desc, raw, np.float16)
    mask = rng.random((N, C, H, W)) < 0.95
    return ref_pack(desc, mask.astype(np.uint8), np.uint8)


def test_fuzz_random_descriptors():
    rng = np.random.default_rng(2026)
    for _ in range(60):
        d = dict(N=1,  # N>1 is not a real surface (alloc ignores N)
             C=int(rng.integers(1, 9)),
                 H=int(rng.integers(1, 40)), W=int(rng.integers(1, 50)),
                 row_bytes=int(rng.integers(1, 9)) * 32)
        d["row_bytes"] = max(d["row_bytes"], 2 * d["W"])
        dtype = rng.choice([np.float16, np.uint8])
        logical = (rng.random((d["N"], d["C"], d["H"], d["W"])) * 4 - 2).astype(dtype)
        desc = dict(d, dtype="fp16" if dtype == np.float16 else "bool")
        if dtype == np.float16:
            got = ip.pack_fp16(desc, logical)
        else:
            got = ip.pack_bool(desc, logical)
        assert np.array_equal(got.view(np.uint8),
                              ref_pack(desc, logical, dtype).view(np.uint8))


def test_n_gt_1_crash_parity():
    """alloc() sizes C*H*row_bytes and ignores N -- descriptors are all
    N=1, so N>1 overruns the buffer. The retired loop raised ValueError
    on the out-of-bounds slice assign; the vectorized path must raise
    the same failure class."""
    d = dict(N=2, C=4, H=64, W=96, row_bytes=256)
    logical = np.zeros((d["N"], d["C"], d["H"], d["W"]), dtype=np.float16)
    for fn in (ip.pack_fp16, ref_pack):
        try:
            fn(d, logical, np.float16) if fn is ref_pack else fn(d, logical)
        except ValueError:
            pass
        else:
            raise AssertionError(f"{fn.__name__} accepted an N=2 surface")
