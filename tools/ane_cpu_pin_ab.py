#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Per-call ANE latency by the CPU the submitting thread runs on.

Arms are bursts of back-to-back passes over a fixed program set, each with the submitter thread pinned to one CPU (or left
free, label U). The CPU is read with sched_getcpu() before and after every pass; a pass whose two reads differ is counted as
"moved" and left out of per-cluster figures. A pinned arm whose passes ran on another CPU more than 1% of the time aborts the
run. analyze() gives the median call per label and, for the labels F and S (a CPU of the faster and of the slower cluster),
the percentage by which S is above F. Backends and the device lock come from ane_gap_response (resident debugfs session, or
libane through ane_direct); --no-lock is for a run under sudo.

usage: ane_cpu_pin_ab.py --backend resident --spec spec.json --n 8 --fast-cpus 8,10 --slow-cpus 2,5 --blocks 8 --arm-s 0.25 --out r.json
       ane_cpu_pin_ab.py --summarize r.json --fast-cpus 8,10 --slow-cpus 2,5
"""
import argparse
import ctypes
import json
import os
import statistics as st
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ane_gap_response as gap

HELD_MIN = 0.99


class PinError(Exception):
    pass


def run_pin_trials(call_pass, schedule, arm_s, set_cpu, get_cpu, clock=time.perf_counter_ns, max_calls=40000, stats=None):
    """schedule: [(label, cpu or None) or (label, cpu or None, seconds)]. One arm per entry, back to back, arm_s seconds unless an
    entry names its own. Affinity is restored (set_cpu(None)) at the end."""
    arms, total, ref = [], 0, None
    try:
        for entry in schedule:
            label, cpu = entry[0], entry[1]
            secs = entry[2] if len(entry) > 2 else arm_s
            set_cpu(cpu)
            s0 = stats() if stats else (0, 0)
            t0 = clock()
            walls, devs, cpus = [], [], []
            while clock() - t0 < secs * 1e9:
                before = get_cpu()
                res = call_pass()
                after = get_cpu()
                total += len(res)
                if total > max_calls:
                    raise PinError("call cap %d reached" % max_calls)
                digest = 0
                for wall, dev, dg in res:
                    walls.append(wall)
                    devs.append(dev)
                    cpus.append(before if before == after else -1)
                    digest ^= dg
                if ref is None:
                    ref = digest
                elif digest != ref:
                    raise PinError("pass digest %x differs from the first pass %x" % (digest, ref))
            s1 = stats() if stats else (0, 0)
            if cpu is not None:
                held = sum(c == cpu for c in cpus) / len(cpus)
                if held < HELD_MIN:
                    raise PinError("pin to cpu %d held for only %.1f%% of the calls in arm %s" % (cpu, 100 * held, label))
            arms.append({"label": label, "cpu_pin": cpu, "wall_ns": walls, "dev_ns": devs, "cpu": cpus,
                         "busy_ns": s1[0] - s0[0], "jobs": s1[1] - s0[1]})
    finally:
        set_cpu(None)
    return arms


def by_cluster(arm, clusters):
    """median wall of an arm's calls split by the cluster of the CPU they ran on; 'moved' holds the calls whose CPU changed."""
    out = {}
    names = list(clusters) + ["moved", "other"]
    sel = {k: [] for k in names}
    for w, c in zip(arm["wall_ns"], arm["cpu"]):
        if c == -1:
            sel["moved"].append(w)
            continue
        for k, cpus in clusters.items():
            if c in cpus:
                sel[k].append(w)
                break
        else:
            sel["other"].append(w)
    for k, v in sel.items():
        out[k] = {"n": len(v), "median_ns": st.median(v) if v else None}
    return out


def analyze(arms):
    out = {}
    for label in sorted({a["label"] for a in arms}):
        w = [x for a in arms if a["label"] == label for x in a["wall_ns"]]
        out[label] = {"n": len(w), "median_ns": st.median(w), "arms": sum(a["label"] == label for a in arms)}
    pinned = [(c, a["cpu_pin"]) for a in arms if a["cpu_pin"] is not None for c in a["cpu"]]
    out["pin_held"] = sum(c == p for c, p in pinned) / len(pinned) if pinned else None
    if "F" in out and "S" in out:
        out["S_over_F_pct"] = 100 * (out["S"]["median_ns"] / out["F"]["median_ns"] - 1)
        per = {}
        for lab in "FS":
            per[lab] = [st.median(a["wall_ns"]) for a in arms if a["label"] == lab]
        out["arm_medians_us"] = {k: [round(x / 1e3, 1) for x in v] for k, v in per.items()}
    return out


def summarize(result):
    arms, cl = result["arms"], result["clusters"]
    a = analyze(arms)
    lines = ["pinned arms: " + ", ".join("%s median %.1f us over %d calls in %d arms" % (k, v["median_ns"] / 1e3, v["n"], v["arms"])
                                        for k, v in a.items() if isinstance(v, dict) and "arms" in v)]
    if a.get("S_over_F_pct") is not None:
        lines.append("S over F: %+.1f%%; pin held for %.2f%% of calls" % (a["S_over_F_pct"], 100 * a["pin_held"]))
        lines.append("arm medians (us): F %s  S %s" % (a["arm_medians_us"]["F"], a["arm_medians_us"]["S"]))
    for arm in arms:
        if arm["label"] == "U":
            bc = by_cluster(arm, cl)
            lines.append("unpinned arm: " + ", ".join("%s %s us over %d calls" % (k, "-" if v["median_ns"] is None else "%.1f" % (v["median_ns"] / 1e3), v["n"]) for k, v in bc.items()))
    return "\n".join(lines)


def cpu_clusters():
    """{policy name: [cpus]} from cpufreq related_cpus, ordered fastest max frequency first."""
    pols = []
    for p in sorted(Path("/sys/devices/system/cpu/cpufreq").glob("policy*")):
        cpus = [int(x) for x in (p / "related_cpus").read_text().split()]
        pols.append((int((p / "cpuinfo_max_freq").read_text()), p.name, cpus))
    pols.sort(reverse=True)
    return {name: cpus for _, name, cpus in pols}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", choices=("resident", "direct"))
    ap.add_argument("--spec")
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--anec", action="append", default=[])
    ap.add_argument("--fast-cpus", default="")
    ap.add_argument("--slow-cpus", default="")
    ap.add_argument("--blocks", type=int, default=8)
    ap.add_argument("--arm-s", type=float, default=0.25)
    ap.add_argument("--free-s", type=float, default=1.5, help="length of the leading unpinned arm (0 = none)")
    ap.add_argument("--max-calls", type=int, default=40000)
    ap.add_argument("--no-lock", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--summarize")
    args = ap.parse_args()
    if args.summarize:
        print(summarize(json.loads(Path(args.summarize).read_text())))
        return
    fast = [int(x) for x in args.fast_cpus.split(",") if x]
    slow = [int(x) for x in args.slow_cpus.split(",") if x]
    pols = cpu_clusters()
    names = list(pols)
    clusters = {"fast": pols[names[0]], "slow": [c for n in names[1:] for c in pols[n]]}
    for c in fast:
        if c not in clusters["fast"]:
            raise SystemExit("cpu %d is not in the fastest cluster %s" % (c, clusters["fast"]))
    for c in slow:
        if c not in clusters["slow"]:
            raise SystemExit("cpu %d is not in a slower cluster %s" % (c, clusters["slow"]))
    if not fast or not slow:
        raise SystemExit("--fast-cpus and --slow-cpus are required")
    tools_dir = Path(__file__).resolve().parent
    lock = gap.take_lock(args.no_lock)
    if args.backend == "resident":
        call_pass, close, per_pass = gap.resident_backend(args.spec, args.n, tools_dir)
    elif args.backend == "direct":
        call_pass, close, per_pass = gap.direct_backend(args.anec, tools_dir)
    else:
        raise SystemExit("--backend is required")
    libc = ctypes.CDLL(None)
    schedule = [("U", None, args.free_s)] if args.free_s > 0 else []
    for b in range(args.blocks):
        f, s = fast[b % len(fast)], slow[b % len(slow)]
        schedule += [("F", f), ("S", s), ("S", slow[(b + 1) % len(slow)]), ("F", fast[(b + 1) % len(fast)])]
    all_cpus = os.sched_getaffinity(0)  # restored after the run, not widened
    try:
        arms = run_pin_trials(call_pass, schedule, args.arm_s, set_cpu=lambda c: os.sched_setaffinity(0, all_cpus if c is None else {c}),
                              get_cpu=libc.sched_getcpu, max_calls=args.max_calls, stats=gap.stats_reader())
    finally:
        close()
        if lock is not None:
            lock.close()
    result = {"meta": {"backend": args.backend, "arm_s": args.arm_s, "calls_per_pass": per_pass, "fast": fast, "slow": slow,
                       "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, "clusters": clusters, "arms": arms}
    if args.out:
        Path(args.out).write_text(json.dumps(result))
    print(summarize(result))


if __name__ == "__main__":
    main()
