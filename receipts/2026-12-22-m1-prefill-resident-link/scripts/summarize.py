#!/usr/bin/env python3
"""Recompute the README table from data/legs.json."""
import json
import statistics
from pathlib import Path

legs = json.loads((Path(__file__).parent.parent / "data/legs.json").read_text())
for rows in sorted({r["rows"] for r in legs}):
    mine = [r for r in legs if r["rows"] == rows]
    wall = {a: [r["wall_ms"] for r in mine if r["arm"] == a] for a in "ABK"}
    med = {a: statistics.median(v) for a, v in wall.items()}
    execs = 2 * (mine[0]["plan"].count("+") + 1)
    print(f"{rows} plan={mine[0]['plan']}",
          *(f"{a}={med[a]:.3f}[{min(wall[a]):.3f},{max(wall[a]):.3f}]"
            f"n{len(wall[a])}" for a in "ABK"),
          f"B/A={100 * (med['B'] / med['A'] - 1):+.1f}%",
          f"saved={1000 * (med['A'] - med['B']) / execs:.1f}us/exec",
          f"overlap={max(wall['B']) >= min(wall['A'])}",
          f"digests={len({r['sha'] for r in mine})}",
          f"jobs_exact={all(r['jobs'] == r['want_jobs'] for r in mine)}")
