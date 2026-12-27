#!/usr/bin/env python3
"""ABBA of tools/ane_shexp_layer.py on the fused 4-layer chain (M6).

A  main, unmodified
F  new tree, ANE_PIN_FAST=0 (fp16 chain input only)
B  new tree (fp16 chain input and fast-cluster pin)
S  as F, held on the slow cluster with taskset (mechanism control)

Order per repetition: A F B S S B F A. Runs as root under
flock /var/tmp/ane-run.lock. A leg that fails, or a new engine error in the
kernel log, stops the run.
"""
import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

LINE = re.compile(r"(\d+)-layer pass p50=([\d.]+)ms min=([\d.]+) max=([\d.]+)"
                  r" -> ([\d.]+)ms/layer")
BAD = re.compile(r"broken until reboot|timed out|recovery failed|fault", re.I)


def clusters():
    by = {}
    for p in Path("/sys/devices/system/cpu/cpufreq").glob("policy*"):
        f = int((p / "cpuinfo_max_freq").read_text())
        by.setdefault(f, []).extend(
            int(c) for c in (p / "related_cpus").read_text().split())
    return sorted(by[max(by)]), sorted(by[min(by)])


def engine_errors():
    log = subprocess.run(["dmesg"], capture_output=True, text=True,
                         check=True).stdout
    return sum("ane_h18" in ln and bool(BAD.search(ln))
               for ln in log.splitlines())


def leg(arm, args, fast, slow):
    tree = args.base if arm == "A" else args.new
    env = dict(os.environ)
    env.pop("ANE_PIN_FAST", None)
    env.pop("OMARCHY_ANE_NO_PIN", None)
    if arm in "FS":
        env["ANE_PIN_FAST"] = "0"
    cmd = [sys.executable, str(tree / "tools/ane_shexp_layer.py"), "--spec",
           *map(str, args.spec), "--rounds", str(args.rounds)]
    if arm == "S":
        cmd = ["taskset", "-c", ",".join(map(str, slow)), *cmd]
    p = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    on = {"fast": 0, "slow": 0}
    while p.poll() is None:
        for t in Path(f"/proc/{p.pid}/task").glob("*/stat"):
            try:
                f = t.read_text().rsplit(")", 1)[1].split()
            except OSError:
                continue
            if f[0] == "R":
                on["fast" if int(f[36]) in fast else "slow"] += 1
        time.sleep(0.01)
    out, err = p.communicate()
    m = LINE.search(out)
    if p.returncode or not m:
        sys.exit(f"arm {arm} rc={p.returncode}\n{out[-600:]}\n{err[-1500:]}")
    n = sum(on.values()) or 1
    rec = {"arm": arm, "ms_layer": float(m[5]), "pass_p50": float(m[2]),
           "pass_min": float(m[3]), "pass_max": float(m[4]),
           "fast_share": round(on["fast"] / n, 3), "samples": n,
           "warned": "RuntimeWarning" in err}
    print(json.dumps(rec), flush=True)
    return rec


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("base", type=Path)
    ap.add_argument("new", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--spec", type=Path, nargs="+", required=True)
    ap.add_argument("--reps", type=int, default=4)
    ap.add_argument("--rounds", type=int, default=200)
    args = ap.parse_args()
    fast, slow = clusters()
    print("fast", fast, "slow", slow, flush=True)
    err0, recs = engine_errors(), []
    for _ in range(args.reps):
        for arm in "AFBSSBFA":
            recs.append(leg(arm, args, set(fast), slow))
            if engine_errors() != err0:
                sys.exit(f"new engine error in the kernel log after arm {arm}")
    args.out.write_text(json.dumps(recs, indent=1))
    med = {}
    for a in "AFBS":
        v = [r["ms_layer"] for r in recs if r["arm"] == a]
        med[a] = statistics.median(v)
        share = statistics.median(r["fast_share"] for r in recs
                                  if r["arm"] == a)
        print(f"{a}: median {med[a]:.3f} ms/layer [{min(v):.3f}..{max(v):.3f}]"
              f" n={len(v)} fast-core share {share:.2f}")
    for a, b in (("A", "B"), ("F", "B"), ("A", "F"), ("B", "S")):
        print(f"{b}/{a} {100 * (med[b] / med[a] - 1):+.1f}%")


if __name__ == "__main__":
    main()
