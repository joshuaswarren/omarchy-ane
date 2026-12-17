#!/usr/bin/env python3
"""Does the fast per-call state (about 280 us per call, 9 ms for 32 calls, against 330 to 360 us) depend on call_spin_us?

  fast-state.py <sweep dir> [threshold_us_per_call]   |   fast-state.py --selftest

Per setting: blocks with at least one single-arm pair under the threshold (default 306 us per call over 32 calls), the number
of such pairs, and a two-sided Fisher exact test on the blocks-with-a-fast-pair counts between the first two settings.
"""
import glob
import json
import os
import sys
from math import comb

CALLS = 32


def fisher_two_sided(a, b, c, d):
    """2x2 [[a, b], [c, d]], exact two-sided p (sum of tables at most as probable as the observed one)."""
    n1, n2, k = a + b, c + d, a + c
    tot = comb(n1 + n2, k)

    def p(x):
        return comb(n1, x) * comb(n2, k - x) / tot
    obs = p(a)
    return min(1.0, sum(p(x) for x in range(max(0, k - n2), min(n1, k) + 1) if p(x) <= obs * (1 + 1e-9)))


def per_setting(blocks, thr_us):
    out = {}
    for spin, d in blocks:
        fast = sum(1 for p in d["dual_pairs"] if p["single_ns"] / 1000 / CALLS < thr_us)
        s = out.setdefault(spin, {"blocks": 0, "blocks_with_fast": 0, "fast_pairs": 0, "pairs": 0})
        s["blocks"] += 1
        s["blocks_with_fast"] += fast > 0
        s["fast_pairs"] += fast
        s["pairs"] += len(d["dual_pairs"])
    return out


def render(res):
    keys = sorted(res, reverse=True)
    lines = ["spin   blocks  blocks with a fast pair  fast pairs / pairs"]
    for k in keys:
        r = res[k]
        lines.append("%-6d %6d %12d %18d / %d" % (k, r["blocks"], r["blocks_with_fast"], r["fast_pairs"], r["pairs"]))
    if len(keys) >= 2:
        a = res[keys[0]]
        bw = sum(res[k]["blocks_with_fast"] for k in keys[1:])
        bn = sum(res[k]["blocks"] for k in keys[1:])
        p = fisher_two_sided(a["blocks_with_fast"], a["blocks"] - a["blocks_with_fast"], bw, bn - bw)
        lines.append("Fisher exact two-sided on blocks with a fast pair, spin %d (%d of %d) vs all other settings pooled (%d of %d): p = %.4f" % (
            keys[0], a["blocks_with_fast"], a["blocks"], bw, bn, p))
    return "\n".join(lines)


def selftest():
    assert abs(fisher_two_sided(2, 2, 0, 8) - 6 / 66) < 1e-9, fisher_two_sided(2, 2, 0, 8)  # C(4,2)/C(12,2)
    assert fisher_two_sided(3, 3, 3, 3) == 1.0
    def blk(ns):
        return {"dual_pairs": [{"single_ns": n} for n in ns]}
    r = per_setting([(512, blk([9_000_000, 11_000_000])), (0, blk([11_000_000]))], 306)
    assert r[512]["fast_pairs"] == 1 and r[512]["blocks_with_fast"] == 1 and r[0]["blocks_with_fast"] == 0, r
    print("selftest ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        selftest()
    else:
        files = sorted(glob.glob(os.path.join(sys.argv[1], "[0-9][0-9]-*.json")))
        data = []
        for f in files:
            with open(f) as fh:
                d = json.load(fh)
            data.append((d["spin"], d))
        print(render(per_setting(data, float(sys.argv[2]) if len(sys.argv) > 2 else 306)))
