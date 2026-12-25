#!/usr/bin/env python3
"""Regenerate the receipt's tables from data/: the paired summary (ane_block_pin_ab --base K --test P) and the per-arm wall, busy and gap medians.

  tables.py            run from anywhere; reads ../data/<host>/runs.txt and run<N>-<arm>.txt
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
    "base-m1": [("K", "P")],
    "m1-max": [("K", "P")],
}


def arms(host, data=None):
    """{arm: ([wall us/block], [busy us/block])} over the runs of one data directory.

    Every malformed shape is refused by name: a missing rounds header, a
    non-positive rounds count, a missing per-run file, a run file without
    its wall line, or a zero wall time would otherwise crash the table
    regeneration with AttributeError/ZeroDivisionError/FileNotFoundError on
    exactly the data directory that needs flagging."""
    data = data or DATA
    run_txt = data / host / "runs.txt"
    txt = run_txt.read_text()
    rounds_m = re.search(r"^rounds (\d+)", txt, re.M)
    if rounds_m is None:
        raise ValueError(f"{run_txt}: no 'rounds N' header; the data directory is truncated or hand-trimmed")
    rounds = int(rounds_m.group(1))
    if rounds <= 0:
        raise ValueError(f"{run_txt}: rounds must be positive, found {rounds}")
    out = collections.defaultdict(lambda: ([], []))
    for m in re.finditer(r"^run (\d+) arm=(\w) rc=0 busy_ns=(\d+) jobs=\d+", txt, re.M):
        n, a, busy = m.group(1), m.group(2), int(m.group(3))
        run_path = data / host / f"run{n}-{a}.txt"
        try:
            run_text = run_path.read_text()
        except OSError as exc:
            raise ValueError(f"{run_path}: missing per-run file ({exc.strerror})") from exc
        w = re.search(r"total wall ([\d.]+) ms / (\d+) rounds", run_text)
        if w is None:
            raise ValueError(f"{run_path}: no 'total wall N ms / N rounds' line")
        wall_ms, wall_rounds = float(w.group(1)), int(w.group(2))
        if wall_rounds <= 0:
            raise ValueError(f"{run_path}: wall rounds must be positive, found {wall_rounds}")
        if wall_ms <= 0:
            raise ValueError(f"{run_path}: wall time must be positive, found {wall_ms} ms")
        out[a][0].append(wall_ms * 1000 / wall_rounds)
        out[a][1].append(busy / 1000 / rounds)
    return out


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    data = DATA
    if "--data" in argv:
        i = argv.index("--data")
        if i + 1 >= len(argv):
            raise ValueError("--data needs a directory after it")
        data = Path(argv[i + 1])
    for host, pairs in ROWS.items():
        print(f"== {host}")
        for base, test in pairs:
            r = subprocess.run([sys.executable, str(TOOL), str(data / host), "--base", base, "--test", test], capture_output=True, text=True)
            print(f"--- {test} against {base}\n{r.stdout.rstrip()}{r.stderr.rstrip()}")
        for a, (wall, busy) in sorted(arms(host, data=data).items()):
            w, b = st.median(wall), st.median(busy)
            print(f"  {a} n={len(wall)} wall {w:.1f} busy {b:.1f} gap {w - b:.1f} busy share {100 * b / w:.1f}% range {min(wall):.1f}-{max(wall):.1f}")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError) as error:
        print(f"tables: {error}", file=sys.stderr)
        raise SystemExit(1)
