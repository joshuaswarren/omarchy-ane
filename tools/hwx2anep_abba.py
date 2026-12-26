#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""Compare complete HWX -> ANEP host packing against a base checkout."""

import argparse
import importlib.util
import json
import os
import platform
import statistics
import struct
import tracemalloc
from contextlib import redirect_stderr
from pathlib import Path
from time import perf_counter_ns

import hwx2anep

MIB = 1024 * 1024
FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"


def load_fixture(name):
    path = FIXTURES / name
    return (path / "program-0.hwx").read_bytes(), json.loads((path / "manifest.json").read_text())


def scaled_elu_kern(hwx, size):
    """Grow the real ELU fixture's trailing LUT into a projection-sized payload.

    This keeps the captured task and table shape; the expanded payload is
    synthetic and is never submitted to an ANE device.
    """
    count = struct.unpack_from("<I", hwx, 16)[0]
    cursor = 32
    for _ in range(count):
        cmd, cmd_size = struct.unpack_from("<II", hwx, cursor)
        if cmd == 0x19 and hwx[cursor + 8:cursor + 24].rstrip(b"\0") == b"__KERN_0":
            section = cursor + 72
            assert hwx[section:section + 16].rstrip(b"\0") == b"__kern_0"
            address, old_size, offset = struct.unpack_from("<QQI", hwx, section + 32)
            header = bytearray(hwx[:offset])
            struct.pack_into("<QQQQ", header, cursor + 24, address, size, offset, size)
            struct.pack_into("<Q", header, section + 40, size)
            # Include pointer-looking weights to exercise the non-relocating
            # kern path when the benchmark rebases the const and stream.
            pattern = struct.pack("<I", address) + hwx[offset:offset + old_size]
            return b"".join((header, pattern * (size // len(pattern)), pattern[:size % len(pattern)]))
        cursor += cmd_size
    raise ValueError("the ELU fixture has no kern segment")


def baseline_module(path):
    spec = importlib.util.spec_from_file_location("hwx2anep_before", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def peak_bytes(call):
    tracemalloc.start()
    try:
        result = call()
        return tracemalloc.get_traced_memory()[1], len(result[0])
    finally:
        tracemalloc.stop()


def compare(base, hwx, manifest, rounds, *, rebase):
    opts = {"h18g": True, "iova_base": 0x40000000 if rebase else None}
    calls = (lambda: base.build(hwx, manifest, **opts),
             lambda: hwx2anep.build(hwx, manifest, **opts))
    # Check the full file, tables, padding, kernel payload and plan; not
    # just an output hash or floating-point tolerance. Also warms both.
    assert calls[0]() == calls[1](), "ANEP or relocation plan differs from baseline"
    samples = [[], []]
    for _ in range(rounds):
        for side in (0, 1, 1, 0):
            t0 = perf_counter_ns()
            calls[side]()
            samples[side].append((perf_counter_ns() - t0) / 1e6)
    before, after = map(statistics.median, samples)
    (old_peak, size), (new_peak, _) = map(peak_bytes, calls)
    return {
        "bit_exact": True, "rebase": rebase, "package_bytes": size,
        "before_ms": before, "after_ms": after, "speedup": before / after,
        "before_samples_ms": samples[0], "after_samples_ms": samples[1],
        "before_peak_bytes": old_peak, "after_peak_bytes": new_peak,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True, help="Base SHA's hwx2anep.py")
    parser.add_argument("--sizes-mib", type=int, nargs="+", default=[1, 8, 32])
    parser.add_argument("--rounds", type=int, default=7)
    args = parser.parse_args()
    if args.rounds < 1 or any(not 1 <= mib <= 63 for mib in args.sizes_mib):
        parser.error("rounds must be positive and each kern size must be 1..63 MiB")

    base = baseline_module(args.baseline)
    fixture, manifest = load_fixture("h18-elu")
    # This elementwise capture has no PE-write records to retarget;
    # don't flood CI with the same expected notice on every sample.
    with open(os.devnull, "w") as quiet, redirect_stderr(quiet):
        cases = [{"case": "captured ELU", **compare(base, fixture, manifest, args.rounds, rebase=False)}]
        for mib in args.sizes_mib:
            hwx = scaled_elu_kern(fixture, mib * MIB)
            for rebase in (False, True):
                cases.append({"case": "scaled ELU", "kern_mib": mib,
                              **compare(base, hwx, manifest, args.rounds, rebase=rebase)})
    print(json.dumps({
        "scope": "build() with input already loaded; host-only, no device execution",
        "peak_scope": "tracemalloc peak during one build including the returned package, excluding the input",
        "python": platform.python_version(), "platform": platform.platform(),
        "order": "ABBA", "rounds": args.rounds, "cases": cases,
    }, indent=2))


if __name__ == "__main__":
    main()
