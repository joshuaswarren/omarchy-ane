#!/usr/bin/env python3
"""Every burst's time to finish the first N passes, by arm and gap, from the NN-<arm>.json files of one run directory.

  per-burst.py <run dir> [passes]
"""
import glob
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "tools"))
import ane_burst_time as bt  # noqa: E402

d = sys.argv[1]
n = int(sys.argv[2]) if len(sys.argv) > 2 else 500
cells = {}
for path in sorted(glob.glob(os.path.join(d, "[0-9][0-9]-*.json"))):
    arm = os.path.basename(path).rsplit(".", 1)[0].rsplit("-", 1)[1]
    with open(path) as fh:
        res = json.load(fh)
    pp = res["meta"]["calls_per_pass"]
    for b in res["bursts"]:
        cells.setdefault((b["gap_s"], arm), []).append(bt.time_to_n_ms(b, n, pp))
for (gap, arm), v in sorted(cells.items()):
    print("gap {:5.2f} s  {}  n={}  min {:7.2f}  max {:7.2f}  all: {}".format(gap, arm, len(v), min(v), max(v), " ".join("%.1f" % x for x in v)))
