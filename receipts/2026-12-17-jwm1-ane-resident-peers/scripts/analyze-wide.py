#!/usr/bin/env python3
"""Summarize one wide-abba.sh output directory: per-arm block time, busy per job, digest check.
usage: analyze-wide.py DIR   (DIR holds runs.txt and run<N>-<O|R>.txt)"""
import re
import statistics as st
import sys
from pathlib import Path

d = Path(sys.argv[1])
runs = (d / "runs.txt").read_text()
arm = {}
for m in re.finditer(r"^run (\d+) arm=(\w) rc=(\d+) busy_ns=(\d+) jobs=(\d+)$", runs, re.M):
    arm[int(m[1])] = dict(arm=m[2], rc=int(m[3]), busy=int(m[4]), jobs=int(m[5]))
sha = {int(m[1]): m[2] for m in re.finditer(r"^run (\d+) y_sha256=([0-9a-f]{64})$", runs, re.M)}
for n, a in arm.items():
    t = (d / f"run{n}-{a['arm']}.txt").read_text()
    m = re.search(r"total wall ([\d.]+) ms / (\d+) rounds = ([\d.]+) ms mean .*median block ([\d.]+) ms", t)
    a["mean_ms"] = float(m[1]) / int(m[2])
    a["median_ms"] = float(m[4])
    a["busy_per_job_us"] = a["busy"] / a["jobs"] / 1000
bad = [n for n, a in arm.items() if a["rc"] or sha.get(n) != sha.get(1)]
print(f"runs {len(arm)}  digests identical: {len(set(sha.values())) == 1 and len(sha) == len(arm)}  bad: {bad}")
res = {}
for k in "OR":
    xs = [a for a in arm.values() if a["arm"] == k]
    res[k] = xs
    print(f"arm {k}: n={len(xs)} mean block ms {[round(a['mean_ms'], 3) for a in xs]}  "
          f"avg {st.mean(a['mean_ms'] for a in xs):.3f}  median {st.median(a['mean_ms'] for a in xs):.3f}  "
          f"busy/job us avg {st.mean(a['busy_per_job_us'] for a in xs):.1f}")
o, r = (st.mean(a["mean_ms"] for a in res[k]) for k in "OR")
print(f"R vs O: block time {r / o:.3f}x  ({(1 - r / o) * 100:.1f}% less), speedup {o / r:.3f}x")
lo, hi = max(a["mean_ms"] for a in res["R"]), min(a["mean_ms"] for a in res["O"])
print(f"slowest R run {lo:.3f} ms vs fastest O run {hi:.3f} ms: arms {'do not overlap' if lo < hi else 'OVERLAP'}")
