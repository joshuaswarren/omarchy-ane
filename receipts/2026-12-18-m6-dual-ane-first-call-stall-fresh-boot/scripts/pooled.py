#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""The pooled numbers quoted in the README, from the raw results.

usage: pooled.py wake <result.json> [...]     (ane_wake_probe.py results: shares of bursts whose first call is late, by group)
       pooled.py profile <result.json> [...]  (profile-dual.py results: engine 1's first call in the first and in the last dual arm of a block)

A call is late when its wall time minus its reply ns is strictly over LATE_US (100 us), the same threshold ane_wake_probe.py uses.
"""
import json
import statistics as st
import sys

LATE_US = 100.0


def cost_us(wall_ns, reply_ns):
    return (wall_ns - reply_ns) / 1e3


def summarize(costs):
    late = [c for c in costs if c > LATE_US]
    return {"n": len(costs), "share": round(100 * len(late) / len(costs), 1), "late_median_us": round(st.median(late), 1) if late else 0.0}


def wake_tables(records):
    groups = {}
    # a result that ran every cell with and without the stats nodes read is pooled for each setting, never over both
    split = any(r.get("stats") for r in records)

    def add(label, r):
        if split:
            label += ", stats read" if r.get("stats") else ", no stats read"
        groups.setdefault(label, []).append(cost_us(r["wall_ns"][0], r["reply_ns"][0]))
    for r in records:
        band = "gaps 0 and 2 ms" if r["gap_ms"] <= 2 else "gaps 5 ms and up"
        for scope in (f"mode {r['mode']}", "all modes"):
            add(f"{scope}, {band}", r)
        add(f"mode {r['mode']}, engine {r['engine']}, {band}", r)
        if r["gap_ms"] >= 22:
            add(f"mode {r['mode']}, gaps 22 ms and up", r)
    return {label: summarize(costs) for label, costs in groups.items()}


def profile_positions(result):
    first, last = [], []
    for block in result["blocks"]:
        for pos, bucket in ((0, first), (3, last)):
            arm = block[pos]
            bucket.append(cost_us(arm["call_wall_ns"][1][0], arm["call_reply_ns"][1][0]))
    late_last = [c for c in last if c > LATE_US]
    return {"first dual arm": {"late": sum(c > LATE_US for c in first), "n": len(first)},
            "last dual arm": {"late": len(late_last), "n": len(last)},
            "last dual arm late median us": round(st.median(late_last), 1) if late_last else 0.0}


def main(argv):
    kind, paths = argv[1], argv[2:]
    for path in paths:
        with open(path) as fh:
            data = json.load(fh)
        print(path)
        if kind == "wake":
            for label, v in sorted(wake_tables(data["records"]).items()):
                print(f"  {label:46s} n={v['n']:4d}  late {v['share']:5.1f}%  late median {v['late_median_us']:7.1f} us")
        else:
            for label, v in profile_positions(data).items():
                print(f"  engine 1 first call, {label}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
