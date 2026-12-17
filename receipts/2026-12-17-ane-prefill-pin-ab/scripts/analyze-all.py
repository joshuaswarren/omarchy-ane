#!/usr/bin/env python3
"""Every table of this receipt from the raw run directories under data/.

  analyze-all.py <data dir>

*-prefill and *-block directories (runs.txt): paired saving of the per-layer wall (prefill, ms) or the block wall (block, us), the
drivers' busy_ns per job by arm, and whether every output digest is identical (tools/ane_block_pin_ab.py). *-idle directories
(NN-U.json / NN-P.json): time to finish the first 500 passes per gap, run-paired (tools/ane_burst_time.py). U is the before in every
directory (ANE_PIN_FAST=0), P the shipped default of the code in that directory: '-single-cpu' = the single-CPU pin of #852,
'-cluster-' = the fast-cluster mask of this change.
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

data = sys.argv[1]


def per_job(d):
    per = {}
    with open(os.path.join(d, "runs.txt")) as fh:
        for m in re.finditer(r"arm=(\w) rc=0 busy_ns=(\d+) jobs=(\d+)", fh.read()):
            per.setdefault(m.group(1), []).append(int(m.group(2)) / int(m.group(3)) / 1000)
    return ", ".join("{} {:.1f} us".format(a, st.median(v)) for a, v in sorted(per.items()))


def runs_of(name, parse):
    d = os.path.join(data, name)
    return d, bp.load(d, parse=parse)


def staged(name, prefill):
    d, runs = runs_of(name, bp.prefill_ms_per_layer if prefill else bp.wall_us_per_block)
    print("== {} ({} runs)".format(name, len(runs)))
    print(bp.render(bp.summarize(runs), unit="ms" if prefill else "us"))
    print("per run (arm, value): " + " ".join("{} {:.3f}".format(a, v) for a, v, _ in runs))
    print("device busy per job, median over runs: " + per_job(d))
    print("output digests: {} distinct over {} runs ({})".format(len({x for _, _, x in runs}), len(runs), runs[0][2][:16]))
    print()


def idle(name):
    runs = []
    for f in sorted(glob.glob(os.path.join(data, name, "[0-9][0-9]-*.json"))):
        arm = os.path.basename(f).rsplit(".", 1)[0].rsplit("-", 1)[1]
        with open(f) as fh:
            runs.append((arm, json.load(fh)))
    print("== {} ({} runs)".format(name, len(runs)))
    print(bt.render(bt.summarize(runs, 500)))
    print()


for n in sorted(os.listdir(data)):
    if n.endswith("prefill") or "-single-cpu" in n:
        staged(n, True)
    elif n.endswith("block"):
        staged(n, False)
    elif n.endswith("idle"):
        idle(n)
