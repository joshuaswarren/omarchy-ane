#!/usr/bin/env python3
"""Matched ABBA benchmark harness for tools/kern_repack.py.

Compares three implementations on identical kern blobs and dense weight
matrices while asserting byte-for-byte SHA-256 parity on every timed width:

  - scalar:        original Python dict + struct.pack_into loop (`repack_scalar`)
  - vectorized:    default-on zero-copy NumPy scatter (`repack`)
  - compiled_plan: pre-compiled `RepackPlan.apply` amortized over repeated repacks

Usage:
  python3 tools/kern_repack_bench.py --widths 256,1024,4096 --reps 5 --json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kern_repack  # noqa: E402


def _make_workload(width: int, seed: int = 0) -> tuple[bytes, np.ndarray, dict[int, list[int]]]:
    rng = np.random.RandomState(seed)
    # Non-contiguous stride across columns to mirror real matvec read maps.
    stride_fp16 = 80
    n_fp32 = width * (stride_fp16 // 2) + 64
    base_blob = rng.randn(n_fp32).astype("<f4").tobytes()
    weights = rng.randn(32, width).astype(np.float32)
    positions = kern_repack.stride2_map(lambda c: stride_fp16 * c, width)
    return base_blob, weights, positions


def _sha256(buf: bytes | bytearray) -> str:
    return hashlib.sha256(buf).hexdigest()


def run_benchmark(
    widths: tuple[int, ...] = (256, 1024, 4096),
    reps: int = 5,
    seed: int = 0,
) -> dict:
    """Run interleaved ABBA timings and exact byte-parity verification."""
    if reps < 1:
        raise ValueError(f"reps must be >= 1, got {reps!r}")
    rows = []
    all_parity_ok = True
    for width in widths:
        if width < 1:
            raise ValueError(f"width must be >= 1, got {width!r}")
        base_blob, weights, positions = _make_workload(width, seed=seed)
        plan = kern_repack.compile_plan(
            positions, n_bytes=len(base_blob), width=width)

        # Bit-exact parity gate before timing.
        b_scalar = bytearray(base_blob)
        b_vec = bytearray(base_blob)
        b_plan = bytearray(base_blob)
        _, n_scalar = kern_repack.repack_scalar(b_scalar, weights, positions)
        _, n_vec = kern_repack.repack(b_vec, weights, positions)
        _, n_plan = plan.apply(b_plan, weights)
        h_scalar, h_vec, h_plan = _sha256(b_scalar), _sha256(b_vec), _sha256(b_plan)
        parity_ok = (
            h_scalar == h_vec == h_plan
            and n_scalar == n_vec == n_plan
        )
        all_parity_ok = all_parity_ok and parity_ok

        # Interleaved ABBA schedule: scalar -> vectorized -> plan -> plan -> vectorized -> scalar.
        t_scalar: list[float] = []
        t_vec: list[float] = []
        t_plan: list[float] = []

        buf_s = bytearray(base_blob)
        buf_v = bytearray(base_blob)
        buf_p = bytearray(base_blob)

        def _time_scalar() -> float:
            t0 = time.perf_counter()
            kern_repack.repack_scalar(buf_s, weights, positions)
            return (time.perf_counter() - t0) * 1000.0

        def _time_vec() -> float:
            t0 = time.perf_counter()
            kern_repack.repack(buf_v, weights, positions)
            return (time.perf_counter() - t0) * 1000.0

        def _time_plan() -> float:
            t0 = time.perf_counter()
            plan.apply(buf_p, weights)
            return (time.perf_counter() - t0) * 1000.0

        for _ in range(reps):
            t_scalar.append(_time_scalar())
            t_vec.append(_time_vec())
            t_plan.append(_time_plan())
            t_plan.append(_time_plan())
            t_vec.append(_time_vec())
            t_scalar.append(_time_scalar())

        med_scalar = statistics.median(t_scalar)
        med_vec = statistics.median(t_vec)
        med_plan = statistics.median(t_plan)
        rows.append({
            "width": width,
            "words": n_scalar,
            "parity_ok": parity_ok,
            "sha256": h_scalar,
            "scalar_ms": round(med_scalar, 4),
            "vectorized_ms": round(med_vec, 4),
            "compiled_plan_ms": round(med_plan, 4),
            "vectorized_speedup": round(med_scalar / med_vec, 2) if med_vec > 0 else 0.0,
            "compiled_speedup": round(med_scalar / med_plan, 2) if med_plan > 0 else 0.0,
        })

    return {
        "schema": "omarchy-ane/kern-repack-abba/v1",
        "reps_per_arm": reps * 2,
        "parity_ok": all_parity_ok,
        "rows": rows,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--widths", default="256,1024,4096",
                    help="comma-separated column widths to benchmark")
    ap.add_argument("--reps", type=int, default=5,
                    help="ABBA rounds per width (each round runs 2 reps/arm)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--json", action="store_true", dest="as_json",
                    help="emit machine-readable JSON")
    args = ap.parse_args(argv)
    widths = tuple(int(w.strip()) for w in args.widths.split(",") if w.strip())
    report = run_benchmark(widths=widths, reps=args.reps, seed=args.seed)
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        for row in report["rows"]:
            print(
                f"C={row['width']:4d} ({row['words']:6d} words) "
                f"scalar={row['scalar_ms']:7.3f}ms  "
                f"vec={row['vectorized_ms']:6.3f}ms ({row['vectorized_speedup']:5.1f}x)  "
                f"plan={row['compiled_plan_ms']:6.3f}ms ({row['compiled_speedup']:5.1f}x)  "
                f"parity={'OK' if row['parity_ok'] else 'FAIL'}"
            )
    return 0 if report["parity_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
