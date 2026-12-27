#!/usr/bin/env python3
"""Verdict for one a1chain2.sh run directory, by the second row's criteria fixed in the lab entry
a1-ane-sprint/20261223T1938Z-jw16-chain-list-segments before the run.

usage: a1chain2-verdict.py RUN_DIR
"""
import gzip
import json
import statistics as st
import sys
from collections import Counter
from pathlib import Path

WANT16 = "715b3244779915ac"
MEMBERS = 20  # programs per block
N_LISTS = [5, 1, 5, 1, 1, 7]  # arm N at blocks=1: g0-g4 | g5 | g6 u0-u3 | u4 | u5 | u6 s0 s1 d0-d3
# two-sided 95 percent Student t quantile by degrees of freedom
T975 = [12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131,
        2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042]


def t975(df):
    return T975[int(df) - 1] if 1 <= df < 31 else 1.96


def welch(a, b):
    """mean(a) - mean(b), its 95 percent interval, and the degrees of freedom."""
    va, vb = st.variance(a) / len(a), st.variance(b) / len(b)
    diff = st.mean(a) - st.mean(b)
    df = (va + vb) ** 2 / (va ** 2 / (len(a) - 1) + vb ** 2 / (len(b) - 1)) if va + vb else len(a) + len(b) - 2
    half = t975(df) * (va + vb) ** 0.5
    return diff, diff - half, diff + half, df


def ring(path):
    rows = []
    for line in gzip.open(path, "rt"):
        f = line.split()
        if len(f) >= 6 and f[0].isdigit():
            rows.append([int(x, 0) for x in f[:6]])  # seq submit_ns start_ns end_ns tasks rc
    return sorted(rows)


def load_leg(out, key, arm, blocks):
    leg = {"key": key, "arm": arm, "blocks": blocks}
    try:
        stamps = json.load(open(out / "logs" / f"{key}.json"))["stamps"][1:]  # pass 0 arms the chain: payload on the wire
        leg["wall"] = st.median(s[0] for s in stamps)
        leg["device"] = st.median(s[1] for s in stamps)
        leg["passes"] = len(stamps)
    except (OSError, ValueError, KeyError, st.StatisticsError) as e:
        leg["error"] = f"stamps: {e}"
    try:
        r = ring(out / "logs" / f"{key}.timeline.gz")
    except OSError as e:
        r = []
        leg["error"] = f"ring: {e}"
    # Ring entries per pass, known only at blocks=1: the leg ends on a pass boundary, so the tail of the ring is whole
    # passes. At other block counts the pattern is reported, not checked.
    want = [1] * MEMBERS if arm == "O" else N_LISTS
    whole = r[len(r) - len(r) // len(want) * len(want):] if r and blocks == 1 else []
    leg["tasks"] = Counter(e[4] for e in r)
    leg["ring_bad_rc"] = sum(1 for e in r if e[5])
    groups = [whole[i:i + len(want)] for i in range(0, len(whole), len(want))]
    leg["aligned"] = bool(groups) and all([e[4] for e in g] == want for g in groups)
    leg["ring_passes"] = len(groups)
    # A span over passes that do not hold the expected entries would be a number about nothing (row 1 printed one).
    leg["span_us"] = st.median((g[-1][3] - g[0][1]) / 1000 for g in groups) if leg["aligned"] else float("nan")
    return leg


def main():
    out = Path(sys.argv[1])
    legs = []
    for line in (out / "results.tsv").read_text().splitlines():
        key, arm, blocks, cpus, rc, digest, jobs, busy, load = line.split("\t")
        leg = load_leg(out, key, arm, int(blocks.split("=")[1]))
        leg["cpus"] = cpus.split("=")[1]
        jobs, busy = int(jobs.split("=")[1]), int(busy.split("=")[1])
        leg.update(rc=rc, digest=digest, jobs=jobs, busy_us=busy / jobs / 1000 if jobs else float("nan"), load=load)
        legs.append(leg)

    print("key\tarm\tblocks\tcpus\trc\tdigest16\tpasses\twall_med_ms\tdevice_med_ms\tring_pass_span_us\tbusy_per_job_us\t"
          "jobs\tring_tasks\tload")
    for g in legs:
        print("\t".join(str(x) for x in (
            g["key"], g["arm"], g["blocks"], g["cpus"], g["rc"], g["digest"][:16], g.get("passes", "NA"),
            g.get("wall", "NA"), g.get("device", "NA"), f"{g['span_us']:.1f}", f"{g['busy_us']:.2f}", g["jobs"],
            ",".join(f"{k}x{v}" for k, v in sorted(g["tasks"].items())), g["load"], g.get("error", ""))))

    all1 = [g for g in legs if g["blocks"] == 1]
    b1 = [g for g in all1 if g["cpus"] == "unset"]  # the primary legs
    ok = True

    c1 = (bool(all1) and all(g["rc"] == "rc=0" for g in legs) and len({g["digest"] for g in all1}) == 1
          and all1[0]["digest"].startswith(WANT16)
          and len({g["digest"] for g in legs if g["blocks"] != 1}) <= 1)
    print(f"\ncriterion 1 (every leg rc 0, one digest, {WANT16}): {'PASS' if c1 else 'FAIL'}"
          f"  digests blocks=1: {sorted({g['digest'][:16] for g in all1})}"
          f"  other: {sorted({g['digest'][:16] for g in legs if g['blocks'] != 1})}")
    ok &= c1

    bad = [g["key"] for g in all1 if g["ring_bad_rc"] or not g["aligned"]]
    print(f"criterion 2 (ring, blocks=1: every N pass is lists of {N_LISTS}, every O entry tasks=1): "
          f"{'PASS' if not bad else 'FAIL'}  failing legs: {bad}  whole passes read per leg: "
          f"N {sorted({g['ring_passes'] for g in all1 if g['arm'] == 'N'})} "
          f"O {sorted({g['ring_passes'] for g in all1 if g['arm'] == 'O'})}")
    ok &= not bad

    def compare(sel, primary):
        nonlocal ok
        for field, label in (("wall", "wall per pass, ms"), ("device", "device time per pass, ms"),
                             ("span_us", "ring pass span, us")):
            n = [g[field] for g in sel if g["arm"] == "N" and field in g]
            o = [g[field] for g in sel if g["arm"] == "O" and field in g]
            if len(n) < 2 or len(o) < 2:
                print(f"  {label}: not enough legs (N {len(n)}, O {len(o)})")
                ok &= not (primary and field == "wall")
                continue
            diff, lo, hi, df = welch(n, o)
            base = st.mean(o)
            print(f"  {label}: N mean {st.mean(n):.4f} (min {min(n):.4f} max {max(n):.4f}, {len(n)} legs)  "
                  f"O mean {base:.4f} (min {min(o):.4f} max {max(o):.4f}, {len(o)} legs)  "
                  f"difference {100 * diff / base:+.2f} percent, 95 percent interval {100 * lo / base:+.2f} to "
                  f"{100 * hi / base:+.2f} (Welch, df {df:.1f})")
            if primary and field == "wall":
                if hi < 0 and diff / base <= -0.03:
                    print("  criterion 3 PASS (at least 3 percent, interval excludes 0)")
                elif hi < 0:
                    print("  criterion 3 MEASURED BELOW 3 PERCENT (interval excludes 0; not the predicted effect)")
                else:
                    print("  criterion 3 FAIL (interval includes 0 or N is slower: no speedup claimed)")
                    ok = False

    print("primary: unconfined blocks=1 legs")
    compare(b1, True)
    print("secondary: ANE_SESSION_CPUS=2-5 blocks=1 legs")
    compare([g for g in all1 if g["cpus"] != "unset"], False)

    post = (out / "post-state.txt").read_text() if (out / "post-state.txt").exists() else ""
    c4 = "bad dmesg lines: 0" in post and "leftover ane-session processes: 0" in post
    print(f"criterion 4 (dmesg clean, no session left): {'PASS' if c4 else 'FAIL'}")
    ok &= c4

    for blocks in sorted({g["blocks"] for g in legs} - {1}):
        for arm in "NO":
            sel = [g for g in legs if g["blocks"] == blocks and g["arm"] == arm and "wall" in g]
            if sel:
                print(f"secondary blocks={blocks} arm {arm}: wall median per leg {[g['wall'] for g in sel]} ms, "
                      f"device {[g['device'] for g in sel]} ms")
    print(f"\nVERDICT: {'ALL CRITERIA PASS' if ok else 'NOT ALL CRITERIA PASS'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
