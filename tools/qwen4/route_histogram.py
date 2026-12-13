#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""route_histogram: per-expert hit rates and top-N residency coverage for
Qwen4-35B-A3B MoE routing, from router raws + captured hidden states.

    route_histogram.py --router RAW --hidden H.npy [--topk 8]

--router is a f32 [n_experts, hidden] raw as written by
extract_experts.py --router (model.language_model.layers.{L}.mlp.gate
.weight.raw). --hidden is a .npy float array [T, hidden] of pre-router
hidden states captured during a real decode/prefill run — the capture is
the input this tool cannot fabricate; routing decisions depend on it.

Reports, per layer's router:
- hit count + rate per expert over the T tokens,
- the top-N coverage curve: fraction of all (token, expert) assignments
  covered by the N most-hit experts — the residency-cache sizing table
  (cache of N experts/layer keeps N/256 of weight resident and covers
  curve[N] of traffic),
- distinct-experts-hit and the mean rows-per-hit-expert if the T tokens
  were one group-by-expert batch (S-row density from the scope note).

Selection rule: softmax over router logits, top --topk — the aux-loss-free
Qwen4 rule (no score-correction bias tensor exists in this GGUF)."""
import argparse
import sys

import numpy as np


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--router", required=True)
    ap.add_argument("--hidden", required=True)
    ap.add_argument("--topk", type=int, default=8)
    args = ap.parse_args(argv)

    router = np.fromfile(args.router, dtype="<f4")
    hidden = np.load(args.hidden)
    if hidden.ndim != 2:
        sys.exit(f"route_histogram: --hidden must be [T, hidden], got {hidden.shape}")
    n_exp = 256 if router.size % hidden.shape[1] == 0 and router.size // hidden.shape[1] == 256 else router.size // hidden.shape[1]
    if n_exp * hidden.shape[1] != router.size:
        sys.exit(f"route_histogram: router {router.size} not divisible by hidden {hidden.shape[1]}")
    router = router.reshape(n_exp, hidden.shape[1])

    logits = hidden.astype(np.float32) @ router.T  # [T, n_exp]
    logits -= logits.max(axis=1, keepdims=True)
    p = np.exp(logits)
    p /= p.sum(axis=1, keepdims=True)
    sel = np.argsort(-p, axis=1)[:, : args.topk]  # [T, topk]

    T = hidden.shape[0]
    hits = np.bincount(sel.ravel(), minlength=n_exp)
    order = np.argsort(-hits)
    total = T * args.topk
    distinct = int((hits > 0).sum())
    print(f"tokens={T} assignments={total} distinct-experts-hit={distinct}/{n_exp}")
    print(f"rows-per-hit-expert (S-row density)={total / max(distinct, 1):.2f}")
    print("expert  hits    rate")
    for rank, e in enumerate(order[:16]):
        print(f"{e:6d} {hits[e]:6d} {hits[e] / total:7.3%}")
    print("...")
    for e in order[-4:]:
        print(f"{e:6d} {hits[e]:6d} {hits[e] / total:7.3%}")
    cum = np.cumsum(hits[order]) / total
    marks = [8, 16, 32, 64, 128, 192, n_exp]
    print("residency coverage curve (top-N experts -> fraction of assignments):")
    for n in marks:
        i = min(n, n_exp) - 1
        print(f"  top-{min(n, n_exp):3d} ({min(n, n_exp) * 6:5d} MiB/layer bf16): {cum[i]:.3%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
