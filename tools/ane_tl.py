#!/usr/bin/env python3
"""ane-tl: decode /sys/kernel/debug/accel/*/ane_timeline into per-call stats.

Reads the driver's per-submission ring (seq submit_ns start_ns end_ns
tasks rc tmst), splits each call into the device busy window
(start_ns..end_ns, doorbell push to completion detect) and the
end->next-submit driver turnaround, and prints percentiles for both.
Optionally groups by tasks count. Read-only; needs root for debugfs.

usage: ane-tl.py [--last N] [--by-tasks]
"""
import argparse
import glob
import subprocess
import sys


def read_ring():
    paths = glob.glob("/sys/kernel/debug/accel/*/ane_timeline")
    if not paths:
        sys.exit("no ane_timeline node under /sys/kernel/debug/accel")
    proc = subprocess.run(
        ["cat", paths[0]], capture_output=True, text=True, check=True)
    rows = []
    for line in proc.stdout.splitlines():
        if line.startswith("#"):
            continue
        f = line.split()
        if len(f) >= 4:
            rows.append((int(f[1]), int(f[2]), int(f[3])))
    rows.sort()
    return rows


def pct(v, p):
    return v[int((len(v) - 1) * p / 100.0)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--last", type=int, default=256)
    ap.add_argument("--by-tasks", action="store_true")
    a = ap.parse_args()
    rows = read_ring()[-a.last:]
    if len(rows) < 4:
        print("calls", len(rows), "- ring nearly empty; run a workload first")
        return
    execs = sorted(e - st for _, st, e in rows)
    gaps = sorted(rows[i + 1][0] - rows[i][2] for i in range(len(rows) - 1))
    # gap list is one shorter when comparing consecutive rows; pad the tail
    # so percentile math stays simple
    gaps.append(gaps[-1] if gaps else 0)
    print(f"calls {len(rows)} (ring tail)")
    print("device busy  (us): p10 %6.1f p50 %6.1f p90 %6.1f max %6.1f" % (
        pct(execs, 10) / 1e3, pct(execs, 50) / 1e3,
        pct(execs, 90) / 1e3, execs[-1] / 1e3))
    print("driver turnaround (us): p10 %6.1f p50 %6.1f p90 %6.1f max %6.1f" % (
        pct(gaps, 10) / 1e3, pct(gaps, 50) / 1e3,
        pct(gaps, 90) / 1e3, gaps[-1] / 1e3))
    if a.by_tasks:
        sys.exit("todo: tasks grouping needs the raw column, not yet parsed")
    return 0


if __name__ == "__main__":
    main()
