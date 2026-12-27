#!/usr/bin/env python3
"""Per-program doorbell-to-completion time of the 20-member MLP chain, from driver ring dumps already in this repo.

usage: per_program_exec.py [REPO_ROOT]

Reads only legs whose ring holds serial submits (every entry tasks=1). A leg ends on a pass boundary, so the tail of
its ring is whole passes of 20 entries in call order. Prints the median per program for each data set and the
difference of each set from the fast one.
"""
import glob
import gzip
import os
import statistics as st
import sys

NAMES = "g0 g1 g2 g3 g4 g5 g6 u0 u1 u2 u3 u4 u5 u6 s0 s1 d0 d1 d2 d3".split()
R = "receipts/2026-12-23-m1max-"
SETS = [  # label, glob under the repo root, substrings a leg's file name must hold one of
    ("A submitter-cluster row 2, 16:29Z", R + "submitter-cluster/data/row2-mlp-pstates/logs/mlp_*.timeline.gz", ("",)),
    ("B chain-list-cut row 1, 19:57Z", R + "chain-list-cut/data/run-20261223T195725Z/logs/[0-2][0-9][NO].timeline.gz",
     ("",)),
    ("C tq-bar-shadow run 2, installed module and mode 0, 20:22Z",
     R + "tq-bar-shadow/data/run2-e03e3b5f/logs/mlp_*.timeline.gz", ("orig", "mode0")),
    ("D chain-list-cut row 2, arm O, 20:32Z",
     R + "chain-list-cut/data/run2-20261223T203212Z/logs/[0-5][0-9]O*.timeline.gz", ("",)),
]


def ring(path):
    rows = []
    for line in gzip.open(path, "rt"):
        f = line.split()
        if len(f) >= 6 and f[0].isdigit():
            rows.append([int(x, 0) for x in f[:6]])  # seq submit_ns start_ns end_ns tasks rc
    return sorted(rows)


def per_program(paths):
    """(median exec per program in us, median end-to-next-submit gap in us, legs used)"""
    execs = [[] for _ in NAMES]
    gaps, legs = [], 0
    for path in paths:
        r = ring(path)
        if not r or any(e[4] != 1 or e[5] for e in r):
            continue  # a leg with lists or a failed job is not a serial leg
        whole = r[len(r) % len(NAMES):]
        legs += 1
        for i in range(0, len(whole), len(NAMES)):
            for k in range(len(NAMES)):
                execs[k].append(whole[i + k][3] - whole[i + k][2])
                if k:
                    gaps.append(whole[i + k][1] - whole[i + k - 1][3])
    assert legs and all(execs), "no serial leg found"
    return [st.median(v) / 1e3 for v in execs], st.median(gaps) / 1e3, legs


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
    res = []
    for label, pattern, keep in SETS:
        paths = [p for p in sorted(glob.glob(os.path.join(root, pattern))) if any(k in os.path.basename(p) for k in keep)]
        res.append((label, *per_program(paths)))
    print("set\tlegs\tsum_exec_us\tgap_us\t" + "\t".join(NAMES))
    for label, e, gap, legs in res:
        print(f"{label}\t{legs}\t{sum(e):.1f}\t{gap:.2f}\t" + "\t".join(f"{x:.1f}" for x in e))
    fast = res[-1][1]
    # the 20 programs fall in two size groups; the split is checked, not assumed
    small = [k for k, x in enumerate(fast) if x < 30]
    assert len(small) == 8 and all(x > 30 for k, x in enumerate(fast) if k not in small), fast
    print("\nset minus D, us per program: min / median / max, and the medians of the 8 short and the 12 long programs")
    for label, e, _gap, _legs in res[:-1]:
        d = [a - b for a, b in zip(e, fast)]
        print(f"{label}\t{min(d):+.1f} / {st.median(d):+.1f} / {max(d):+.1f}\tshort "
              f"{st.median(d[k] for k in small):+.1f}\tlong "
              f"{st.median(x for k, x in enumerate(d) if k not in small):+.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
