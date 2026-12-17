#!/usr/bin/env python3
"""Post-hoc comparison of two cost models against the measured tax of the g and b arms (data/m1, data/m1max).

Both models take the unlinked tax of the same K and the repeat floor from the same host and write
  tax = floor + (cost of the cycle / cost of the same cycle unlinked) x (unlinked tax - floor).
  model-1  cost = number of switches whose named buffer set changes (the count filed before the runs; the model the group-scaling
           receipt used)
  model-2  cost = programs swapped per cycle, the sum over the K switches of |N(i) xor N(i+1)| where N(i) is the set of programs
           whose buffers job i names; an unlinked switch swaps 2 programs, so the unlinked cycle costs 2K.
Model-2 was written after the block runs and fitted to nothing: it has no free parameter. Run from the receipt directory.
"""
import importlib.util
import re
import statistics as st
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("model", HERE / "link-order-model.py")
if spec is None or spec.loader is None:
    sys.exit("cannot load link-order-model.py")
model = importlib.util.module_from_spec(spec)
spec.loader.exec_module(model)

PAT = re.compile(r"^K=(\d+) arm=([sgbr]) run=\S+ rc=0 \| \S+ programs=\d+ wall_us=[\d.]+ busy_us=[\d.]+ tax_us=(-?[\d.]+)")


def units(sets):
    k = len(sets)
    return sum(len(sets[i] ^ sets[(i + 1) % k]) for i in range(k))


worst = 0.0
for host, name in (("m1", "13-inch M1"), ("m1max", "16-inch M1 Max")):
    rows = []
    for line in (HERE.parent / "data" / host / "runs.txt").read_text().splitlines():
        m = PAT.match(line)
        if m:
            rows.append((int(m[1]), m[2], float(m[3])))
    floor = st.mean(t for _, a, t in rows if a == "r")
    print(f"{name}: repeat floor {floor:.2f} us")
    print("  K arm programs-swapped  measured  model-1 (miss)    model-2 (miss)")
    for k in (7, 8, 10, 12):
        s = st.mean(t for kk, a, t in rows if kk == k and a == "s")
        for arm, sets in (("g", model.sets_group(k)), ("b", model.sets_block(k))):
            meas = st.mean(t for kk, a, t in rows if kk == k and a == arm)
            m1 = floor + model.changing(sets) / k * (s - floor)
            m2 = floor + units(sets) / (2 * k) * (s - floor)
            worst = max(worst, abs(m2 - meas))
            print(f"  {k:>2}  {arm}  {units(sets):>10}/{2 * k:<3} {meas:9.2f}  {m1:7.2f} ({m1 - meas:+6.2f})  {m2:7.2f} ({m2 - meas:+6.2f})")
print(f"largest model-2 miss over all 16 cells: {worst:.2f} us")
