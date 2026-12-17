#!/usr/bin/env python3
"""Summarise ane-stream interleaved-order runs: per-run wall ratios against zero-copy, parity audit."""
import json
import re
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

ARM = re.compile(r"^(classic|zero-copy|pipeline|pipe3):\s+([0-9.]+) ms/request")
PAR = re.compile(r"(\d+)/(\d+) (zc|pipeline|pipe3)")
NAME = re.compile(r"^(matvec|add)-s(\d+)-([czpd]{3})\.txt$")


def parse(path):
    arms, parity, text = {}, [], path.read_text()
    for line in text.splitlines():
        m = ARM.match(line)
        if m:
            arms[m.group(1)] = float(m.group(2))
        if line.startswith("parity:"):
            parity += [(int(a), int(b), k) for a, b, k in PAR.findall(line)]
    return arms, parity, "STUCK" in text


def main(outdir):
    rows, bad = [], []
    for f in sorted(Path(outdir).glob("*.txt")):
        m = NAME.match(f.name)
        if not m:
            continue
        prog, seed, order = m.group(1), int(m.group(2)), m.group(3)
        arms, parity, stuck = parse(f)
        if stuck or any(a != b for a, b, _ in parity) or not parity:
            bad.append(f.name)
        rows.append({"prog": prog, "seed": seed, "order": order, "arms": arms, "parity": parity})
    out = {"runs": len(rows), "parity_failures": bad, "programs": {}}
    for prog in ("matvec", "add"):
        sel = [r for r in rows if r["prog"] == prog]
        ratios = defaultdict(list)
        lead = defaultdict(list)
        for r in sel:
            zc = r["arms"].get("zero-copy")
            if not zc:
                continue
            for arm in ("pipe3", "pipeline", "classic"):
                if arm in r["arms"]:
                    ratio = r["arms"][arm] / zc
                    ratios[arm].append(ratio)
                    if arm == "pipe3":
                        lead["d_first" if r["order"].index("d") < r["order"].index("z") else "z_first"].append(ratio)
        out["programs"][prog] = {
            "n_runs": len(sel),
            "zc_ms_median": st.median(r["arms"]["zero-copy"] for r in sel if "zero-copy" in r["arms"]),
            "ratio_vs_zc": {
                a: {"n": len(v), "median": round(st.median(v), 4), "min": round(min(v), 4), "max": round(max(v), 4)}
                for a, v in ratios.items()
            },
            "pipe3_by_lead": {k: {"n": len(v), "median": round(st.median(v), 4)} for k, v in lead.items()},
        }
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
