#!/usr/bin/env python3
"""For each freq-probe sample file: in the samples where a policy is held (scaling_min_freq == cpuinfo_max_freq) how many report
scaling_cur_freq at the maximum, and in the samples where it is not held how many do, with the median current frequency.

  probe-cur.py <probe dir>
"""
import csv
import glob
import os
import statistics as st
import sys

for f in sorted(glob.glob(os.path.join(sys.argv[1], "*.freq.tsv"))):
    with open(f) as fh:
        rows = list(csv.DictReader(fh, delimiter="\t"))
    parts = []
    for pol in ("policy0", "policy4"):
        mx = int(rows[0][pol + "_max"])
        held = [r for r in rows if r[pol + "_min"] == r[pol + "_max"]]
        nh = [r for r in rows if r[pol + "_min"] != r[pol + "_max"]]
        parts.append("{} held: cur==max {}/{}; not held: cur==max {}/{}, median cur {} kHz".format(
            pol, sum(int(r[pol + "_cur"]) == mx for r in held), len(held),
            sum(int(r[pol + "_cur"]) == mx for r in nh), len(nh), st.median(int(r[pol + "_cur"]) for r in nh)))
    print(os.path.basename(f)[: -len(".freq.tsv")], " | ".join(parts))
