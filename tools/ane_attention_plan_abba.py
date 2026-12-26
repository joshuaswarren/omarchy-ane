#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""ABBA of host attention-plan selection; not layer execution or ANE throughput."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import platform
import statistics
import sys
from dataclasses import asdict
from itertools import product
from pathlib import Path
from time import perf_counter_ns

import ane_blocked_attention as attn

ORDER = "ABBA"


def load_baseline(path):
    spec = importlib.util.spec_from_file_location("_baseline_attention_plan", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def serialized(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False).encode()


def compare(base, work, profile, tiles, blocks):
    operands = {
        "A": (base, base.Workload(**asdict(work)), base.DeviceProfile(**asdict(profile)),
              [base.Tile(**asdict(t)) for t in tiles]),
        "B": (attn, work, profile, tiles),
    }
    legal = 0
    for a, b in zip(operands["A"][3], tiles, strict=True):
        if attn.live_bytes(work, b, profile.alignment_bytes) + profile.reserve_bytes <= profile.sram_bytes:
            legal += 1
            old = base.estimate(operands["A"][1], a, operands["A"][2])
            new = attn.estimate(work, b, profile)
            if serialized(asdict(old)) != serialized(asdict(new)):
                raise ValueError(f"costed schedule differs at candidate {b}")

    def plan(arm):
        module, model, device, candidates = operands[arm]
        return module.plan_attention(model, device, candidates)

    expected = serialized(plan("A"))
    if serialized(plan("B")) != expected:
        raise ValueError("selected plan bytes differ")
    legs = []
    for arm in ORDER * blocks:
        start = perf_counter_ns()
        value = plan(arm)
        elapsed = perf_counter_ns() - start
        if serialized(value) != expected:
            raise ValueError(f"selected plan bytes changed on arm {arm}")
        legs.append({"arm": arm, "ms": elapsed / 1e6})
    med = {arm: statistics.median(leg["ms"] for leg in legs if leg["arm"] == arm) for arm in "AB"}
    return {"tokens": work.tokens, "prefill_block": work.prefill_block, "window": work.window,
            "legal_candidates": legal, "selected_tile": json.loads(expected)["tile"],
            "plan_sha256": hashlib.sha256(expected).hexdigest(), "median_ms": med,
            "speedup": med["A"] / med["B"], "legs": legs}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--baseline", type=Path, required=True)
    ap.add_argument("--base-sha", required=True)
    ap.add_argument("--head-sha", required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--blocks", type=int, default=4)
    args = ap.parse_args()
    if args.blocks < 1:
        ap.error("--blocks must be positive")
    base = load_baseline(args.baseline)
    profile = attn.DeviceProfile("H18G", "synthetic cost profile for host planner ABBA", 2 << 20,
                                 16 << 10, 64, 32e9, 10e12, 3e-6, 2e-8)
    tiles = [attn.Tile(*t) for t in product((8, 16, 24, 32, 48, 64), (32, 64, 96, 128, 256), (1, 2, 3, 4, 8))]
    workloads = [attn.Workload(n, block, 8, 2, 256, window) for n, block, window in (
        (4085, 128, 512), (4085, 128, None), (32768, 128, None),
        (32751, 117, None), (32751, 117, 1024),
    )]
    cases = [compare(base, work, profile, tiles, args.blocks) for work in workloads]
    report = {"platform": platform.platform(), "base": args.base_sha, "head": args.head_sha,
              "order": ORDER * args.blocks, "candidate_grid": len(tiles), "cases": cases}
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print("| Prompt / window | Legal tiles | Plan parity | Base -> PR (ms) | Reduction |")
    print("|---|---:|---|---:|---:|")
    for c in cases:
        a, b = (c["median_ms"][arm] for arm in "AB")
        print(f"| {c['tokens']} / {c['window'] or 'global'} | {c['legal_candidates']} | byte-identical | "
              f"{a:.3f} -> {b:.3f} | {100 * (1 - b / a):.1f}% |")


if __name__ == "__main__":
    main()
