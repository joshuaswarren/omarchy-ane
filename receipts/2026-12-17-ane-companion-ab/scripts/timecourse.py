#!/usr/bin/env python3
"""Median pass time by offset from the window start, per condition, relative to the OFF window median of the same block.

usage: timecourse.py <result.json> <bin_ms> <max_ms>
Every pass is divided by the median pass of the OFF window of its own block, so a value below 1 is faster than OFF. This is
the same normalization as ane_companion_ab.timecourse(), with the bins chosen on the command line.
"""
import json
import statistics as st
import sys
from pathlib import Path

r = json.loads(Path(sys.argv[1]).read_text())
bin_ms, max_ms = int(sys.argv[2]), int(sys.argv[3])
windows = r["windows"]
off = {w["block"]: w["median_ns"] for w in windows if w["cond"] == "OFF" and w["n_pass"] >= 3}
edges = list(range(0, max_ms, bin_ms))
print("bin start (ms):  " + " ".join(f"{e:4d}" for e in edges))
for cond in sorted({w["cond"] for w in windows} - {"OFF"}):
    cells = []
    for lo in edges:
        v = [p / off[w["block"]] for w in windows if w["cond"] == cond and w["block"] in off
             for p, o in zip(w["pass_ns"], w["offset_ns"]) if lo * 1e6 <= o < (lo + bin_ms) * 1e6]
        cells.append(f"{st.median(v):4.2f}" if v else "   -")
    print(f"{cond:16s} " + " ".join(cells))
