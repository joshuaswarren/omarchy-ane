#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""Where the host time of a profile-dual.py result sits: the first call of each arm's thread against every later call.

usage: call-overhead.py result.json [result.json ...]

For each arm type (S: 32 serial calls on engine 0; D: one thread per engine, 16 calls each) and for the first call of a thread against
its other calls: the median and the mean of (call wall - call reply ns), in us, and what the first calls add to an arm's host time.
Host time of an arm here is the wall time minus the busiest engine's busy time, as in analyze-regimes.py.
"""
import json
import statistics as st
import sys


def overheads(result):
    first = {"S": [], "D": []}
    rest = {"S": [], "D": []}
    for block in result["blocks"]:
        for arm in block:
            for walls, replies in zip(arm["call_wall_ns"], arm["call_reply_ns"]):
                if not walls:
                    continue
                first[arm["arm"]].append((walls[0] - replies[0]) / 1e3)
                rest[arm["arm"]] += [(w - r) / 1e3 for w, r in zip(walls[1:], replies[1:])]
    return first, rest


def host_per_arm(result):
    out = {"S": [], "D": []}
    for block in result["blocks"]:
        for arm in block:
            out[arm["arm"]].append((arm["wall_ns"] - max(arm["busy_ns"])) / 1e3)
    return out


def report(path):
    with open(path) as fh:
        res = json.load(fh)
    first, rest = overheads(res)
    host = host_per_arm(res)
    print(path)
    for t in ("S", "D"):
        f, r = first[t], rest[t]
        print(f"  {t}: first call of a thread: median {st.median(f):.1f} us, mean {st.mean(f):.1f} us (n={len(f)}); "
              f"later calls: median {st.median(r):.1f} us, mean {st.mean(r):.1f} us (n={len(r)}); "
              f"arm host time (wall - busiest engine busy): median {st.median(host[t]):.0f} us")
    return 0


if __name__ == "__main__":
    for p in sys.argv[1:]:
        report(p)
