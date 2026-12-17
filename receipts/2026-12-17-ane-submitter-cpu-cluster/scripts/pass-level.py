#!/usr/bin/env python3
"""Pin A/B on a basis of whole passes: the mean call wall of each pass, medians over passes, per arm and per label.

usage: pass-level.py <data dir with one directory per run, each holding result.json from ane_cpu_pin_ab.py>
The tool's own summary takes medians over single calls. A pass of the base M1 block is two programs of different length (and
of the M6 spec eight), so a median over calls sits between modes; the pass mean does not.
"""
import json
import statistics as st
import sys
from pathlib import Path

for d in sorted(Path(sys.argv[1]).iterdir()):
    f = d / "result.json"
    if not f.exists():
        continue
    r = json.loads(f.read_text())
    pp = r["meta"]["calls_per_pass"]
    per = {"F": [], "S": []}
    arm_meds = {"F": [], "S": []}
    for a in r["arms"]:
        if a["label"] not in per:
            continue
        w = a["wall_ns"]
        passes = [sum(w[i * pp:(i + 1) * pp]) / pp for i in range(len(w) // pp)]
        per[a["label"]] += passes
        arm_meds[a["label"]].append(st.median(passes) / 1e3)
    fm, sm = st.median(per["F"]), st.median(per["S"])
    print(f"{d.name}: median pass F {fm / 1e3:.1f} us over {len(per['F'])} passes, S {sm / 1e3:.1f} us over {len(per['S'])}, S over F {100 * (sm / fm - 1):+.1f}%")
    for lab in "FS":
        m = arm_meds[lab]
        print(f"   {lab} arm medians (us): " + " ".join(f"{x:.1f}" for x in m) + f"   spread {100 * (max(m) / min(m) - 1):.1f}%")
