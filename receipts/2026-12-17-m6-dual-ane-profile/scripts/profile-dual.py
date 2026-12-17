#!/usr/bin/env python3
"""Host-versus-device profile of plain-call dual-ANE wavefronts on an M6 (two ane_h18 engines).

Each block runs four arms in the order D S S D, 16 programs per engine:
  S  single: 32 serial calls on engine 0 (two passes over engine 0's 16 programs)
  D  dual:   one thread per engine, each running its own 16 serial calls at the same time
For every arm it records the wall time, the driver's busy_ns and jobs deltas on each engine (from ane_stats), the sum of the `ns` field
in the call replies, and, per call, the wall time of the call against its reply ns. The device floor of an arm is the busiest engine's
busy_ns delta; the rest of the wall is host time. Every pass's xor digest is checked against the solo reference taken first, and the run
aborts on a mismatch. Which ane_stats node belongs to which debugfs engine is detected by calling one program and seeing which jobs
counter moves; nothing about the mapping is assumed.

usage: profile-dual.py --spec spec.json [--n 16] [--blocks 10] [--out result.json]
       profile-dual.py --summarize result.json
"""
import argparse
import glob
import json
import statistics as st
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def read_stats(path):
    d = {}
    for line in Path(path).read_text().split("\n"):
        if line.strip():
            k, v = line.split()
            d[k] = int(v)
    return d["busy_ns"], d["jobs"]


def timed_serial(res, hs):
    """one call at a time; (wall_ns, reply_ns, digest) per call"""
    out = []
    for h in hs:
        t0 = time.perf_counter_ns()
        ns, dg = res.call(h)
        out.append((time.perf_counter_ns() - t0, ns, dg))
    return out


def xor(calls):
    d = 0
    for _, _, dg in calls:
        d ^= dg
    return d


def detect_stats(sessions, handles, nodes):
    """index of the ane_stats node whose jobs counter moves when engine i runs one call"""
    mapping = []
    for res, hs in zip(sessions, handles):
        before = [read_stats(n)[1] for n in nodes]
        res.call(hs[0])
        after = [read_stats(n)[1] for n in nodes]
        moved = [i for i, (a, b) in enumerate(zip(before, after)) if b > a]
        if len(moved) != 1:
            raise SystemExit("cannot map an engine to one ane_stats node: %s" % moved)
        mapping.append(moved[0])
    if sorted(mapping) != list(range(len(nodes))):
        raise SystemExit("two engines mapped to the same ane_stats node: %s" % mapping)
    return mapping


def run_arm(kind, sessions, handles, nodes, mapping, refs):
    s0 = [read_stats(n) for n in nodes]
    t0 = time.perf_counter_ns()
    per_engine = [[] for _ in sessions]
    errors = []
    if kind == "S":
        per_engine[0] = timed_serial(sessions[0], handles[0]) + timed_serial(sessions[0], handles[0])
    else:
        def work(i):
            try:
                per_engine[i] = timed_serial(sessions[i], handles[i])
            except Exception as exc:
                errors.append((i, exc))
        threads = [threading.Thread(target=work, args=(i,)) for i in range(len(sessions))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if errors:
            raise RuntimeError("engine %d failed: %s" % errors[0])
    wall = time.perf_counter_ns() - t0
    s1 = [read_stats(n) for n in nodes]
    busy = [s1[mapping[i]][0] - s0[mapping[i]][0] for i in range(len(sessions))]
    jobs = [s1[mapping[i]][1] - s0[mapping[i]][1] for i in range(len(sessions))]
    if kind == "S":
        halves = [per_engine[0][:len(handles[0])], per_engine[0][len(handles[0]):]]
        for h in halves:
            if xor(h) != refs[0]:
                raise RuntimeError("single-engine digest differs from the solo reference")
    else:
        for i, calls in enumerate(per_engine):
            if xor(calls) != refs[i]:
                raise RuntimeError("engine %d digest differs from its solo reference" % i)
    return {"arm": kind, "wall_ns": wall, "busy_ns": busy, "jobs": jobs,
            "reply_ns": [sum(c[1] for c in calls) for calls in per_engine],
            "call_wall_ns": [[c[0] for c in calls] for calls in per_engine],
            "call_reply_ns": [[c[1] for c in calls] for calls in per_engine]}


def summarize(res):
    blocks = res["blocks"]
    arms = {"S": [], "D": []}
    for b in blocks:
        for a in b:
            arms[a["arm"]].append(a)
    lines = ["engines %d, %d programs each, %d blocks of D S S D" % (res["engines"], res["n"], len(blocks))]
    ratios, limits = [], []
    for b in blocks:
        s = [a for a in b if a["arm"] == "S"]
        d = [a for a in b if a["arm"] == "D"]
        sw, dw = st.mean(a["wall_ns"] for a in s), st.mean(a["wall_ns"] for a in d)
        ratios.append(sw / dw)
        limits.append(st.mean(a["busy_ns"][0] for a in s) / st.mean(max(a["busy_ns"]) for a in d))
    lines.append("dual vs single, ratio of arm walls per block: median %.3f  range %.3f to %.3f" % (st.median(ratios), min(ratios), max(ratios)))
    lines.append("ratio the device times alone would allow (single busy / dual busiest-engine busy): median %.3f" % st.median(limits))
    s_wall = st.mean(a["wall_ns"] for a in arms["S"]) / 1e3
    s_busy = st.mean(a["busy_ns"][0] for a in arms["S"]) / 1e3
    lines.append("single, 32 calls on engine 0: wall %.0f us, device busy %.0f us, host %.0f us (%.1f%% of wall)"
                 % (s_wall, s_busy, s_wall - s_busy, 100 * (s_wall - s_busy) / s_wall))
    d_wall = st.mean(a["wall_ns"] for a in arms["D"]) / 1e3
    for e in range(res["engines"]):
        d_busy = st.mean(a["busy_ns"][e] for a in arms["D"]) / 1e3
        lines.append("dual, engine %d: device busy %.0f us over the %.0f us wall, host %.0f us (%.1f%% of wall)"
                     % (e, d_busy, d_wall, d_wall - d_busy, 100 * (d_wall - d_busy) / d_wall))
    cw = [w for a in arms["S"] for w in a["call_wall_ns"][0]]
    cr = [r for a in arms["S"] for r in a["call_reply_ns"][0]]
    over = sorted(w - r for w, r in zip(cw, cr))
    lines.append("single, per call: wall median %.0f us, reply ns median %.0f us, wall minus reply median %.1f us, p90 %.1f us, max %.1f us"
                 % (st.median(cw) / 1e3, st.median(cr) / 1e3, st.median(over) / 1e3, over[int(0.9 * len(over))] / 1e3, over[-1] / 1e3))
    per_job = [[st.mean(a["busy_ns"][e] / a["jobs"][e] for a in arms["D"]) / 1e3 for e in range(res["engines"])]]
    lines.append("device busy per job in the dual arm: " + ", ".join("engine %d %.1f us" % (e, v) for e, v in enumerate(per_job[0])))
    lines.append("dual and single device time per job, engine 0: dual %.1f us, single %.1f us"
                 % (per_job[0][0], st.mean(a["busy_ns"][0] / a["jobs"][0] for a in arms["S"]) / 1e3))
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec")
    ap.add_argument("--n", type=int, default=16)
    ap.add_argument("--blocks", type=int, default=10)
    ap.add_argument("--out")
    ap.add_argument("--summarize")
    args = ap.parse_args()
    if args.summarize:
        print(summarize(json.loads(Path(args.summarize).read_text())))
        return
    import ane_chain
    import ane_wavefront_bench as bench
    progs = json.loads(Path(args.spec).read_text())["programs"]
    if len(progs) < 2 * args.n:
        raise SystemExit("spec has %d programs, need %d" % (len(progs), 2 * args.n))
    paths = sorted(glob.glob("/sys/kernel/debug/*/resident"))[:2]
    nodes = sorted(glob.glob("/sys/class/accel/accel*/device/ane_stats"))[:2]
    if len(paths) != 2 or len(nodes) != 2:
        raise SystemExit("need two resident engines and two ane_stats nodes, found %d and %d" % (len(paths), len(nodes)))
    sessions = [ane_chain.open_resident(p).open() for p in paths]
    handles = [bench.retain_all(sessions[0], progs[:args.n]), bench.retain_all(sessions[1], progs[args.n:2 * args.n])]
    result = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "engines": 2, "n": args.n, "blocks": []}
    try:
        mapping = detect_stats(sessions, handles, nodes)
        result["stats_mapping"] = mapping
        refs = [xor(timed_serial(sessions[i], handles[i])) for i in range(2)]
        for _ in range(3):  # warm-up passes, not recorded
            for i in range(2):
                timed_serial(sessions[i], handles[i])
        for _ in range(args.blocks):
            result["blocks"].append([run_arm(k, sessions, handles, nodes, mapping, refs) for k in "DSSD"])
    finally:
        for i in range(2):
            bench.free_all(sessions[i], handles[i])
            sessions[i].close()
    if args.out:
        Path(args.out).write_text(json.dumps(result))
    print(summarize(result))


if __name__ == "__main__":
    main()
