#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Measure wall-clock latency of one synchronous ANE offload dispatch.

The measured interval starts immediately before fresh flat fp16 host input
tensors are allocated and ends when the blocking ``ane_exec`` ioctl returns.
libane's
submit paths return only after the ANE output is complete, so the headline
``wall_clock_output_completion_ms`` number covers:

    input tensor allocation -> input surface staging -> submit/completion

Program load and warm-up dispatches stay outside the measurement. Output
tensor allocation and readback are outside the completion point by
definition; the report also prints ``host_roundtrip_ms`` for callers that
want the additional host readback cost.

Example:

    make -C libane libane.so
    python3 tools/ane_offload_latency.py \
        fixtures/h13-anec/add/program-0.anec --rounds 25

Use ``--tile-shift 0x9`` for whole-program ANEC containers whose tile counts
are denominated in 512-byte units (libane's default 0xe is the H13 island
container unit). The benchmark serializes device access with the same
/var/tmp/ane-run.lock flock used by the other runtime tools.
"""

import argparse
import json
import os
import statistics
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
QWEN4_TOOLS = ROOT / "tools" / "qwen4"
DEFAULT_LOCK = "/var/tmp/ane-run.lock"


def _ms(seconds):
    return seconds * 1000.0


def validate_surface_sizes(src_sizes, dst_sizes):
    """Refuse an empty or impossible IO table before opening a timing run."""
    if not src_sizes:
        raise ValueError("program has no input surfaces to allocate")
    if not dst_sizes:
        raise ValueError("program has no output surfaces")
    bad = [n for n in [*src_sizes, *dst_sizes] if n <= 0]
    if bad:
        raise ValueError(f"surface sizes must be positive, got {bad}")


def allocate_tensor(nbytes):
    """A freshly allocated flat fp16 host tensor covering one surface."""
    return np.zeros((nbytes + 1) // 2, dtype="<f2")


def measure_offload(prog, src_sizes, dst_sizes, clock=time.perf_counter):
    """Measure one fresh-input synchronous dispatch.

    Returns millisecond fields. ``wall_clock_output_completion_ms`` is the
    required endpoint measurement: the clock starts before input tensor
    allocation and stops immediately when blocking execution completes. The
    roundtrip field continues through output tensor allocation and readback
    so host copy cost remains visible without diluting the dispatch number.
    """
    validate_surface_sizes(src_sizes, dst_sizes)

    start = clock()
    inputs = [allocate_tensor(nbytes) for nbytes in src_sizes]
    allocated = clock()

    prog.send(inputs)
    staged = clock()

    prog.exec_blocking()
    complete = clock()

    outputs = [allocate_tensor(nbytes) for nbytes in dst_sizes]
    prog.read(outputs)
    readback_done = clock()

    return {
        "input_allocation_ms": _ms(allocated - start),
        "input_staging_ms": _ms(staged - allocated),
        "exec_wait_ms": _ms(complete - staged),
        "wall_clock_output_completion_ms": _ms(complete - start),
        "output_allocation_readback_ms": _ms(readback_done - complete),
        "host_roundtrip_ms": _ms(readback_done - start),
    }


def run_benchmark(prog, src_sizes, dst_sizes, rounds, warmup):
    """Run warmups plus `rounds` measured dispatches and return samples."""
    if rounds < 1:
        raise ValueError("rounds must be at least 1")
    if warmup < 0:
        raise ValueError("warmup must be non-negative")
    for _ in range(warmup):
        measure_offload(prog, src_sizes, dst_sizes)
    return [measure_offload(prog, src_sizes, dst_sizes)
            for _ in range(rounds)]


def summarize(samples, key):
    values = [sample[key] for sample in samples]
    return {
        "median": statistics.median(values),
        "mean": statistics.fmean(values),
        "min": min(values),
        "max": max(values),
    }


def report_payload(program, src_sizes, dst_sizes, samples):
    return {
        "program": str(program),
        "unit": "milliseconds",
        "timed_span": "input tensor allocation to ANE output completion",
        "rounds": len(samples),
        "src_surface_bytes": list(src_sizes),
        "dst_surface_bytes": list(dst_sizes),
        "wall_clock_output_completion_ms":
            summarize(samples, "wall_clock_output_completion_ms"),
        "host_roundtrip_ms": summarize(samples, "host_roundtrip_ms"),
        "samples_ms": samples,
    }


def format_report(payload):
    completion = payload["wall_clock_output_completion_ms"]
    roundtrip = payload["host_roundtrip_ms"]
    lines = []
    for index, sample in enumerate(payload["samples_ms"], 1):
        lines.append(
            f"round {index}: "
            f"wall_clock_output_completion_ms="
            f"{sample['wall_clock_output_completion_ms']:.3f} "
            f"(alloc={sample['input_allocation_ms']:.3f} "
            f"staging={sample['input_staging_ms']:.3f} "
            f"exec_wait={sample['exec_wait_ms']:.3f}) "
            f"host_roundtrip_ms={sample['host_roundtrip_ms']:.3f}")
    lines.append(
        "ANE offload latency (input tensor allocation to output completion): "
        f"median {completion['median']:.3f} ms, "
        f"mean {completion['mean']:.3f} ms")
    lines.append(
        "wall_clock_output_completion_ms: "
        f"median={completion['median']:.3f} mean={completion['mean']:.3f} "
        f"min={completion['min']:.3f} max={completion['max']:.3f} "
        f"rounds={payload['rounds']}")
    lines.append(
        "host_roundtrip_ms: "
        f"median={roundtrip['median']:.3f} mean={roundtrip['mean']:.3f} "
        f"min={roundtrip['min']:.3f} max={roundtrip['max']:.3f}")
    return "\n".join(lines)


@contextmanager
def device_lock(path):
    """Hold the fleet-wide ANE device flock, or nothing when path is empty."""
    if not path:
        yield
        return
    import fcntl

    with open(path, "w") as fd:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)


def load_direct_binding(libane=None):
    """Import tools/qwen4/ane_direct.py after applying a libane override."""
    if libane is not None:
        os.environ["ANE_LIBANE"] = str(libane)
    path = str(QWEN4_TOOLS)
    if path not in sys.path:
        sys.path.insert(0, path)
    import ane_direct
    return ane_direct


def parse_args(argv):
    ap = argparse.ArgumentParser(
        description="Measure input-allocation-to-ANE-output-completion latency.")
    ap.add_argument("program", type=Path,
                    help="compiled program accepted by libane (.anec/.hwx/.anep)")
    ap.add_argument("--rounds", type=int, default=20,
                    help="measured dispatches (default: 20)")
    ap.add_argument("--warmup", type=int, default=3,
                    help="untimed warm-up dispatches (default: 3)")
    ap.add_argument("--dev", type=int, default=0,
                    help="accelerator index for libane (default: 0)")
    ap.add_argument("--tile-shift",
                    type=lambda value: int(value, 0), default=None,
                    help="ANEC tile-count unit log2, decimal or hex "
                         "(for example 0x9; default: libane's 0xe)")
    ap.add_argument("--libane", type=Path,
                    help="path to libane.so (default: libane/libane.so or ANE_LIBANE)")
    ap.add_argument("--lock", default=DEFAULT_LOCK,
                    help=f"device flock path (default: {DEFAULT_LOCK})")
    ap.add_argument("--no-lock", action="store_true",
                    help="do not take the device flock")
    ap.add_argument("--json", type=Path,
                    help="also write the complete report as JSON")
    return ap.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if args.rounds < 1:
        print("ane_offload_latency: --rounds must be at least 1", file=sys.stderr)
        return 2
    if args.warmup < 0:
        print("ane_offload_latency: --warmup must be non-negative", file=sys.stderr)
        return 2
    if args.tile_shift is not None and not 1 <= args.tile_shift <= 20:
        print("ane_offload_latency: --tile-shift must be 1..20", file=sys.stderr)
        return 2

    try:
        ane_direct = load_direct_binding(args.libane)
        lock_path = "" if args.no_lock else args.lock
        with device_lock(lock_path):
            kwargs = {"dev": args.dev}
            if args.tile_shift is not None:
                kwargs["tile_shift"] = args.tile_shift
            prog = ane_direct.Prog(args.program, **kwargs)
            try:
                src_sizes, dst_sizes = prog.surface_sizes()
                validate_surface_sizes(src_sizes, dst_sizes)
                samples = run_benchmark(prog, src_sizes, dst_sizes,
                                        args.rounds, args.warmup)
            finally:
                prog.free()
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"ane_offload_latency: error: {exc}", file=sys.stderr)
        return 1

    payload = report_payload(args.program, src_sizes, dst_sizes, samples)
    print(format_report(payload), flush=True)
    if args.json is not None:
        args.json.write_text(json.dumps(payload, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
