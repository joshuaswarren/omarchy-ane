#!/usr/bin/env python3
"""Every table of this receipt from the raw run directories under data/.

  analyze-all.py <data dir>          (run from anywhere; needs tools/ of this repo two levels above the receipt)

Idle-gap directories (NN-U.json / NN-P.json): time to finish the first 500 passes per gap, run-paired (tools/ane_burst_time.py),
and for the base M1 the share of pinned and unpinned first-50-ms passes on the slow cluster (the M1 Max is left out: its two
performance policies tie at 3228 MHz and the tie-break labels one of them 'slow'). Block directories (runs.txt): block wall per
run and the paired saving (tools/ane_block_pin_ab.py), the drivers' busy_ns per job by arm, and whether every output digest is
identical. U is the before in every directory except base-m1-optin (taken with the opt-in code: U = environment untouched,
P = ANE_PIN_FAST=1) and m1max-pincpu (U = unpinned, P = the gap tool's --pin-cpu).
"""
import glob
import json
import os
import re
import statistics as st
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))
import ane_block_pin_ab as bp
import ane_burst_time as bt
import ane_gap_response as g

data = sys.argv[1]


def idle(name):
    files = sorted(glob.glob(os.path.join(data, name, "[0-9][0-9]-*.json")))
    runs = []
    for f in files:
        arm = os.path.basename(f).rsplit(".", 1)[0].rsplit("-", 1)[1]
        with open(f) as fh:
            runs.append((arm, json.load(fh)))
    print("== {} ({} runs)".format(name, len(runs)))
    print(bt.render(bt.summarize(runs, 500)))
    cells = {}
    for arm, res in runs:
        pp = res["meta"]["calls_per_pass"]
        for b in res["bursts"]:
            t = bt.time_to_n_ms(b, 500, pp)
            c = cells.setdefault((arm, b["gap_s"]), {"t": [], "slow": []})
            c["t"].append(t)
            if name.startswith("base-m1"):
                c["slow"].append(g.cluster_view(b, res["clusters"], pp)[0]["share"]["slow"])
    for (arm, gap), c in sorted(cells.items()):
        extra = "" if not c["slow"] else "  over 200 ms: {} of {}  slow-cluster share of first-50-ms passes (median) {:3.0f} %".format(
            sum(1 for x in c["t"] if x > 200), len(c["t"]), 100 * st.median(c["slow"]))
        print("  arm {} gap {:4.1f} s  bursts {}  min {:7.2f}  max {:7.2f}{}".format(arm, gap, len(c["t"]), min(c["t"]), max(c["t"]), extra))
    print()


def block(name):
    d = os.path.join(data, name)
    runs = bp.load(d)
    print("== {} ({} runs)".format(name, len(runs)))
    print(bp.render(bp.summarize(runs)))
    text = open(os.path.join(d, "runs.txt")).read()
    per = {}
    for m in re.finditer(r"arm=(\w) rc=0 busy_ns=(\d+) jobs=(\d+)", text):
        per.setdefault(m.group(1), []).append(int(m.group(2)) / int(m.group(3)) / 1000)
    print("device busy per job, median over runs: " + ", ".join("{} {:.1f} us".format(a, st.median(v)) for a, v in sorted(per.items())))
    print("per run (arm, block wall us): " + " ".join("{} {:.1f}".format(a, w) for a, w, _ in runs))
    print("output digests: {} distinct over {} runs ({})".format(len({x for _, _, x in runs}), len(runs), runs[0][2][:16]))
    print()


for n in ("base-m1-optin", "base-m1-default-a", "base-m1-default-b", "m1max-default-a", "m1max-default-b", "m1max-pincpu"):
    idle(n)
for n in ("base-m1-block-a", "base-m1-block-b", "m1max-block-a", "m1max-block-b"):
    block(n)
