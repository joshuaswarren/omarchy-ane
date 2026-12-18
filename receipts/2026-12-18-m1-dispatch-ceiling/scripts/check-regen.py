#!/usr/bin/env python3
"""Regenerate every analysis in this receipt from the raw run files and check each line against the summary the host wrote.

Run from anywhere: python3 receipts/2026-12-18-m1-dispatch-ceiling/scripts/check-regen.py
Checks, per chip: the host-share summary (tools/ane_hostshare.py over runs.txt) and, per batch size, the batched-exec A/B
(tools/ane_batch_ab.py over the kN directory of batch-round2). Exit 1 if any regenerated line is not in the host's summary.
"""
import pathlib
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parents[3]
DATA = REPO / "receipts" / "2026-12-18-m1-dispatch-ceiling" / "data"
TOOLS = REPO / "tools"


def regen(cmd):
    r = subprocess.run([sys.executable, *cmd], capture_output=True, text=True, cwd=REPO, check=False)
    if r.returncode:
        sys.exit(f"{' '.join(cmd)} failed: {r.stderr.strip()}")
    return r.stdout.splitlines()


bad = 0
for chip in ("base-m1", "m1-max"):
    jobs = [(DATA / chip / "hostshare" / "summary.txt", [str(TOOLS / "ane_hostshare.py"), "--summarize", str(DATA / chip / "hostshare" / "runs.txt")])]
    for k in (2, 4, 8, 16):
        jobs.append((DATA / chip / "batch-round2" / "summary.txt", [str(TOOLS / "ane_batch_ab.py"), str(DATA / chip / "batch-round2" / f"k{k}")]))
    for summary, cmd in jobs:
        have = set(summary.read_text().splitlines())
        for line in regen(cmd):
            if line not in have:
                bad += 1
                print(f"MISSING in {summary.relative_to(REPO)}: {line}")
print("regeneration matches" if not bad else f"{bad} line(s) differ")
sys.exit(1 if bad else 0)
