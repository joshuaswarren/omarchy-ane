#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""Benchmark actual libane M2 EXEC_LIST marshaling with a fake ioctl.

    python3 tools/ane_m2_exec_list_abba.py --base origin/main

Linux GCC and libdrm-dev are needed. Both arms use identical fixtures,
flags, and fake ioctl, with the CPU latency hold disabled. Timings are
host-side only and exclude ANE execution and kernel ioctl handling.
"""
import argparse
import json
import os
import shlex
import statistics
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIBANE = ROOT / "libane"
CASES = ((1, 2), (4, 15), (8, 31), (16, 64), (16, 128))
ORDER = "ABBABAABABBA"


def build(output, baseline=None):
    cc = shlex.split(os.environ.get("CC", "gcc"))
    drm = shlex.split(subprocess.check_output(
        ["pkg-config", "--cflags", "libdrm"], text=True, timeout=30))
    defines = [] if baseline is None else [f'-DANE_M2_SOURCE="{baseline}"']
    subprocess.run([
        *cc, "-O3", "-std=gnu99", "-Wall", "-Wextra", "-Werror",
        "-Wdeclaration-after-statement", "-pthread",
        "-I", str(LIBANE), "-I", str(ROOT / "ane/src/uapi/drm"), *drm, *defines,
        "-Wl,--wrap=ioctl,--wrap=malloc,--wrap=calloc",
        "-o", str(output), str(ROOT / "tools/test_ane_m2_exec_list.c"),
        *(str(LIBANE / f"{stem}.c") for stem in ("ane", "ane_v3", "ane_sha256", "ane_h18res")),
        "-lm",
    ], cwd=ROOT, check=True, timeout=180)


def run(binary, *args):
    return subprocess.check_output(
        [binary, *args], text=True, timeout=30,
        env={**os.environ, "ANE_CPU_LATENCY_HOLD_MS": "0"},
    ).strip()


def sample(binary):
    rows = []
    for line in run(binary, "bench").splitlines():
        n, count, allocations, checksum, ns = line.split()
        rows.append(((int(n), int(count)), int(allocations), int(checksum), float(ns)))
    if tuple(key for key, *_ in rows) != CASES:
        raise ValueError("unexpected benchmark cases")
    return rows


def compare(binaries):
    samples = {key: {"A": [], "B": []} for key in CASES}
    control = {key: checksum for key, _, checksum, _ in sample(binaries["A"])}
    sample(binaries["B"])
    allocs = {}
    for arm in ORDER:
        for key, allocations, checksum, ns in sample(binaries[arm]):
            if checksum != control[key]:
                raise ValueError(f"timed ioctl parity mismatch: arm {arm}, case {key}")
            if allocs.setdefault((key, arm), allocations) != allocations:
                raise ValueError(f"unstable allocation count: arm {arm}, case {key}")
            samples[key][arm].append(ns)
    results = []
    for (n, count), values in samples.items():
        a, b = statistics.median(values["A"]), statistics.median(values["B"])
        results.append({
            "programs": n, "io_descriptors": count, "lists_per_sample": 200000,
            "checksum": control[n, count], "base_heap_allocations": allocs[(n, count), "A"],
            "head_heap_allocations": allocs[(n, count), "B"],
            "base_ns_per_list": round(a, 3), "head_ns_per_list": round(b, 3),
            "speedup": round(a / b, 3), "raw_ns_per_list": values,
        })
    return results


def git(*args, text=True):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=text, timeout=30)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="git revision before inline EXEC_LIST storage")
    args = parser.parse_args()
    base = git("rev-parse", "--verify", "--end-of-options", f"{args.base}^{{commit}}").strip()
    with tempfile.TemporaryDirectory(prefix="ane-m2-exec-list-") as tmp:
        work = Path(tmp)
        source = work / "ane_m2_base.c"
        source.write_bytes(git("show", f"{base}:libane/ane_m2.c", text=False))
        binaries = {"A": work / "base", "B": work / "head"}
        build(binaries["A"], source)
        build(binaries["B"])
        print(json.dumps({
            "base": base, "tested_tree": git("rev-parse", "HEAD").strip(),
            "order": ORDER, "parity": {arm: run(exe) for arm, exe in binaries.items()},
            "cases": compare(binaries),
        }, indent=2))


if __name__ == "__main__":
    main()
