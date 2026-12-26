#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""ABBA benchmark: vectorized strided-surface rows vs the retired per-row loops.

Arm A (base): the per-(n,c,h) Python slice loops verbatim from
origin/main -- pack_fp16/unpack_fp16/pack_bool/unpack_bool and
compare_fp16_surface in island_probes, and island_golden's
device_full_array.
Arm B (new): the worktree versions, which go through
island_ref._pack_rows/_unpack_rows -- one reshape + strided slice per
surface instead of one Python slice assignment per row.

The workload is one island-probe verification round on the real channel
shapes (8x375 rows of 128 lanes, 8x375 rows of 375 lanes, the 2048-row
rms channel, a bool mask): pack every input surface, unpack every
output, pad-check, build the fp64 full arrays. Everything runs
in-memory -- the tofile/fromfile bytes are identical for both arms, so
I/O is excluded from the timed region (island_surface_ab.py does the
same). unpack_fp16/unpack_bool are one np.fromfile plus the timed call,
so the bench times the strided work directly. Rounds run A B B A so
cache warmth and clock drift land on both sides evenly. Every round
asserts identical outputs -- a win that moves different bytes is not a
win.

Usage: island_surface_verify_ab.py [--rounds N]
"""
import argparse
import statistics
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import island_golden as ig
import island_probes as ip
import island_ref as ir

DEEP = dict(N=1, C=8, H=375, W=128, row_bytes=256, dtype="fp16")
WIDE = dict(N=1, C=8, H=375, W=375, row_bytes=768, dtype="fp16")
RMS = dict(N=1, C=2048, H=1, W=1, row_bytes=64, dtype="fp16")
MASK = dict(N=1, C=8, H=375, W=375, row_bytes=768, dtype="bool")


# --- the retired island_probes / island_golden code, verbatim ---------------
# The file-read lines of unpack_fp16/unpack_bool sit outside the timed
# region; each ref_unpack_* below is the loop body verbatim.

def ref_pack_fp16(d, logical):
    """logical [N,C,H,W] float -> surface bytes with row/plane strides."""
    N, C, H, W = d["N"], d["C"], d["H"], d["W"]
    row_elems = d["row_bytes"] // 2
    arr = np.zeros(ip.alloc(d) // 2, dtype=np.float16)
    lg = np.asarray(logical, dtype=np.float16).reshape(N, C, H, W)
    for n in range(N):
        for c in range(C):
            base = (n * C + c) * H * row_elems
            for h in range(H):
                arr[base + h * row_elems : base + h * row_elems + W] = lg[n, c, h]
    return arr


def ref_unpack_fp16_flat(d, flat):
    N, C, H, W = d["N"], d["C"], d["H"], d["W"]
    row_elems = d["row_bytes"] // 2
    out = np.zeros((N, C, H, W), dtype=np.float16)
    for n in range(N):
        for c in range(C):
            base = (n * C + c) * H * row_elems
            for h in range(H):
                out[n, c, h] = flat[base + h * row_elems : base + h * row_elems + W]
    return out


def ref_compare_fp16_surface(d, logical, flat, expected_bits):
    actual_bits = logical.view(np.uint16).reshape(-1)
    exact = int((actual_bits == expected_bits).sum())
    row_elems = d["row_bytes"] // 2
    rows = d["N"] * d["C"] * d["H"]
    pad_nonzero = sum(
        int((flat[row * row_elems + d["W"]:(row + 1) * row_elems] != 0).sum())
        for row in range(rows)
    )
    pad_nonzero += int((flat[rows * row_elems:] != 0).sum())
    return exact, pad_nonzero


def ref_pack_bool(d, logical):
    N, C, H, W = d["N"], d["C"], d["H"], d["W"]
    arr = np.zeros(ip.alloc(d), dtype=np.uint8)
    lg = np.asarray(logical, dtype=np.uint8).reshape(N, C, H, W)
    for n in range(N):
        for c in range(C):
            base = (n * C + c) * H * d["row_bytes"]
            for h in range(H):
                arr[base + h * d["row_bytes"] : base + h * d["row_bytes"] + W] = lg[n, c, h]
    return arr


def ref_unpack_bool_flat(d, flat):
    N, C, H, W = d["N"], d["C"], d["H"], d["W"]
    out = np.zeros((N, C, H, W), dtype=np.uint8)
    for n in range(N):
        for c in range(C):
            base = (n * C + c) * H * d["row_bytes"]
            for h in range(H):
                out[n, c, h] = flat[base + h * d["row_bytes"] : base + h * d["row_bytes"] + W]
    return out


def ref_device_full_array(dev_arr_flat, cd_o):
    """Unpack device flat fp16 bytes into a [N, C, H, W] fp64 array."""
    N, C, H, W = cd_o["N"], cd_o["C"], cd_o["H"], cd_o["W"]
    rb = cd_o["row_bytes"]
    out = np.zeros((N, C, H, W), dtype=np.float64)
    for n in range(N):
        for c in range(C):
            for h in range(H):
                base = ((n * C + c) * H + h) * (rb // 2)
                out[n, c, h] = dev_arr_flat[base : base + W].astype(np.float64)
    return out


# --- one verification round -------------------------------------------------

def build_inputs():
    """(name, desc, src, packed) -- packed is the surface bytes, read once."""
    rng = np.random.default_rng(7)
    out = []
    for name, d in (("deep", DEEP), ("wide", WIDE), ("rms", RMS), ("mask", MASK)):
        shape = (d["N"], d["C"], d["H"], d["W"])
        src = (rng.random(shape) < 0.9).astype(np.uint8) if d["dtype"] == "bool" \
            else rng.uniform(-1, 1, shape).astype(np.float16)
        packed = (ip.pack_bool if d["dtype"] == "bool" else ip.pack_fp16)(d, src)
        out.append((name, d, src, packed))
    return out


def round_work(arm, inputs):
    ref = arm == "ref"
    outs = {}
    for name, d, src, packed in inputs:
        if d["dtype"] == "bool":
            pack = ref_pack_bool if ref else ip.pack_bool
            got_pack = pack(d, src)
            rows, width = d["N"] * d["C"] * d["H"], d["row_bytes"]
            got_out = (ref_unpack_bool_flat(d, packed) if ref else
                       ir._unpack_rows(packed, rows, width, d["W"]).reshape(
                           d["N"], d["C"], d["H"], d["W"]))
            outs[name] = (got_pack, got_out)
        else:
            pack = ref_pack_fp16 if ref else ip.pack_fp16
            got_pack = pack(d, src)
            rows, width = d["N"] * d["C"] * d["H"], d["row_bytes"] // 2
            got_out = (ref_unpack_fp16_flat(d, packed) if ref else
                       ir._unpack_rows(packed, rows, width, d["W"]).reshape(
                           d["N"], d["C"], d["H"], d["W"]))
            bits = src.view(np.uint16).reshape(-1)
            compare = ref_compare_fp16_surface if ref else ip.compare_fp16_surface
            devfull = ref_device_full_array if ref else ig.device_full_array
            outs[name] = (got_pack, got_out, compare(d, src, packed, bits),
                          devfull(packed, d))
    return outs


def canon(outs):
    def c(v):
        if isinstance(v, tuple):
            return tuple(c(x) for x in v)
        return v.tobytes() if isinstance(v, np.ndarray) else v
    return {k: c(v) for k, v in outs.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=8)
    args = ap.parse_args()
    inputs = build_inputs()
    sides = {"ref": [], "vec": []}
    expected = None
    for _ in range(args.rounds):
        for arm in ("ref", "vec", "vec", "ref"):  # ABBA
            t0 = time.perf_counter()
            got = canon(round_work(arm, inputs))
            sides[arm].append(time.perf_counter() - t0)
            if expected is None:
                expected = got
            assert got == expected, f"{arm} outputs diverged"
    a, b = statistics.median(sides["ref"]), statistics.median(sides["vec"])
    print(f"ref loops  : {a * 1e3:8.1f} ms median")
    print(f"vectorized : {b * 1e3:8.1f} ms median")
    print(f"speedup    : {a / b:.2f}x")
    if b == 0 or a / b < 3.0:
        print("BELOW the >=3x target", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
