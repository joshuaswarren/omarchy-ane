#!/usr/bin/env python3
"""Batched shared-expert (shexp) layer bench for the H18 dual-ANE pool.

Each retained program computes y[S,N] = x[S,K] @ W[N,K]^T; S is the
per-call row batch and (K, N) the tile shape (compiler envelope: rows
in {1, 2, 8, 64}, K and N each in {256, 512, 1024}). The ~300us
firmware-ack floor is flat in S and in tile size, so wide tiles put
more MACs behind each doorbell: the wide topology runs 6 calls per
layer (2 K-tiles each for gate/up, 2 disjoint N-tiles for down)
against 48 for the 256x256 tiles.

    tools/ane_shexp_layer.py --spec spec-s8.json [more specs ...]
        [--rounds 20] [--warmup 0] [--json]
        [--engines 0,1]
        [--npy NPY_DIR --layer 0 --verify] [--model-layers 41]

Multiple --spec files run a real multi-layer pass: one Layer per spec,
layer i's output feeding layer i+1 (all retained resident programs are
distinct, so a pass exercises cross-layer program switching).

The spec (built by tools/ane_shexp_build.py) maps tile name -> retain
layout, same shape as the resident-sweep specs:

    {"rows": 8, "tiles": {"gate": [nb, kb, n, k], "up": [...],
     "down": [...]}, "programs": {"gate-n0-k0": {"file": ...,
     "bufs": "0x..", "text": "0x..", "text_const": "0x280",
     "kern": "0x..", "kern_slot": 1}, ...}}

"tiles" gives each mat's (n-blocks, k-blocks, n-tile, k-tile); absent
means the 48-tile 256x256 layout (gate/up 2x8 of [256,2048], down 8x2
of [2048,512]). A "gu" entry instead of gate/up selects the fused
topology: W_gu = concat(W_gate, W_up) as one [2G, K] weight, its
K-tiles split across engines, the [S, 2G] output halved back into
gate and up. Fused wide is 4 calls/layer (2 gu K-tiles + 2 down
N-tiles) and 2 resident slots/engine/layer.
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
import ane_wavefront  # noqa: E402

T = 256
IN_ID, OUT_ID = 5, 4
# Legacy 48-tile layout: gate/up 2 N-blocks x 8 K-blocks of [256,2048],
# down 8 N-blocks x 2 K-blocks of [2048,512]. Each entry is
# (n-blocks, k-blocks, n-tile, k-tile).
DEFAULT_TILES = {"gate": (2, 8, 256, 256), "up": (2, 8, 256, 256),
                 "down": (8, 2, 256, 256)}


def topo_of(spec):
    tiles = spec.get("tiles", {})
    if "gu" in tiles:   # fused gate+up: one [2*G, K] weight, split output
        return {"gu": tuple(tiles["gu"]), "down": tuple(tiles["down"])}
    return {m: tuple(tiles.get(m, DEFAULT_TILES[m]))
            for m in ("gate", "up", "down")}


def names_of(topo):
    mats = ("gu",) if "gu" in topo else ("gate", "up")
    return (["%s-n%d-k%d" % (m, nb, kb)
             for m in mats
             for nb in range(topo[m][0]) for kb in range(topo[m][1])]
            + ["down-n%d-k%d" % (nb, kb)
               for nb in range(topo["down"][0])
               for kb in range(topo["down"][1])])


def engine_of(name, down_half):
    m = name.split("-")[0]
    nb = int(name.split("-")[1][1:])
    if m == "gu":            # fused gate+up K-tiles spread across engines
        return int(name.split("-k")[1]) % 2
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
            # CALL_F_NODIGEST: the bench verifies output bytes itself;
            # the kernel's whole-surface FNV pass is pure per-call tax.
            _lat, _dg, outs = self.s.call_multi(
                handle, [(IN_ID, x.tobytes())], [(OUT_ID, y_len)],
                flags=ane_chain.CALL_F_NODIGEST)
        return outs[0]


class Layer:
    """The shexp matmul over a [S,2048] activation block, tiled per the
    spec's "tiles" map (default: the 48-tile 256x256 layout)."""

    def __init__(self, nodes, spec, s, handles=None):
        self.nodes, self.s = nodes, s
        self.topo = topo_of(spec)
        self.down_half = self.topo["down"][0] // 2
        if handles is None:
            handles = {}
            for name in names_of(self.topo):
                e = engine_of(name, self.down_half)
                handles[name] = (e, nodes[e].retain(spec["programs"][name]))
        self.h = handles

    def matvec(self, m, x8, eng, acc):
        nblocks, kblocks, n_t, k_t = self.topo[m]
        y_len = self.s * n_t * 2
        for nb in range(nblocks):
            for kb in range(kblocks):
                e, handle = self.h["%s-n%d-k%d" % (m, nb, kb)]
                # Filter per tile, not per n-block row: the fused gu
                # topology splits K-tiles across engines inside one row,
                # so a row-level check on the k0 tile strands the partner
                # engine's tiles on the wrong leg.
                if e != eng:
                    continue
                x = np.ascontiguousarray(x8[:, kb * k_t:(kb + 1) * k_t])
                yb = self.nodes[e].call(handle, x, y_len)
                acc[:, nb * n_t:(nb + 1) * n_t] += np.frombuffer(
                    yb, np.float16).reshape(self.s, n_t)

    def run(self, x8):
        # A chained layer is handed the previous layer's fp32 output; the
        # tiles read their input surface as fp16.
        x8 = x8.astype(np.float16, copy=False)
        d_in = self.topo["down"][1] * self.topo["down"][3]
        d_out = self.topo["down"][0] * self.topo["down"][2]
        d = np.zeros((self.s, d_out), np.float32)

        # Each phase is a pair of engine legs: engine-1's rides a pooled
        # worker (ane_wavefront.run_paired) while engine-0's runs inline.
        # Fresh spawns cost ~1 ms per layer on the m6 box (four spawns at
        # ~250 us each); the pool makes the off-leg near-free.
        if "gu" in self.topo:
            # fused gate+up: the [2G, K] tile's output splits into
            # gate = gu[:, :G], up = gu[:, G:]; both K-tiles run in
            # parallel, one per engine. Each engine accumulates into
            # its own buffer: a shared acc would race the +=.
            gu_out = self.topo["gu"][0] * self.topo["gu"][2]
            parts = [np.zeros((self.s, gu_out), np.float32)
                     for _ in (0, 1)]
            ane_wavefront.run_paired(
                [(self.matvec, ("gu", x8, 1, parts[1])),
                 (self.matvec, ("gu", x8, 0, parts[0]))])
            gu = parts[0] + parts[1]
            g, u = gu[:, :gu_out // 2], gu[:, gu_out // 2:]
        else:
            gu_out = self.topo["gate"][0] * self.topo["gate"][2]
            g = np.zeros((self.s, gu_out), np.float32)
            u = np.zeros((self.s, gu_out), np.float32)
            ane_wavefront.run_paired(
                [(self.matvec, ("up", x8, 1, u)),
                 (self.matvec, ("gate", x8, 0, g))])
        hid = np.empty(g.shape, np.float32)
        np.multiply(silu(g), u, out=hid)
        hid = hid.astype(np.float16)
        assert hid.shape[1] == d_in
        ane_wavefront.run_paired(
            [(self.matvec, ("down", hid, 1, d)),
             (self.matvec, ("down", hid, 0, d))])
        return d


def reference(npy, layer, x64):
    w = {m: np.load(Path(npy) / ("blk.%d.ffn_%s_shexp.weight.npy" % (layer, m)))
         .astype(np.float64) for m in ("gate", "up", "down")}
    return (silu(x64 @ w["gate"].T) * (x64 @ w["up"].T)) @ w["down"].T


def load_layers(nodes, specs, s, parallel=None):
    """One Layer per spec with every layer's programs retained per engine in parallel (ane_wavefront.parallel_retain; the
    kill switch is ANE_PARALLEL_RETAIN=0). nodes[e] is the Node for engine index e; a single-engine run passes the same Node
    twice, and then retains from one thread."""
    jobs = []
    for li, spec in enumerate(specs):
        topo = topo_of(spec)
        half = topo["down"][0] // 2
        for name in names_of(topo):
            jobs.append(((li, name), engine_of(name, half), spec["programs"][name]))
    got = ane_wavefront.parallel_retain(nodes, jobs, lambda node, entry: node.retain(entry), parallel=parallel)
    return [Layer(nodes, spec, s, handles={name: v for (i, name), v in got.items() if i == li}) for li, spec in enumerate(specs)]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--spec", required=True, nargs="+",
                    help="one spec per layer; multiple specs run a "
                         "chained multi-layer pass (layer i output feeds "
                         "layer i+1)")
    ap.add_argument("--engines", default="0,1",
                    help="debugfs resident index list, e.g. 0,1 or 0")
    ap.add_argument("--rounds", type=int, default=20)
    ap.add_argument("--warmup", type=int, default=0, help="untimed passes after retain")
    ap.add_argument("--json", action="store_true", help="emit one JSON result")
    ap.add_argument("--npy", help="npy weight dir for --verify")
    ap.add_argument("--layer", type=int, default=0,
                    help="npy blk index for a single-spec --verify")
    ap.add_argument("--verify", action="store_true",
                    help="run one pass and compare vs the fp64 reference "
                         "(multi-spec: chained over npy blk.0..N)")
    ap.add_argument("--model-layers", type=int, default=41)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()
    if args.rounds < 1 or args.warmup < 0:
        ap.error("--rounds must be positive and --warmup nonnegative")

    specs = [json.loads(Path(p).read_text()) for p in args.spec]
    s = specs[0]["rows"]
    paths = sorted(glob.glob("/sys/kernel/debug/*/resident"))
    picked = [paths[int(i)] for i in args.engines.split(",")]
    nodes = [Node(ane_chain.open_resident(p).open()) for p in picked]
    nodes = nodes * (2 // len(nodes))

    t0 = time.perf_counter()
    layers = load_layers(nodes, specs, s)
    retain_s = time.perf_counter() - t0
    rng = np.random.default_rng(11)
    x8 = (rng.standard_normal((s, 2048)) * 0.5).astype(np.float16)

    result = {"engines": picked, "rows": s, "layers": len(layers),
              "programs": sum(len(layer.h) for layer in layers)}
    if args.verify:
        got = x8
        ref = x8.astype(np.float64)
        for i, layer in enumerate(layers):
            got = layer.run(got)
            ref = reference(args.npy, args.layer + i, ref)
        rel = np.linalg.norm(got.astype(np.float64) - ref) \
            / np.linalg.norm(ref)
        if args.json:
            print(json.dumps({**result, "rel_l2": float(rel) if np.isfinite(rel) else None}))
        else:
            print("verify %d-layer chain: rel_l2=%.6f" % (len(layers), rel))
        return

    def run_pass():
        x = x8
        for layer in layers:
            x = layer.run(x)

    for _ in range(args.warmup):
        run_pass()
    ts = []
    for _ in range(args.rounds):
        t0 = time.perf_counter()
        run_pass()
        ts.append(time.perf_counter() - t0)
    ts = sorted(ts)
    p50 = ts[len(ts) // 2]
    per_layer = p50 / len(layers)
    if args.json:
        print(json.dumps({**result, "rounds": args.rounds, "warmup": args.warmup,
                          "retain_s": retain_s, "p50_ms_per_layer": per_layer * 1e3,
                          "min_ms": ts[0] * 1e3, "max_ms": ts[-1] * 1e3}))
        return
    if not args.quiet:
        print("engines=%s rows=%d rounds=%d layers=%d programs=%d "
              "retained_in=%.1fs"
              % (picked, s, args.rounds, len(layers),
                 sum(len(x.h) for x in layers), retain_s))
    print("%d-layer pass p50=%.3fms min=%.3f max=%.3f -> %.3fms/layer"
          % (len(layers), p50 * 1e3, ts[0] * 1e3, ts[-1] * 1e3,
             per_layer * 1e3))
    print("S=%d -> %.2f tok/s at %d model layers; us/token-in-layer=%.1f"
          % (s, s / (args.model_layers * per_layer),
             args.model_layers, per_layer * 1e6 / s))


if __name__ == "__main__":
    main()
