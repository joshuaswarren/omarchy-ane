#!/usr/bin/env python3
"""Regenerate the receipt's tables from data/: the paired summaries (ane_block_pin_ab) and the per-arm wall, busy and gap medians.

  tables.py            run from anywhere; reads ../data/<host>-<row>/runs.txt and run<N>-<arm>.txt
"""
import collections
import re
import statistics as st
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"
TOOL = HERE.parents[2] / "tools" / "ane_block_pin_ab.py"
ROWS = {
    "base-m1-distinct": [("C", "D"), ("U", "C"), ("U", "D")],
    "m1-max-distinct": [("C", "D"), ("U", "C"), ("U", "D")],
    "base-m1-colocate": [("C", "S")],
    "m1-max-colocate": [("C", "S")],
}


def arms(host):
    """{arm: ([wall us/block], [busy us/block])} over the runs of one data directory."""
    txt = (DATA / host / "runs.txt").read_text()
    rounds = int(re.search(r"^rounds (\d+)", txt, re.M).group(1))
    out = collections.defaultdict(lambda: ([], []))
    for m in re.finditer(r"^run (\d+) arm=(\w) rc=0 busy_ns=(\d+) jobs=\d+", txt, re.M):
        n, a, busy = m.group(1), m.group(2), int(m.group(3))
        w = re.search(r"total wall ([\d.]+) ms / (\d+) rounds", (DATA / host / f"run{n}-{a}.txt").read_text())
        out[a][0].append(float(w.group(1)) * 1000 / int(w.group(2)))
        out[a][1].append(busy / 1000 / rounds)
    return out


def main():
    for host, pairs in ROWS.items():
        print(f"== {host}")
        for base, test in pairs:
            r = subprocess.run([sys.executable, str(TOOL), str(DATA / host), "--base", base, "--test", test], capture_output=True, text=True)
            print(f"--- {test} against {base}\n{r.stdout.rstrip()}{r.stderr.rstrip()}")
        for a, (wall, busy) in sorted(arms(host).items()):
            w, b = st.median(wall), st.median(busy)
            print(f"  {a} n={len(wall)} wall {w:.1f} busy {b:.1f} gap {w - b:.1f} busy share {100 * b / w:.1f}% range {min(wall):.1f}-{max(wall):.1f}")


if __name__ == "__main__":
    main()
