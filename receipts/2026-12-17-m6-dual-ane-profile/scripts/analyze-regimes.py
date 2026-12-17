#!/usr/bin/env python3
"""Split a profile-dual.py result at the last arm whose device time per job is at or above SLOW_US, and report each side.

usage: analyze-regimes.py result.json [slow_us=285]
The split is chosen after looking at the data (device time per job is bimodal), so the two sides are a description, not a test.
"""
import json
import statistics as st
import sys


def per_job(arm, e=0):
    return arm["busy_ns"][e] / arm["jobs"][e] / 1e3


def side(name, blocks):
    if not blocks:
        print(f"{name}: no blocks")
        return
    s = [a for b in blocks for a in (b[1], b[2])]
    d = [a for b in blocks for a in (b[0], b[3])]
    ratio = [st.mean(a["wall_ns"] for a in (b[1], b[2])) / st.mean(a["wall_ns"] for a in (b[0], b[3])) for b in blocks]
    sw, dw = st.mean(a["wall_ns"] for a in s) / 1e3, st.mean(a["wall_ns"] for a in d) / 1e3
    sb = st.mean(a["busy_ns"][0] for a in s) / 1e3
    db = [st.mean(a["busy_ns"][e] for a in d) / 1e3 for e in (0, 1)]
    print(f"{name}: {len(blocks)} blocks")
    print(f"  device per job: single {st.mean(per_job(a) for a in s):.1f} us, dual engine 0 {st.mean(per_job(a, 0) for a in d):.1f} us, "
          f"dual engine 1 {st.mean(per_job(a, 1) for a in d):.1f} us")
    print(f"  single wall {sw:.0f} us (host {sw - sb:.0f} us, {100 * (sw - sb) / sw:.1f}%); "
          f"dual wall {dw:.0f} us (host over busiest engine {dw - max(db):.0f} us, {100 * (dw - max(db)) / dw:.1f}%)")
    print(f"  dual over single, per-block median {st.median(ratio):.3f}, range {min(ratio):.3f} to {max(ratio):.3f}")


def main():
    res = json.load(open(sys.argv[1]))
    slow = float(sys.argv[2]) if len(sys.argv) > 2 else 285.0
    blocks = res["blocks"]
    last_slow = -1
    for i, b in enumerate(blocks):
        if any(per_job(a, e) >= slow for a in b for e in range(2) if a["jobs"][e]):
            last_slow = i
    print(f"arms with device time per job >= {slow:.0f} us counted slow; last block holding one: {last_slow} of {len(blocks)}")
    elapsed = 0.0
    for b in blocks[:last_slow + 1]:
        elapsed += sum(a["wall_ns"] for a in b) / 1e6
    print(f"time spent in blocks up to and including it: {elapsed:.0f} ms")
    side("before the last slow arm", blocks[:last_slow + 1])
    side("after it", blocks[last_slow + 1:])
    flips = sum((per_job(a) >= slow) != (per_job(b2) >= slow) for blk in blocks[:last_slow + 1] for a, b2 in zip(blk, blk[1:]))
    print(f"slow/fast changes between neighbouring arms inside a block, before the split: {flips}")


if __name__ == "__main__":
    main()
