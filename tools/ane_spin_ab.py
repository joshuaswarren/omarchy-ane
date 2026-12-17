#!/usr/bin/env python3
"""Compare ane_wavefront_bench blocks run at different call_spin_us settings on the M6.

Input: block json files in run order, each an ane_wavefront_bench result plus a "spin" key. Output: per setting, the median
single-engine and dual-engine time over its blocks, and a block-paired estimate: each block of a non-baseline setting
against the mean of the nearest baseline block before it and the nearest after it in run order (an ABBA order makes
those the neighbours), which cancels a slow drift that a pooled median would not. A block whose per-engine output digests
differ from the single-engine run is refused.
"""
import argparse
import json
import statistics as st
import sys


class SpinError(Exception):
    pass


def _med_us(block, key):
    return st.median(p[key] for p in block["dual_pairs"]) / 1000.0


def _check(block):
    for eng, v in block.get("dual_parity", {}).items():
        if not v.get("identical"):
            raise SpinError("parity: %s digest differs from its single-engine run (spin %s)" % (eng, block["spin"]))


def _neighbour_ref(blocks, i, base, key):
    refs = []
    for rng in (range(i - 1, -1, -1), range(i + 1, len(blocks))):
        for j in rng:
            if blocks[j]["spin"] == base:
                refs.append(_med_us(blocks[j], key))
                break
    return st.mean(refs) if refs else None


def summarize(blocks, base=512):
    if not any(b["spin"] == base for b in blocks):
        raise SpinError("no baseline blocks at spin %d" % base)
    for b in blocks:
        _check(b)
    arms = {}
    for spin in sorted({b["spin"] for b in blocks}):
        mine = [b for b in blocks if b["spin"] == spin]
        arms[spin] = {
            "n_blocks": len(mine),
            "single_med_us": st.median(_med_us(b, "single_ns") for b in mine),
            "dual_med_us": st.median(_med_us(b, "dual_ns") for b in mine),
        }
        arms[spin]["ratio"] = arms[spin]["single_med_us"] / arms[spin]["dual_med_us"]
    paired = {}
    for spin in arms:
        if spin == base:
            continue
        sp, dp = [], []
        for i, b in enumerate(blocks):
            if b["spin"] != spin:
                continue
            rs, rd = _neighbour_ref(blocks, i, base, "single_ns"), _neighbour_ref(blocks, i, base, "dual_ns")
            if rs is None:
                continue
            sp.append(100 * (_med_us(b, "single_ns") / rs - 1))
            dp.append(100 * (_med_us(b, "dual_ns") / rd - 1))
        paired[spin] = {
            "n_pairs": len(sp),
            "single_pct": st.median(sp),
            "dual_pct": st.median(dp),
            "single_slower_blocks": sum(1 for x in sp if x > 0),
            "dual_slower_blocks": sum(1 for x in dp if x > 0),
        }
    return {"base": base, "arms": arms, "paired": paired}


def render(s):
    lines = ["spin setting (us), median over blocks of the per-block median over pairs"]
    for spin, a in s["arms"].items():
        lines.append("spin %-5d blocks %2d  single %8.1f us  dual %8.1f us  single/dual %.3f" % (
            spin, a["n_blocks"], a["single_med_us"], a["dual_med_us"], a["ratio"]))
    lines.append("paired against the neighbouring spin %d blocks (median over blocks; slower = positive)" % s["base"])
    for spin, p in s["paired"].items():
        lines.append("paired spin %-5d vs %d: single %+6.2f %% (slower in %d/%d)  dual %+6.2f %% (slower in %d/%d)" % (
            spin, s["base"], p["single_pct"], p["single_slower_blocks"], p["n_pairs"],
            p["dual_pct"], p["dual_slower_blocks"], p["n_pairs"]))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--baseline", type=int, default=512)
    ap.add_argument("blocks", nargs="+", help="block json files in run order")
    a = ap.parse_args(argv)
    blocks = []
    for path in a.blocks:
        with open(path) as fh:
            blocks.append(json.load(fh))
    try:
        print(render(summarize(blocks, a.baseline)))
    except SpinError as e:
        print("refused: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
