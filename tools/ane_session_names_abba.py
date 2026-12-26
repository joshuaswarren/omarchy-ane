#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""Compare the actual base/head ane-session resolver on matched host workloads.

Run from a Linux checkout with GCC and libdrm-dev:
    python3 tools/ane_session_names_abba.py --base origin/main

Both arms get identical synthetic registrations and ordered queries. Timed
regions exclude program loading, token parsing, payload copies, and ANE work.
Report raw samples and medians; result parity is mandatory, speed is reported
rather than enforced on shared runners.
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
TOOLS = ROOT / "tools"
LIBANE = ROOT / "libane"
CASES = ((1, 1, 0), (20, 20, 0), (64, 64, 0), (240, 64, 0), (240, 64, 1))
ORDER = "ABBABAABABBA"


def build(out, baseline=None):
    cc = shlex.split(os.environ.get("CC", "gcc"))
    drm = shlex.split(subprocess.check_output(
        ["pkg-config", "--cflags", "libdrm"], text=True, timeout=30))
    defines = [] if baseline is None else [
        "-DANE_SESSION_NAMES_BASELINE", f'-DANE_SESSION_SOURCE="{baseline}"',
    ]
    subprocess.run([
        *cc, "-O3", "-std=gnu99", "-Wall", "-Wextra", "-Werror",
        "-Wdeclaration-after-statement", "-pthread",
        "-I", str(TOOLS), "-I", str(LIBANE), "-I", str(ROOT / "ane/src/uapi/drm"),
        *drm, *defines, "-o", str(out), str(TOOLS / "test_ane_session_names.c"),
        str(TOOLS / "ane_chain_plan.c"),
        *(str(LIBANE / f"{stem}.c") for stem in ("ane", "ane_m2", "ane_v3", "ane_sha256", "ane_h18res")),
        "-lm",
    ], cwd=ROOT, check=True, timeout=180)


def sample(binary):
    rows = []
    for line in subprocess.check_output([binary, "bench"], text=True, timeout=30).splitlines():
        n, depth, mixed, checksum, ns = line.split()
        rows.append(((int(n), int(depth), int(mixed)), int(checksum), float(ns)))
    if tuple(key for key, _, _ in rows) != CASES:
        raise ValueError("unexpected benchmark cases")
    return rows


def compare(binaries):
    samples = {key: {"A": [], "B": []} for key in CASES}
    checksums = {key: checksum for key, checksum, _ in sample(binaries["A"])}
    sample(binaries["B"])  # matched warmup
    for arm in ORDER:
        for key, checksum, ns in sample(binaries[arm]):
            if checksum != checksums[key]:
                raise ValueError(f"lookup parity mismatch in arm {arm}, case {key}")
            samples[key][arm].append(ns)
    rows = []
    for (n, depth, mixed), values in samples.items():
        a, b = statistics.median(values["A"]), statistics.median(values["B"])
        rows.append({
            "programs": n, "queries_per_round": depth,
            "misses_per_round": (depth + 7) // 8 if mixed else 0,
            "lookups_per_sample": (1048576 // depth) * depth,
            "checksum": checksums[n, depth, mixed],
            "baseline_ns_per_lookup": round(a, 3),
            "indexed_ns_per_lookup": round(b, 3),
            "speedup": round(a / b, 3),
            "raw_ns_per_lookup": values,
        })
    return rows


def git(*args, text=True):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=text, timeout=30)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="git revision with the linear resolver")
    args = parser.parse_args()
    base = git("rev-parse", "--verify", "--end-of-options", f"{args.base}^{{commit}}").strip()
    with tempfile.TemporaryDirectory(prefix="ane-session-names-") as tmp:
        work = Path(tmp)
        source = work / "ane-session-base.c"
        source.write_bytes(git("show", f"{base}:tools/ane-session.c", text=False))
        binaries = {"A": work / "base", "B": work / "head"}
        build(binaries["A"], source)
        build(binaries["B"])
        parity = subprocess.check_output([binaries["B"]], text=True, timeout=30).strip()
        print(json.dumps({
            "base": base, "tested_tree": git("rev-parse", "HEAD").strip(),
            "order": ORDER, "unit_test": parity, "cases": compare(binaries),
        }, indent=2))


if __name__ == "__main__":
    main()
