#!/usr/bin/env python3
"""Time to finish the first N passes of a burst after an idle gap, pinned against unpinned, from ane_gap_response result files.

Input: result json files in run order, each named NN-<arm>.json with arm U (submitter unpinned) or P (pinned to the fast cluster).
For each gap length: the median over bursts of the time at which pass N ends (the end of its last call, from the burst's start),
per arm, and a run-paired saving: each P run against the mean of the nearest U run before it and after it in run order (an ABBA
order makes those the neighbours), which cancels a slow drift that pooled medians do not.
"""
import argparse
import json
import math
import os
import statistics as st
import sys


class BurstError(Exception):
    pass


def _finite(v):
    """A real, finite number: bools are not numbers, and a JSON whole number past
    the float range makes math.isfinite raise OverflowError - refused like NaN."""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:
        return False


def time_to_n_ms(burst, n_passes, calls_per_pass):
    k = n_passes * calls_per_pass
    if k < 1:
        raise BurstError("gap %s s: need at least one call to time (passes %d, calls per pass %d)"
                         % (burst.get("gap_s"), n_passes, calls_per_pass))
    for name in ("offset_ns", "wall_ns"):
        samples = burst.get(name)
        # A missing or short list refused by name: indexing wall_ns first
        # raised KeyError on a missing key and IndexError when offset_ns
        # was shorter than wall_ns.
        if not isinstance(samples, list) or len(samples) < k:
            have = len(samples) if isinstance(samples, list) else 0
            raise BurstError("gap %s s: %s has only %d calls/samples, need %d for %d passes (%s holds %d)"
                             % (burst.get("gap_s"), name, have, k, n_passes, name, have))
    for name in ("offset_ns", "wall_ns"):
        v = burst[name][k - 1]
        # `v < 0` is False on NaN and json.loads admits Infinity: a non-finite
        # or negative sample used to flow into the medians and savings. A JSON
        # whole number past the float range raised OverflowError out of
        # math.isfinite, which is not a BurstError: the tool ended in a
        # traceback instead of refusing the file.
        if not _finite(v) or v < 0:
            raise BurstError("gap %s s: %s[%d] is %r, need a finite non-negative nanosecond count"
                             % (burst["gap_s"], name, k - 1, v))
    return (burst["offset_ns"][k - 1] + burst["wall_ns"][k - 1]) / 1e6


def _per_gap(result, n_passes):
    pp = result["meta"]["calls_per_pass"]
    out = {}
    for b in result["bursts"]:
        gap = b["gap_s"]
        # `gap_s` keys the per-gap tables and lands in "gap %5.2f s" render
        # lines: a bare NaN or Infinity JSON literal used to become a literal
        # "gap nan s" row with exit 0 (the samples themselves are already
        # refused; the key was not).
        if not _finite(gap) or gap < 0:
            raise BurstError("burst gap_s is %r, need a finite non-negative gap length" % (gap,))
        out.setdefault(gap, []).append(time_to_n_ms(b, n_passes, pp))
    return {g: st.median(v) for g, v in out.items()}


def summarize(runs, n_passes):
    """runs: [(arm, result)] in run order -> {"arms": {arm: {gap: {"median_ms", "n"}}}, "paired": {gap: {...}}}."""
    if not ({"U", "P"} <= {a for a, _ in runs}):
        raise BurstError("need runs of both arms, U and P")
    per_run = [(arm, _per_gap(res, n_passes)) for arm, res in runs]
    arms = {}
    for arm in ("U", "P"):
        gaps = {}
        for a, pg in per_run:
            if a == arm:
                for g, v in pg.items():
                    gaps.setdefault(g, []).append(v)
        arms[arm] = {g: {"median_ms": st.median(v), "n": len(v)} for g, v in gaps.items()}
    paired = {}
    for gap in arms["P"]:
        savings = []
        for i, (a, pg) in enumerate(per_run):
            if a != "P" or gap not in pg:
                continue
            refs = []
            for rng in (range(i - 1, -1, -1), range(i + 1, len(per_run))):
                for j in rng:
                    if per_run[j][0] == "U" and gap in per_run[j][1]:
                        refs.append(per_run[j][1][gap])
                        break
            if pg[gap] <= 0:
                # The mirror hole: an all-zeros pinned run measured nothing,
                # and pairing it printed "saving +100.00 % (pinned faster)".
                raise BurstError("gap %s s: pinned run measures %r ms, nothing to pair against"
                                 % (gap, pg[gap]))
            if refs:
                mean = st.mean(refs)
                if mean <= 0:
                    raise BurstError("gap %s s: neighbouring unpinned runs average %r ms, nothing to pair against"
                                     % (gap, mean))
                savings.append(100 * (1 - pg[gap] / mean))
        if savings:
            paired[gap] = {"n_pairs": len(savings), "saving_pct": st.median(savings),
                           "pinned_faster_in": sum(1 for x in savings if x > 0)}
    return {"n_passes": n_passes, "arms": arms, "paired": paired}


def render(s):
    lines = ["time to finish the first %d passes of a burst (median ms over bursts); saving = pinned against the neighbouring unpinned runs" % s["n_passes"]]
    for gap in sorted(s["paired"]):
        u, p, c = s["arms"]["U"][gap], s["arms"]["P"][gap], s["paired"][gap]
        lines.append("gap %5.2f s  unpinned %8.2f ms (%d)  pinned %8.2f ms (%d)  saving %+6.2f %% (pinned faster in %d of %d runs)" % (
            gap, u["median_ms"], u["n"], p["median_ms"], p["n"], c["saving_pct"], c["pinned_faster_in"], c["n_pairs"]))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--passes", type=int, default=500)
    ap.add_argument("files", nargs="+", help="NN-U.json / NN-P.json in run order")
    a = ap.parse_args(argv)
    runs = []
    for path in a.files:
        arm = os.path.basename(path).rsplit(".", 1)[0].rsplit("-", 1)[1]
        with open(path) as fh:
            runs.append((arm, json.load(fh)))
    try:
        print(render(summarize(runs, a.passes)))
    except BurstError as e:
        print("refused: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
