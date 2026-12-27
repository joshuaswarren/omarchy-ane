#!/usr/bin/env python3
"""Per-round exec of the legs in a session_load_abba.py result, by arm.

exec_modes.py RESULT.json BLOCKS [SPLIT_MS]

Prints the legs' median exec times, sorted, and a permutation test on the
difference of arm medians: how often a random relabelling of the legs gives a
difference at least as large. With SPLIT_MS it also counts the legs above it.
"""
import json
import random
import statistics
import sys

with open(sys.argv[1]) as fh:
    legs = [r for r in json.load(fh)["legs"] if r["blocks"] == int(sys.argv[2])]
split = float(sys.argv[3]) if len(sys.argv) > 3 else None
arm = {a: sorted(r["round_exec_ms"] for r in legs if r["arm"] == a) for a in "AB"}
for a, v in arm.items():
    print(a, len(v), "median %.3f mean %.3f" % (statistics.median(v), statistics.fmean(v)),
          "" if split is None else f"above {split}: {sum(x > split for x in v)}")
    if len(v) <= 24:
        print("  ", " ".join(f"{x:.2f}" for x in v))


def gap(x, y):
    return statistics.median(y) - statistics.median(x)


seen = gap(arm["A"], arm["B"])
pool = arm["A"] + arm["B"]
rng = random.Random(0)
hits = 0
N = 20000
for _ in range(N):
    rng.shuffle(pool)
    hits += abs(gap(pool[:len(arm["A"])], pool[len(arm["A"]):])) >= abs(seen)
print(f"B - A median {seen:+.3f} ms ({100 * seen / statistics.median(arm['A']):+.2f}%), permutation p = {hits / N:.3f}")
