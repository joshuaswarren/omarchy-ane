#!/usr/bin/env python3
"""Share of passes on the slow cpufreq cluster in the first 50 ms and first 200 ms of every burst, by arm (U or P) and gap, from
the NN-<arm>.json files of one run directory (recorded with --record-cpu), and the burst counts above 200 ms to finish 500 passes.

  placement.py <run dir>
"""
import glob
import json
import os
import statistics as st
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "tools"))
import ane_burst_time as bt
import ane_gap_response as g

cells = {}
for path in sorted(glob.glob(os.path.join(sys.argv[1], "[0-9][0-9]-*.json"))):
    arm = os.path.basename(path).rsplit(".", 1)[0].rsplit("-", 1)[1]
    with open(path) as fh:
        res = json.load(fh)
    pp = res["meta"]["calls_per_pass"]
    for b in res["bursts"]:
        view = g.cluster_view(b, res["clusters"], pp)
        c = cells.setdefault((arm, b["gap_s"]), {"s50": [], "s200": [], "t500": []})
        c["s50"].append(view[0]["share"]["slow"])
        c["s200"].append(view[0]["share"]["slow"] if len(view) < 2 else (view[0]["share"]["slow"] + view[1]["share"]["slow"]) / 2)
        c["t500"].append(bt.time_to_n_ms(b, 500, pp))
print("arm gap_s bursts  slow-cluster share of passes: 0-50 ms median, 0-200 ms (mean of the 0-50 and 50-200 windows) median   bursts over 200 ms to finish 500 passes")
for (arm, gap), c in sorted(cells.items()):
    print("{}   {:4.1f}  {:3d}     {:4.0f}%    {:4.0f}%     {} of {}".format(
        arm, gap, len(c["t500"]), 100 * st.median(c["s50"]), 100 * st.median(c["s200"]), sum(1 for x in c["t500"] if x > 200), len(c["t500"])))
