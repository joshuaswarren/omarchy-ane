#!/usr/bin/env python3
"""Per-arm numbers from the round 1 batched-exec runs (K=8), which predate the batch= field and the fixed analysis.

Round 1's analysis assumed one driver job per call and refused the batched runs on the M1 Max, so its numbers are read here
from the raw files: runs.txt (rc, repeat, jobs, busy_ns, y_sha256 per run) and run-N.txt (ane-run's timing line).
usage: round1-numbers.py <batch-round1 dir>
"""
import re
import statistics as st
import sys
from pathlib import Path

d = Path(sys.argv[1])
rows = re.findall(r"^run (\d+) arm=([SB]) rc=(\d+) repeat=(\d+) jobs=(\d+) busy_ns=(\d+) y_sha256=(\w+)$", (d / "runs.txt").read_text(), re.M)
by = {"S": [], "B": []}
for n, arm, rc, rep, jobs, busy, sha in rows:
    mean_us = float(re.search(r"\bmean ([\d.]+)", (d / f"run-{n}.txt").read_text()).group(1)) * 1000
    by[arm].append((mean_us, int(busy) / 1000 / int(rep), int(jobs), int(rep), sha, int(rc)))
for arm, label in (("S", "serial "), ("B", "batched")):
    v = by[arm]
    print(f"{label} runs {len(v)}  wall {st.median(x[0] for x in v):.1f} us/call  busy {st.median(x[1] for x in v):.1f} us/call  "
          f"jobs per run {sorted({x[2] for x in v})} for {v[0][3]} calls  rc {sorted({x[5] for x in v})}")
print("output digests:", sorted({x[4] for arm in by.values() for x in arm}))
