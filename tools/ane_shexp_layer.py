#!/usr/bin/env python3
"""Batched shared-expert (shexp) layer bench for the H18 dual-ANE pool.

Each retained program computes y[S,N] = x[S,K] @ W[N,K]^T; S is the
per-call row batch and (K, N) the tile shape (compiler envelope: rows
in {1, 2, 8, 64}, K and N each in {256, 512, 1024}). The ~300us
firmware-ack floor is flat in S and in tile size, so wide tiles put
more MACs behind each doorbell: the wide topology runs 6 calls per
layer (2 K-tiles each for gate/up, 2 disjoint N-tiles for down)
against 48 for the 256x256 tiles.

    tools/ane_shexp_layer.py --spec spec-s8.json [--rounds 20]
        [--engines /sys/kernel/debug/ane/resident,/sys/kernel/debug/ane1/resident]
        [--npy NPY_DIR --layer 0 --verify]

The spec (built by tools/ane_shexp_build.py) maps tile name -> retain
layout, same shape as the resident-sweep specs:

    {"rows": 8, "tiles": {"gate": [nb, kb, n, k], "up": [...],
     "down": [...]}, "programs": {"gate-n0-k0": {"file": ...,
     "bufs": "0x..", "text": "0x..", "text_const": "0x280",
     "kern": "0x..", "kern_slot": 1}, ...}}

"tiles" gives each mat's (n-blocks, k-blocks, n-tile, k-tile); absent
means the 48-tile 256x256 layout (gate/up 2x8 of [256,2048], down 8x2
of [2048,512]).
"""
import argparse
import fcntl
import glob
import json
import os
import struct
import sys
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ane_chain  # noqa: E402

T = 256
IN_ID, OUT_ID = 5, 4
# Legacy 48-tile layout: gate/up 2 N-blocks x 8 K-blocks of [256,2048],
# down 8 N-blocks x 2 K-blocks of [2048,512]. Each entry is
# (n-blocks, k-blocks, n-tile, k-tile).
DEFAULT_TILES = {"gate": (2, 8, 256, 256), "up": (2, 8, 256, 256),
                 "down": (8, 2, 256, 256)}


def topo_of(spec):
    return {m: tuple(spec.get("tiles", {}).get(m, DEFAULT_TILES[m]))
            for m in ("gate", "up", "down")}


def names_of(topo):
    return (["%s-n%d-k%d" % (m, nb, kb)
             for m in ("gate", "up")
             for nb in range(topo[m][0]) for kb in range(topo[m][1])]
            + ["down-n%d-k%d" % (nb, kb)
               for nb in range(topo["down"][0])
               for kb in range(topo["down"][1])])


def engine_of(name, down_half):
    m, nb = name.split("-")[0], int(name.split("-")[1][1:])
    return 0 if m == "gate" or (m == "down" and nb < down_half) else 1


def silu(g):
    return g / (1.0 + np.exp(-g))


class Node:
    """One resident session + its call lock (the ioctl is serialized
    per engine by the driver's res_lock anyway; the lock keeps the two
    role threads on a single-engine run honest)."""

    def __init__(self, session):
        self.s = session
        self.lock = threading.Lock()

    def retain(self, entry):
        return self.s.retain(Path(entry["file"]).name,
                             int(entry["bufs"], 16), int(entry["text"], 16),
                             int(entry["text_const"], 16),
                             int(entry["kern"], 16), entry["kern_slot"])

    def call(self, handle, x, y_len):
        with self.lock:
            _lat, _dg, outs = self.s.call_multi(
                handle, [(IN_ID, x.tobytes())], [(OUT_ID, y_len)])
        return outs[0]


class Layer:
    """The shexp matmul over a [S,2048] activation block, tiled per the
    spec's "tiles" map (default: the 48-tile 256x256 layout)."""

    def __init__(self, nodes, spec, s):
        self.nodes, self.s = nodes, s
        self.topo = topo_of(spec)
        self.down_half = self.topo["down"][0] // 2
        self.h = {}
        for name in names_of(self.topo):
            e = engine_of(name, self.down_half)
            self.h[name] = (e, nodes[e].retain(spec["programs"][name]))

    def matvec(self, m, x8, eng, acc):
        nblocks, kblocks, n_t, k_t = self.topo[m]
        y_len = self.s * n_t * 2
        for nb in range(nblocks):
            if self.h["%s-n%d-k0" % (m, nb)][0] != eng:
                continue
            for kb in range(kblocks):
                e, handle = self.h["%s-n%d-k%d" % (m, nb, kb)]
                x = np.ascontiguousarray(x8[:, kb * k_t:(kb + 1) * k_t])
                yb = self.nodes[e].call(handle, x, y_len)
                acc[:, nb * n_t:(nb + 1) * n_t] += np.frombuffer(
                    yb, np.float16).reshape(self.s, n_t)

    def run(self, x8):
        gu_out = self.topo["gate"][0] * self.topo["gate"][2]
        d_in = self.topo["down"][1] * self.topo["down"][3]
        d_out = self.topo["down"][0] * self.topo["down"][2]
        g = np.zeros((self.s, gu_out), np.float32)
        u = np.zeros((self.s, gu_out), np.float32)
        d = np.zeros((self.s, d_out), np.float32)
        err = []

        def guard(fn, *a):
            try:
                fn(*a)
            except Exception as e:  # a dead worker must not pass silently
                err.append(e)

        ts = [threading.Thread(
                  target=guard, args=(self.matvec, m, x8, eng, acc))
              for m, eng, acc in (("gate", 0, g), ("up", 1, u))]
        [t.start() for t in ts]
        [t.join() for t in ts]
        if err:
            raise err[0]
        hid = (silu(g) * u).astype(np.float16)
        assert hid.shape[1] == d_in
        ts = [threading.Thread(
                  target=guard,
                  args=(self.matvec, "down", hid, e, d))
              for e in (0, 1)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        if err:
            raise err[0]
        return d


def reference(npy, layer, x8):
    w = {m: np.load(Path(npy) / ("blk.%d.ffn_%s_shexp.weight.npy" % (layer, m)))
         .astype(np.float64) for m in ("gate", "up", "down")}
    x64 = x8.astype(np.float64)
    return (silu(x64 @ w["gate"].T) * (x64 @ w["up"].T)) @ w["down"].T


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--spec", required=True)
    ap.add_argument("--engines", default="0,1",
                    help="debugfs resident index list, e.g. 0,1 or 0")
    ap.add_argument("--rounds", type=int, default=20)
    ap.add_argument("--npy", help="npy weight dir for --verify")
    ap.add_argument("--layer", type=int, default=0)
    ap.add_argument("--verify", action="store_true",
                    help="run one layer pass and compare vs the fp64 reference")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    spec = json.loads(Path(args.spec).read_text())
    s = spec["rows"]
    paths = sorted(glob.glob("/sys/kernel/debug/*/resident"))
    picked = [paths[int(i)] for i in args.engines.split(",")]
    nodes = [Node(ane_chain.open_resident(p).open()) for p in picked]
    nodes = nodes * (2 // len(nodes))

    t0 = time.perf_counter()
    layer = Layer(nodes, spec, s)
    retain_s = time.perf_counter() - t0
    rng = np.random.default_rng(11)
    x8 = (rng.standard_normal((s, 2048)) * 0.5).astype(np.float16)

    if args.verify:
        got = layer.run(x8)
        ref = reference(args.npy, args.layer, x8)
        rel = np.linalg.norm(got - ref) / np.linalg.norm(ref)
        print("verify: rel_l2=%.6f" % rel)
        return

    ts = []
    for _ in range(args.rounds):
        t0 = time.perf_counter()
        layer.run(x8)
        ts.append(time.perf_counter() - t0)
    ts = sorted(ts)
    p50 = ts[len(ts) // 2]
    if not args.quiet:
        print("engines=%s rows=%d rounds=%d retained_in=%.1fs"
              % (picked, s, args.rounds, retain_s))
    print("ms/layer p50=%.3f min=%.3f max=%.3f"
          % (p50 * 1e3, ts[0] * 1e3, ts[-1] * 1e3))
    print("S=%d tok/layer-pass -> %.2f tok/s at 40 layers; us/token-in-layer=%.1f"
          % (s, s / (40 * p50), p50 * 1e6 / s))


if __name__ == "__main__":
    main()
