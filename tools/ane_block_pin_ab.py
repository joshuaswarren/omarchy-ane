#!/usr/bin/env python3
"""S=128 Qwen4 MLP block runs with the submitter thread pin on (P) against off (U, ANE_PIN_FAST=0), run-paired.

Input: runs.txt written by run-block-pin.sh next to run<N>-<arm>.txt files (the session_wide_block.py output of each run).
Each run's value is its total wall over its rounds (us per block). Each P run is compared with the mean of the nearest U runs
before and after it in run order (an ABBA order makes those the neighbours). A run whose output digest differs from the first
run's is refused.

  ane_block_pin_ab.py <run dir>
"""
import re
import statistics as st
import sys
from pathlib import Path

WALL = re.compile(r"total wall ([\d.]+) ms / (\d+) rounds")


class BlockError(Exception):
    pass


def wall_us_per_block(text):
    m = WALL.search(text)
    if not m:
        raise BlockError("no total wall line in the run output")
    return float(m.group(1)) * 1000.0 / int(m.group(2))


def summarize(runs):
    """runs: [(arm, us per block, digest)] in run order."""
    if not ({"U", "P"} <= {a for a, _, _ in runs}):
        raise BlockError("need runs of both arms, U and P")
    ref = runs[0][2]
    for i, (_, _, d) in enumerate(runs):
        if d != ref:
            raise BlockError("digest of run %d differs from run 1" % (i + 1))
    med = {arm: st.median(v for a, v, _ in runs if a == arm) for arm in ("U", "P")}
    pcts = []
    for i, (a, v, _) in enumerate(runs):
        if a != "P":
            continue
        refs = []
        for rng in (range(i - 1, -1, -1), range(i + 1, len(runs))):
            for j in rng:
                if runs[j][0] == "U":
                    refs.append(runs[j][1])
                    break
        if refs:
            pcts.append(100 * (1 - v / st.mean(refs)))
    return {"median_us": med, "saving_pct": st.median(pcts), "pairs_pct": pcts, "n_pairs": len(pcts),
            "pinned_faster_in": sum(1 for x in pcts if x > 0)}


def load(directory):
    d = Path(directory)
    runs = []
    digests = dict(re.findall(r"^run (\d+) y_sha256=(\w+)", (d / "runs.txt").read_text(), re.M))
    for m in re.finditer(r"^run (\d+) arm=(\w) rc=(\d+)", (d / "runs.txt").read_text(), re.M):
        n, arm, rc = m.group(1), m.group(2), int(m.group(3))
        if rc != 0:
            raise BlockError("run %s rc=%d" % (n, rc))
        runs.append((arm, wall_us_per_block((d / ("run%s-%s.txt" % (n, arm))).read_text()), digests[n]))
    return runs


def render(s):
    return ("block wall, median over runs: pin off %.1f us, pin on %.1f us\n"
            "pin on faster by %+.2f %% (median over %d paired runs, positive = pin on faster; faster in %d of %d)\n"
            "per paired run: %s %%" % (
                s["median_us"]["U"], s["median_us"]["P"], s["saving_pct"], s["n_pairs"], s["pinned_faster_in"], s["n_pairs"],
                " ".join("%+.2f" % x for x in s["pairs_pct"])))


if __name__ == "__main__":
    try:
        print(render(summarize(load(sys.argv[1]))))
    except BlockError as e:
        print("refused: %s" % e, file=sys.stderr)
        sys.exit(1)
