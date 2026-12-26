#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Host-side packer/dequantizer for the ANEMLL Forge 0.2 Vector-3bit format
("vector 2x64 + pcs"), as exported by release_vq3pA for the Core AI targets.

Layout per weight matrix W of shape [Cout, Cin], Cout even:

    scales  fp16 (Cout,)        per-output-channel scale (pcs): fp16 row RMS of W,
                                zero rows get 1.0 exactly like the Forge fitter
    lut     fp16 (64, 2)        64 two-component centroids, fp16-exact values
    idx     uint8 (Cout/2, Cin) one 6-bit centroid index per consecutive pair of
                                output channels at each input index
                                (export stores the 6-bit value in a byte; the
                                packed 6-bit stream is pack6/unpack6 below)

Dequant contract (matches ANEMLL's encode()/rounders and the ANE's
constexpr_lut_to_dense with vector_axis along Cout):

    Wq[2*g + k, j] = lut[idx[g, j], k] * scales[2*g + k]     g<Cout/2, k<2

The codebook here is fitted by a deterministic Lloyd iteration over every pair
(seeded quantile init), not by Forge's sklearn fit - same format, deterministic
host reference. A pre-fitted Forge codebook can be supplied to `pack`.

CLI:

    vq3.py pack W.npy OUT                 -> OUT.vq3.npz (idx, lut, scales)
    vq3.py dequant OUT.vq3.npz Wq.npy     -> reconstructed fp16 matrix
    vq3.py report W.npy [OUT.vq3.npz]     -> SNR dB, bits/weight, byte accounting
"""

from __future__ import annotations

import argparse
import sys

import numpy as np

ENTRIES = 64          # 2**6: one 6-bit index per pair of output channels
VEC = 2               # two-component centroids, vectors along Cout
IDX_BITS = 6
DISTANCE_SCRATCH_BYTES = 1 << 20   # two distance slabs, combined


def _check_w(w: np.ndarray) -> np.ndarray:
    w = np.asarray(w)
    if w.ndim != 2 or w.shape[0] % VEC or w.shape[0] == 0 or w.shape[1] == 0:
        raise ValueError(f"expected a 2-d matrix with even Cout, got {w.shape}")
    if not np.isfinite(w.astype(np.float64)).all():
        raise ValueError("weight contains non-finite values")
    return w


def row_scales(w: np.ndarray) -> np.ndarray:
    """fp16 per-output-channel RMS, zero rows -> 1.0 (ANEMLL `s[s == 0] = 1`)."""
    w = np.asarray(w, dtype=np.float32)
    s = np.sqrt((w * w).mean(axis=1)).astype(np.float16).astype(np.float32)
    s[s == 0] = 1.0
    return s


def _nearest_pairs(x: np.ndarray, lut: np.ndarray) -> np.ndarray:
    """Exact two-lane argmin without a broadcast [pair, centroid, 2] tensor.

    Keep subtract, square, add and the first-index tie break in their original
    order. In Lloyd fitting the centroids promote to fp64 after the first
    update; keep that mixed-precision distance rather than narrowing to fp32.
    """
    labels = np.empty(len(x), dtype=np.intp)
    if not len(x):
        return labels
    dtype = np.result_type(x.dtype, lut.dtype)
    c0, c1 = np.ascontiguousarray(lut.T, dtype=dtype)
    row_bytes = 2 * len(lut) * dtype.itemsize
    step = min(len(x), max(1, DISTANCE_SCRATCH_BYTES // max(1, row_bytes)))
    first = np.empty((step, len(lut)), dtype=dtype)
    second = np.empty_like(first)
    for start in range(0, len(x), step):
        pairs = x[start:start + step]
        a, b = first[:len(pairs)], second[:len(pairs)]
        np.subtract(pairs[:, 0, None], c0, out=a)
        np.subtract(pairs[:, 1, None], c1, out=b)
        np.square(a, out=a)
        np.square(b, out=b)
        np.add(a, b, out=a)
        np.argmin(a, axis=1, out=labels[start:start + len(pairs)])
    return labels


def fit_codebook(pairs: np.ndarray, iters: int = 40, seed: int = 0,
                 fit_sample: int = 300_000) -> np.ndarray:
    """Deterministic Lloyd fit of 64 two-component centroids on pairs (N, 2).

    Fits on at most fit_sample seeded-drawn pairs (Forge's own fitter samples
    300k), initialized at evenly spaced quantiles of the pair distribution
    along its principal axis plus a seeded jitter, then Lloyd iterations.
    Returns fp32 values that are exactly representable in fp16 (the ANE
    stores fp16 LUT entries).
    """
    x = np.asarray(pairs, dtype=np.float32).reshape(-1, VEC)
    if not len(x):
        raise ValueError("no pairs to fit")
    rng = np.random.default_rng(seed)
    if len(x) > fit_sample:
        x = x[rng.choice(len(x), fit_sample, replace=False)]
    # Principal-axis quantile init: project onto the first right-singular vector.
    xc = x - x.mean(0)
    _, _, vt = np.linalg.svd(xc[: min(len(xc), 65536)], full_matrices=False)
    proj = (xc @ vt[0]) if len(vt) else xc[:, 0]
    q = np.quantile(proj, np.linspace(1.0 / (2 * ENTRIES), 1 - 1.0 / (2 * ENTRIES), ENTRIES))
    span = max(float(q[-1] - q[0]), 1e-6)
    c = np.stack([x[np.argmin(np.abs(proj - qq))] for qq in np.sort(q)])
    c = c + rng.uniform(-span * 1e-3, span * 1e-3, c.shape).astype(np.float32)
    prev_lab = None
    for _ in range(iters):
        lab = _nearest_pairs(x, c)
        num = np.zeros_like(c)
        if num.dtype == np.float64:
            # bincount's weight path accumulates in fp64 over the input in
            # index order -- the same sequence np.add.at ran, vectorized.
            num[:, 0] = np.bincount(lab, weights=x[:, 0], minlength=ENTRIES)
            num[:, 1] = np.bincount(lab, weights=x[:, 1], minlength=ENTRIES)
        else:
            np.add.at(num, lab, x)
        den = np.bincount(lab, minlength=ENTRIES).astype(np.float64)
        c = np.where(den[:, None] > 0, (num / np.maximum(den[:, None], 1e-30)), c)
        if prev_lab is not None and np.array_equal(lab, prev_lab):
            break  # a repeated fp64 assignment reproduces c; later iterations are no-ops
        # round 0's fp32 num is not round 1's fp64 num, so a label repeated
        # across that dtype transition does not prove convergence.
        prev_lab = lab if num.dtype == np.float64 else None
    return c.astype(np.float16).astype(np.float32)


def assign(pairs: np.ndarray, lut: np.ndarray) -> np.ndarray:
    """Nearest-centroid index per pair (memory-bounded chunks)."""
    x = np.asarray(pairs, dtype=np.float32).reshape(-1, VEC)
    lut = np.asarray(lut, dtype=np.float32).reshape(-1, VEC)
    return _nearest_pairs(x, lut).astype(np.uint8)


def pack(w: np.ndarray, lut: np.ndarray | None = None, iters: int = 40,
         seed: int = 0, fit_sample: int = 300_000) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """W [Cout, Cin] fp32/fp16 -> (idx uint8 [Cout/2, Cin], lut fp16 [64, 2],
    scales fp16 [Cout]) in the Forge 0.2 'vector 2x64 + pcs' layout."""
    w = _check_w(w).astype(np.float32)
    cout, cin = w.shape
    scales = row_scales(w)
    wn = w / scales[:, None]
    pairs = wn.reshape(cout // VEC, VEC, cin).transpose(0, 2, 1).reshape(-1, VEC)
    if lut is None:
        lut = fit_codebook(pairs, iters=iters, seed=seed, fit_sample=fit_sample)
    else:
        lut = np.asarray(lut, dtype=np.float16).astype(np.float32).reshape(-1, VEC)
        if lut.shape != (ENTRIES, VEC):
            raise ValueError(f"lut must be ({ENTRIES}, {VEC}), got {lut.shape}")
    idx = assign(pairs, lut).reshape(cout // VEC, cin)
    return idx, lut.astype(np.float16), scales.astype(np.float16)


def dequant(idx: np.ndarray, lut: np.ndarray, scales: np.ndarray) -> np.ndarray:
    """(idx, lut, scales) -> fp32 [Cout, Cin] per the contract in the docstring."""
    idx = np.asarray(idx, dtype=np.uint8)
    lut = np.asarray(lut, dtype=np.float16).astype(np.float32).reshape(-1, VEC)
    scales = np.asarray(scales, dtype=np.float16).astype(np.float32)
    if idx.ndim != 2 or (idx >= len(lut)).any():
        raise ValueError(f"bad idx {idx.shape} for a ({len(lut)}, {VEC}) lut")
    if scales.shape != (idx.shape[0] * VEC,):
        raise ValueError(f"scales must be ({idx.shape[0] * VEC},), got {scales.shape}")
    wn = lut[idx]                                   # (Cout/2, Cin, VEC)
    wn = wn.transpose(0, 2, 1).reshape(-1, idx.shape[1])
    return wn * scales[:, None]


def pack6(idx: np.ndarray) -> bytes:
    """6-bit index stream: groups of 4 indices -> 3 bytes, low bits first.

    Byte order is the little-endian serialization of the 24-bit group
    idx[0] | idx[1]<<6 | idx[2]<<12 | idx[3]<<18.
    """
    idx = np.asarray(idx, dtype=np.uint8).reshape(-1)
    if (idx >> IDX_BITS).any():
        raise ValueError("index >= 64 does not fit 6 bits")
    pad = (-len(idx)) % 4
    if pad:
        idx = np.concatenate([idx, np.zeros(pad, dtype=np.uint8)])
    g = idx.astype(np.uint32).reshape(-1, 4)
    w24 = g[:, 0] | (g[:, 1] << 6) | (g[:, 2] << 12) | (g[:, 3] << 18)
    out = np.empty((len(w24), 3), dtype=np.uint8)
    out[:, 0], out[:, 1], out[:, 2] = w24 & 0xFF, (w24 >> 8) & 0xFF, (w24 >> 16) & 0xFF
    return out.tobytes()


def unpack6(raw: bytes, n: int) -> np.ndarray:
    """Inverse of pack6; returns exactly n uint8 indices."""
    raw = np.frombuffer(raw, dtype=np.uint8)
    if len(raw) % 3:
        raise ValueError("6-bit stream length not a multiple of 3 bytes")
    w24 = (raw[0::3].astype(np.uint32) | (raw[1::3].astype(np.uint32) << 8)
           | (raw[2::3].astype(np.uint32) << 16))
    idx = np.stack([w24 & 63, (w24 >> 6) & 63, (w24 >> 12) & 63, (w24 >> 18) & 63], 1)
    idx = idx.reshape(-1)[:n]
    if len(idx) < n:
        raise ValueError("6-bit stream shorter than n indices")
    return idx.astype(np.uint8)


def snr(ref: np.ndarray, deq: np.ndarray) -> float:
    """Weight SNR in dB, the metric ANEMLL's LUT tables report."""
    ref = np.asarray(ref, dtype=np.float64)
    deq = np.asarray(deq, dtype=np.float64)
    num = (ref * ref).sum()
    den = ((ref - deq) ** 2).sum()
    if den == 0:
        return float("inf")
    return float(10 * np.log10(num / den))


def bits_per_weight(cout: int, cin: int) -> float:
    """Stored bytes -> effective bits/weight including lut + scales."""
    nbytes = cout // VEC * cin * IDX_BITS / 8 + ENTRIES * VEC * 2 + cout * 2
    return nbytes * 8 / (cout * cin)


def _cli(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["pack", "dequant", "report"])
    ap.add_argument("src")
    ap.add_argument("dst", nargs="?")
    ap.add_argument("--iters", type=int, default=64)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--pack6", action="store_true",
                    help="also write DST.idx6 (the packed 6-bit stream)")
    a = ap.parse_args(argv)
    if a.cmd == "pack":
        w = np.load(a.src)
        idx, lut, scales = pack(w, iters=a.iters, seed=a.seed)
        np.savez(a.dst + ".vq3", idx=idx, lut=lut, scales=scales)
        if a.pack6:
            np.save(a.dst + ".idx6", np.frombuffer(pack6(idx), dtype=np.uint8))
        print(f"packed {w.shape} -> {a.dst}.vq3.npz  snr={snr(w, dequant(idx, lut, scales)):.2f} dB"
              f"  {bits_per_weight(*w.shape):.2f} bits/weight")
    elif a.cmd == "dequant":
        z = np.load(a.src)
        np.save(a.dst, dequant(z["idx"], z["lut"], z["scales"]).astype(np.float16))
        print(f"wrote {a.dst}")
    else:
        w = np.load(a.src)
        if a.dst:
            z = np.load(a.dst)
            wq = dequant(z["idx"], z["lut"], z["scales"])
        else:
            idx, lut, scales = pack(w, iters=a.iters, seed=a.seed)
            wq = dequant(idx, lut, scales)
        print(f"shape={w.shape} snr={snr(w, wq):.2f} dB"
              f" bits/weight={bits_per_weight(*w.shape):.2f} (fp16=16)")
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
