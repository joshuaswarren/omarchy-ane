#!/usr/bin/env python3
"""ane-tl: decode /sys/kernel/debug/accel/*/ane_timeline into per-call stats.

Reads the driver's per-submission ring (seq submit_ns start_ns end_ns
tasks rc tmst) and reports, for successful (rc == 0) calls:
  * device busy    — start_ns..end_ns, doorbell push to completion detect
  * driver share   — submit_ns..start_ns, time inside the driver before
                     the device starts (submission handling + program load)
  * host gap       — one call's end_ns to the next successful submit:
                     completion signalling, return to user space, the
                     caller's own work and the next ioctl entry (it is a
                     host-side gap, not pure driver time)
Percentiles run over the real samples (N-1 gaps between N calls; no
padding). --by-tasks splits device busy by the tasks count. Read-only;
needs root for debugfs.

usage: ane-tl.py [--last N] [--by-tasks]
"""
import argparse
import glob
import os
import subprocess
import sys


def read_ring():
    paths = glob.glob("/sys/kernel/debug/accel/*/ane_timeline")
    if not paths:
        sys.exit("no ane_timeline node under /sys/kernel/debug/accel")
    if not os.access(paths[0], os.R_OK):
        sys.exit("ane_timeline exists but is not readable: needs root")
    proc = subprocess.run(
        ["cat", paths[0]], capture_output=True, text=True, check=True)
    rows = []
    for line in proc.stdout.splitlines():
        if line.startswith("#"):
            continue
        f = line.split()
        if len(f) >= 6:
            rows.append((int(f[1]), int(f[2]), int(f[3]), int(f[4]),
                         int(f[5])))
        elif len(f) >= 4:  # older ring: no tasks/rc columns
            rows.append((int(f[1]), int(f[2]), int(f[3]), 0, 0))
    rows.sort()
    return rows


def pct(v, p):
    return v[int((len(v) - 1) * p / 100.0)]


def stats(rows):
    """Percentiles for successful calls: device busy, driver share
    (submit->start), host gap (end->next successful submit), plus the
    per-tasks-count split of device busy. Failures (rc != 0) are counted
    and excluded — a failed submission's span is not device time."""
    ok = [r for r in rows if r[4] == 0]
    failed = len(rows) - len(ok)
    execs = sorted(e - st for _s, st, e, _t, _r in ok)
    driver = sorted(st - sub for sub, st, _e, _t, _r in ok)
    gaps = sorted(ok[i + 1][0] - ok[i][2] for i in range(len(ok) - 1))
    out = {
        "calls": len(rows), "ok": len(ok), "failed": failed,
        "execs": execs, "driver": driver, "gaps": gaps,
        "by_tasks": {},
    }
    groups = {}
    for _sub, st, e, tasks, _rc in ok:
        groups.setdefault(tasks, []).append(e - st)
    for tasks, samples in sorted(groups.items()):
        samples.sort()
        out["by_tasks"][tasks] = samples
    return out


def _line(label, samples):
    p10, p50, p90 = (pct(samples, p) / 1e3 for p in (10, 50, 90))
    return (f"{label:<30} (us): p10 {p10:6.1f} p50 {p50:6.1f} "
            f"p90 {p90:6.1f} max {samples[-1] / 1e3:6.1f}")


def report(out, by_tasks=False):
    lines = [(f"calls {out['calls']} "
              f"(ok {out['ok']}, failed {out['failed']} skipped)")]
    lines.append(_line("device busy", out["execs"]))
    lines.append(_line("driver share (submit->start)", out["driver"]))
    if out["gaps"]:
        lines.append(_line("host gap between calls", out["gaps"]))
    if by_tasks:
        for tasks, samples in out["by_tasks"].items():
            lines.append(_line(f"busy @ tasks={tasks}", samples))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--last", type=int, default=256)
    ap.add_argument("--by-tasks", action="store_true")
    a = ap.parse_args(argv)
    rows = read_ring()[-a.last:]
    if len(rows) < 4:
        print("calls", len(rows), "- ring nearly empty; run a workload first")
        return 0
    out = stats(rows)
    print(report(out, by_tasks=a.by_tasks))
    return 0


if __name__ == "__main__":
    sys.exit(main())
