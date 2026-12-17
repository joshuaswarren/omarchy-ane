#!/usr/bin/env python3
"""When does the submitter leave the slow cluster after a wake? From a result.json recorded with ane_gap_response --record-cpu.

usage: migration.py result.json
Per burst: the passes in the 0-50 ms window by cluster (counts, so a thin median is visible), the offset of the last pass that
ran on the slow cluster (passes that moved during the pass are ignored), the count of passes on the slow cluster, and the
wall time above the burst's final level that the passes on the slow cluster account for (their mean call wall minus the
final median of the last quarter, times calls).
"""
import json
import statistics as st
import sys
from pathlib import Path

r = json.loads(Path(sys.argv[1]).read_text())
cl, pp = r["clusters"], r["meta"]["calls_per_pass"]


def name(c):
    return "moved" if c == -1 else next((k for k, v in cl.items() if c in v), "other")


print("gap_s  passes in 0-50 ms (slow/fast/moved)  last_slow_pass_ms  slow_passes  extra_ms_on_slow_passes  extra_ms_first_400ms")
mig = []
for b in r["bursts"]:
    w, o, cpus = b["wall_ns"], b["offset_ns"], b["pass_cpu"]
    n = min(len(w) // pp, len(cpus))
    pw = [sum(w[i * pp:(i + 1) * pp]) / pp for i in range(n)]
    po = [o[i * pp] for i in range(n)]
    nm = [name(c) for c in cpus[:n]]
    win = [nm[i] for i in range(n) if po[i] < 50e6]
    cnt = (win.count("slow"), win.count("fast"), win.count("moved"))
    slow_idx = [i for i in range(n) if nm[i] == "slow"]
    t_last_slow = po[slow_idx[-1]] / 1e6 if slow_idx else 0.0
    final = st.median(x for t, x in zip(po, pw) if t >= 0.75 * po[-1])
    extra_slow = sum((pw[i] - final) * pp for i in range(n) if nm[i] == "slow") / 1e6
    extra_all = sum((pw[i] - final) * pp for i in range(n) if po[i] < 400e6) / 1e6
    mig.append(t_last_slow)
    print(f"{b['gap_s']:5.2f}  {cnt[0]:4d}/{cnt[1]:3d}/{cnt[2]:3d}                       {t_last_slow:8.1f}          {len(slow_idx):5d}        {extra_slow:+8.1f}               {extra_all:+8.1f}")
print(f"median offset of the last pass on the slow cluster: {st.median(mig):.1f} ms (range {min(mig):.1f} to {max(mig):.1f})")
