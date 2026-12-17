#!/usr/bin/env python3
"""Per block and per call_spin_us setting: the drivers' busy_ns per job on each engine, from the ane_stats files read before
and after every block of run-spin.sh. Usage: busy-per-job.py <sweep dir>   |   busy-per-job.py --selftest

busy_ns is the driver's own accounting of submit to completion for each job, so it includes the host's detection of the finish
event; a longer wait for it shows up here as a longer 'device' time per job.
"""
import glob
import os
import re
import statistics as st
import sys


def read_stats(path):
    out, cur = {}, None
    with open(path) as fh:
        for line in fh:
            m = re.match(r"(eng\d)\s+busy_ns\s+(\d+)", line)
            if m:
                cur = m.group(1)
                out[cur] = {"busy_ns": int(m.group(2))}
                continue
            m = re.match(r"jobs\s+(\d+)", line)
            if m and cur:
                out[cur]["jobs"] = int(m.group(1))
    return out


def per_job_us(before, after):
    res = {}
    for eng in before:
        jobs = after[eng]["jobs"] - before[eng]["jobs"]
        res[eng] = (after[eng]["busy_ns"] - before[eng]["busy_ns"]) / jobs / 1000.0 if jobs else float("nan")
    return res


def sweep(directory):
    rows = []
    for b in sorted(glob.glob(os.path.join(directory, "[0-9][0-9]-*.stats-before"))):
        tag = os.path.basename(b)[: -len(".stats-before")]
        spin = int(tag.split("-", 1)[1])
        rows.append((tag, spin, per_job_us(read_stats(b), read_stats(b.replace("before", "after")))))
    return rows


def render(rows):
    lines = ["block  spin   eng0 busy/job us  eng1 busy/job us"]
    by = {}
    for tag, spin, r in rows:
        lines.append("%-6s %-5d  %8.1f          %8.1f" % (tag, spin, r["eng0"], r["eng1"]))
        by.setdefault(spin, []).append(r)
    lines.append("median over blocks")
    for spin, rs in sorted(by.items()):
        lines.append("spin %-5d eng0 %8.1f us  eng1 %8.1f us" % (spin, st.median(r["eng0"] for r in rs), st.median(r["eng1"] for r in rs)))
    return "\n".join(lines)


def selftest():
    a = {"eng0": {"busy_ns": 1000, "jobs": 10}, "eng1": {"busy_ns": 500, "jobs": 5}}
    b = {"eng0": {"busy_ns": 4000, "jobs": 20}, "eng1": {"busy_ns": 1500, "jobs": 10}}
    r = per_job_us(a, b)
    assert r["eng0"] == 0.3 and r["eng1"] == 0.2, r
    print("selftest ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        selftest()
    else:
        print(render(sweep(sys.argv[1])))
