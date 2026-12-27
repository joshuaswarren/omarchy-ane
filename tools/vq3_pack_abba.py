#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""ABBA for the real VQ3 packer against its base SHA; no ANE involved."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import platform
import statistics
from pathlib import Path
from time import perf_counter_ns

import numpy as np

import vq3

ORDER = "ABBA"


def load_baseline(path):
    spec = importlib.util.spec_from_file_location("_baseline_vq3", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def digest(packed):
    h = hashlib.sha256()
    for array in packed:
        h.update(f"{array.shape}:{array.dtype.str}\n".encode())
        h.update(array.tobytes())
    h.update(vq3.pack6(packed[0]))
    return h.hexdigest()


def abba(baseline, weights, kwargs, *, blocks):
    arms = {"A": baseline, "B": vq3}
    expected = digest(baseline.pack(weights, **kwargs))
    if digest(vq3.pack(weights, **kwargs)) != expected:
        raise ValueError("indices, LUT, scales or packed index stream differ")
    legs = []
    for arm in ORDER * blocks:
        start = perf_counter_ns()
        out = arms[arm].pack(weights, **kwargs)
        elapsed = perf_counter_ns() - start
        if digest(out) != expected:
            raise ValueError(f"arm {arm} produced different bytes on a timed leg")
        legs.append({"arm": arm, "ms": elapsed / 1e6})
    med = {arm: statistics.median(leg["ms"] for leg in legs if leg["arm"] == arm) for arm in arms}
    return {"shape": list(weights.shape), "sha256": expected, "median_ms": med,
            "speedup": med["A"] / med["B"], "legs": legs}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--baseline", type=Path, required=True)
    ap.add_argument("--base-sha", required=True)
    ap.add_argument("--head-sha", required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--blocks", type=int, default=3)
    args = ap.parse_args()
    if args.blocks < 1:
        ap.error("--blocks must be positive")
    baseline = load_baseline(args.baseline)
    rng = np.random.default_rng(100376)
    weights = rng.standard_normal((512, 2048), dtype=np.float32).astype(np.float16)
    lut = (rng.standard_normal((64, 2), dtype=np.float32) * 1.2).astype(np.float16)
    configs = {"prefit": {"lut": lut}, "lloyd": {"iters": 5, "fit_sample": 65_536, "seed": 39}}
    cases = {}
    for case, kwargs in configs.items():
        cases[case] = abba(baseline, weights, kwargs, blocks=args.blocks)
    args.output.write_text(json.dumps({
        "base": args.base_sha, "head": args.head_sha, "platform": platform.platform(),
        "numpy": np.__version__, "order": ORDER * args.blocks, "cases": cases,
        "lloyd_iterations": 5, "lloyd_fit_sample": 65_536,
    }, indent=2) + "\n")
    print("| 512 x 2048 FP16 projection | Wire parity | Base -> PR (ms) | Reduction |")
    print("|---|---|---:|---:|")
    for case, result in cases.items():
        a, b = (result["median_ms"][arm] for arm in "AB")
        print(f"| {case} | exact | {a:.2f} -> {b:.2f} | {100 * (1 - b / a):.1f}% |")


if __name__ == "__main__":
    main()
