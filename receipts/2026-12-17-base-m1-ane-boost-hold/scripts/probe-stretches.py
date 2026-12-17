#!/usr/bin/env python3
"""Run lengths of the not-held stretches inside the held span of each freq-probe sample file, and where the hold ended.

  probe-stretches.py <probe dir> [policy]   |   probe-stretches.py --selftest

A policy is held in a sample when scaling_min_freq equals cpuinfo_max_freq. The held span runs from the first to the last held
sample; a not-held stretch is a run of consecutive not-held samples inside it, reported in ms (first not-held sample to the first
held sample after it). freq-probe.py on the host reports only their total number; this script splits that total into stretches
so each can be matched to a gap.
"""
import csv
import glob
import os
import sys


def stretches(rows, pol):
    held = [r[pol + "_min"] == r[pol + "_max"] for r in rows]
    idx = [i for i, h in enumerate(held) if h]
    if not idx:
        return None
    first, last = idx[0], idx[-1]
    t = [int(r["t_ns"]) for r in rows]
    out, i = [], first
    while i <= last:
        if held[i]:
            i += 1
            continue
        j = i
        while not held[j]:
            j += 1
        out.append(round((t[j] - t[i]) / 1e6))
        i = j
    stop_i = next((k for k, r in enumerate(rows) if r["stop"] == "1"), None)
    return {"first_held_ms": round((t[first] - t[0]) / 1e6), "span_ms": round((t[last] - t[first]) / 1e6), "stretches_ms": out,
            "stop_after_first_held_ms": None if stop_i is None else round((t[stop_i] - t[first]) / 1e6),
            "tail_ms": None if stop_i is None else round((t[last] - t[stop_i]) / 1e6)}


def selftest():
    def row(k, held, stop=0):
        return {"t_ns": str(k * 10_000_000), "stop": str(stop), "p_min": "9" if held else "1", "p_max": "9"}
    rows = [row(0, 0), row(1, 1), row(2, 1), row(3, 0), row(4, 0), row(5, 0), row(6, 1), row(7, 1, 1), row(8, 0)]
    r = stretches(rows, "p")
    assert r is not None
    assert r["stretches_ms"] == [30], r       # samples 3-5 not held, the next held sample is 30 ms later
    assert r["first_held_ms"] == 10 and r["span_ms"] == 60 and r["tail_ms"] == 0, r  # held at 1, 2, 6, 7; stop seen at 7
    assert stretches([row(0, 0), row(1, 0)], "p") is None
    print("selftest ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        selftest()
    else:
        pol = sys.argv[2] if len(sys.argv) > 2 else "policy4"
        for f in sorted(glob.glob(os.path.join(sys.argv[1], "*.freq.tsv"))):
            with open(f) as fh:
                rows = list(csv.DictReader(fh, delimiter="\t"))
            print(os.path.basename(f)[: -len(".freq.tsv")], stretches(rows, pol))
