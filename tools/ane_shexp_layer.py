#!/usr/bin/env python3
"""Batched shared-expert (shexp) layer bench for the H18 dual-ANE pool.

Each retained program computes y[S,256] = x[S,256] @ W[256,256]^T; S is the
per-call row batch (compiler envelope: 1, 2, 8, or 64). One layer pass =
48 PROCEDURE_CALLs, 24 per engine. The ~300us firmware-ack floor is flat
in S, so S rows amortize the doorbell: tok/s scales linearly in S at
constant layer time.

    tools/ane_shexp_layer.py --spec spec-s8.json [--rounds 20]
        [--engines /sys/kernel/debug/ane/resident,/sys/kernel/debug/ane1/resident]
        [--npy NPY_DIR --layer 0 --verify]

The spec (built by tools/ane_shexp_build.py) maps tile name -> retain
layout, same shape as the resident-sweep specs:

    {"rows": 8, "programs": {"gate-n0-k0": {"file": ..., "bufs": "0x..",
     "text": "0x..", "text_const": "0x280", "kern": "0x..",
     "kern_slot": 1}, ...}}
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
GATE_UP_NB, GATE_UP_KB, DOWN_NB, DOWN_KB = 2, 8, 8, 2
# gate/up: 2 N-blocks x 8 K-blocks of [256,2048]; down: 8 N-blocks x 2
# K-blocks of [2048,512]. ane0 runs gate + down n<4, ane1 up + down n>=4.

NAMES = (["%s-n%d-k%d" % (m, nb, kb)
          for m in ("gate", "up") for nb in range(GATE_UP_NB)
          for kb in range(GATE_UP_KB)]
         + ["down-n%d-k%d" % (nb, kb) for nb in range(DOWN_NB)
            for kb in range(DOWN_KB)])


def engine_of(name):
    m, nb = name.split("-")[0], int(name.split("-")[1][1:])
    return 0 if m == "gate" or (m == "down" and nb < 4) else 1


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
    """The 48-tile shexp matmul over a [S,2048] activation block."""

    def __init__(self, nodes, spec, s):
        self.nodes, self.s = nodes, s
        self.h = {}
        for name in NAMES:
            e = engine_of(name)
            self.h[name] = (e, nodes[e].retain(spec["programs"][name]))

    def matvec(self, m, x8, nblocks, kblocks, eng, acc):
        y_len = self.s * T * 2
        for nb in range(nblocks):
            if self.h["%s-n%d-k0" % (m, nb)][0] != eng:
                continue
            for kb in range(kblocks):
                e, handle = self.h["%s-n%d-k%d" % (m, nb, kb)]
                x = np.ascontiguousarray(x8[:, kb * T:(kb + 1) * T])
                yb = self.nodes[e].call(handle, x, y_len)
                acc[:, nb * T:(nb + 1) * T] += np.frombuffer(
                    yb, np.float16).reshape(self.s, T)

    def run(self, x8):
        g = np.zeros((self.s, 512), np.float32)
        u = np.zeros((self.s, 512), np.float32)
        d = np.zeros((self.s, 2048), np.float32)
        err = []

        def guard(fn, *a):
            try:
                fn(*a)
            except Exception as e:  # a dead worker must not pass silently
                err.append(e)

        ts = [threading.Thread(
                  target=guard, args=(self.matvec, m, x8, GATE_UP_NB,
                                      GATE_UP_KB, eng, acc))
              for m, eng, acc in (("gate", 0, g), ("up", 1, u))]
        [t.start() for t in ts]
        [t.join() for t in ts]
        if err:
            raise err[0]
        hid = (silu(g) * u).astype(np.float16)
        ts = [threading.Thread(
                  target=guard,
                  args=(self.matvec, "down", hid, DOWN_NB, DOWN_KB, e, d))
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
