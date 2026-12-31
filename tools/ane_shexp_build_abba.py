#!/usr/bin/env python3
"""Base/head ABBA for real MIL and BLOBFILE emission, with external compiler calls stubbed."""

import argparse
import hashlib
import importlib.util
import io
import json
import statistics
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from time import perf_counter_ns
from unittest.mock import patch

import numpy as np

import ane_shexp_build as candidate

ORDER = "ABBA"


def load_baseline(path):
    spec = importlib.util.spec_from_file_location("_baseline_shexp_build", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fixture(root):
    rng = np.random.default_rng(278)
    for role, path in candidate.weight_paths(root, 0).items():
        w = (rng.standard_normal(candidate.MEASURED_SHAPES[role]) * 0.125).astype(np.float16)
        np.save(path, w)
    for name in ("mil-hwxc", "hwx2anep.py"):
        (root / name).write_text(f"external stub: {name}\n")


def leg(module, root, legacy):
    # A fresh directory for both arms; hashing/assertions and cleanup are untimed.
    with tempfile.TemporaryDirectory(dir=root, prefix="leg-") as tmp:
        out = Path(tmp)
        argv = ["ane_shexp_build.py", "--rows", "8", "--npy", str(root), "--out", tmp,
                "--milc", str(root / "mil-hwxc"), "--hwx2anep", str(root / "hwx2anep.py")]
        if legacy:
            argv.append("--legacy-tiles")

        def run(cmd, **kwargs):
            if "--print-plan" in cmd:
                base = cmd[cmd.index("--iova-base") + 1]
                return module.subprocess.CompletedProcess(cmd, 0, stdout=(
                    "const IOVA     0x1280 (copy at +0x280 in the text region)\n"
                    f"retain opts    iova_bufs={base} iova_text=0x1000 iova_kern=0x2000 kern_slot=1\n"))

        with (patch.object(sys, "argv", argv), patch.object(module.subprocess, "run", side_effect=run),
              redirect_stdout(io.StringIO())):
            start = perf_counter_ns()
            module.main()
            elapsed = perf_counter_ns() - start
        digest = hashlib.sha256()
        files = sorted(out.rglob("*"))
        counts = {"matmul": 0, "weight_bytes": 0, "programs": 0}
        for p in files:
            if not p.is_file():
                continue
            digest.update(str(p.relative_to(out)).encode() + b"\0")
            data = p.read_bytes()
            digest.update(data)
            if p.suffix == ".mil":
                counts["matmul"] += data.count(b" = matmul(")
                counts["programs"] += 1
            if p.name == "weights.bin":
                counts["weight_bytes"] += len(data) - 128
        return {"ms": elapsed / 1e6, "sha256": digest.hexdigest(), **counts}


def compare(base, root, blocks):
    arms = {"A": base, "B": candidate}
    cases = []
    for name, legacy, programs in (("fused", False, 4), ("legacy", True, 48)):
        # Equal warmup on the same input weights. Gate bit parity before time.
        first = leg(base, root, legacy)
        second = leg(candidate, root, legacy)
        if first["sha256"] != second["sha256"]:
            raise ValueError(f"{name}: emitted MIL/BLOBFILE or spec bytes differ")
        legs = [{"arm": arm, **leg(arms[arm], root, legacy)} for arm in ORDER * blocks]
        if any(x["sha256"] != first["sha256"] or x["matmul"] != programs or x["programs"] != programs for x in legs):
            raise ValueError(f"{name}: timed leg did not emit the same program set")
        med = {arm: statistics.median(x["ms"] for x in legs if x["arm"] == arm) for arm in arms}
        cases.append({"layout": name, "programs": programs, "matmul": programs,
                      "sha256": first["sha256"], "median_ms": med, "legs": legs})
    return cases


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--baseline", type=Path, required=True)
    ap.add_argument("--base-sha", required=True)
    ap.add_argument("--head-sha", required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--blocks", type=int, default=5)
    args = ap.parse_args()
    if args.blocks < 1:
        ap.error("--blocks must be positive")
    baseline = load_baseline(args.baseline)
    with tempfile.TemporaryDirectory(prefix="shexp-build-") as tmp:
        root = Path(tmp)
        fixture(root)
        cases = compare(baseline, root, args.blocks)
    args.output.write_text(json.dumps({"base": args.base_sha, "head": args.head_sha,
                                       "order": ORDER * args.blocks, "cases": cases}, indent=2) + "\n")
    print("| Layout | Matmuls base / head | Exact output | Base -> PR (ms) | Reduction |")
    print("|---|---:|---|---:|---:|")
    for case in cases:
        a, b = (case["median_ms"][arm] for arm in "AB")
        n = case["matmul"]
        print(f"| {case['layout']} | {n} / {n} | yes | {a:.2f} -> {b:.2f} | {100 * (1 - b / a):.1f}% |")


if __name__ == "__main__":
    main()
