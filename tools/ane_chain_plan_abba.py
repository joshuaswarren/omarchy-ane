#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Exact-base/head ABBA of ANCP compilation from checked-in H18 packs."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import statistics
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

import ane_chain_plan as candidate

ORDER = "ABBA"
ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "h18-relu" / "pack-plain.anep"


def load_base(path):
    spec = importlib.util.spec_from_file_location("_baseline_ane_chain_plan", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def spec_for(paths, lanes):
    programs, steps, emit = {}, [], {}
    data = {f"input{i}": {"hex": "01234567" * 4} for i in range(lanes)}
    last = list(data)
    for i, path in enumerate(paths):
        name, dest = f"p{i:02d}", f"v{i:02d}"
        lane = i % lanes
        programs[name] = {"file": str(path), "bufs": hex(0x30000000 + 0x20000 * i)}
        steps.append({"program": name, "inputs": {"5": last[lane]}, "outputs": {"4": dest}})
        last[lane] = dest
    for name in last:
        emit[name] = name + ".bin"
    return {"programs": programs, "data": data, "steps": steps, "emit": emit}


def digest(output):
    plan, image = output
    h = hashlib.sha256(image)
    h.update(json.dumps(plan, separators=(",", ":")).encode())
    return h.hexdigest()


def matched(base, spec, *, blocks, repeats):
    arms = {"A": base, "B": candidate}
    reference = base.build_plan(spec)
    expected = digest(reference)
    if digest(candidate.build_plan(spec)) != expected:
        raise ValueError("resolved plan or ANCP bytes differ")
    legs = []
    for arm in ORDER * blocks:
        build = arms[arm].build_plan
        t0 = perf_counter_ns()
        for _ in range(repeats):
            result = build(spec)
        elapsed = perf_counter_ns() - t0
        if digest(result) != expected:
            raise ValueError(f"arm {arm} returned different plan bytes")
        legs.append({"arm": arm, "ms_per_plan": elapsed / (1e6 * repeats)})
    p50 = {arm: statistics.median(x["ms_per_plan"] for x in legs if x["arm"] == arm) for arm in arms}
    return {"sha256": expected, "steps": len(spec["steps"]), "slots": len(reference[0]["slots"]),
            "median_ms": p50, "speedup": p50["A"] / p50["B"], "legs": legs}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--baseline", type=Path, required=True)
    ap.add_argument("--base-sha", required=True)
    ap.add_argument("--head-sha", required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--blocks", type=int, default=4)
    ap.add_argument("--repeats", type=int, default=32)
    args = ap.parse_args()
    if min(args.blocks, args.repeats) < 1:
        ap.error("--blocks and --repeats must be positive")
    base = load_base(args.baseline)
    n = candidate.MAX_PROGRAMS
    with TemporaryDirectory(prefix="ancp-abba-") as tmp:
        distinct = [Path(tmp) / f"p{i:02d}.anep" for i in range(n)]
        contents = FIXTURE.read_bytes()
        for path in distinct:
            path.write_bytes(contents)
        workloads = {"chain-shared-pack": spec_for([FIXTURE] * n, lanes=1),
                     "8-lanes-shared-pack": spec_for([FIXTURE] * n, lanes=8),
                     "8-lanes-distinct-files": spec_for(distinct, lanes=8)}
        cases = {name: matched(base, spec, blocks=args.blocks, repeats=args.repeats)
                 for name, spec in workloads.items()}
    args.output.write_text(json.dumps({"base": args.base_sha, "head": args.head_sha,
                                       "order": ORDER * args.blocks, "repeats": args.repeats,
                                       "cases": cases}, indent=2) + "\n")
    print("| H18 plan | Steps / slots | Plan and ANCP parity | Base -> PR (ms/plan) | Reduction |")
    print("|---|---:|---|---:|---:|")
    for name, case in cases.items():
        a, b = (case["median_ms"][arm] for arm in "AB")
        print(f"| {name} | {case['steps']}/{case['slots']} | byte-identical | "
              f"{a:.3f} -> {b:.3f} | {100 * (1 - b / a):.1f}% |")


if __name__ == "__main__":
    main()
