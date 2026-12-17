#!/usr/bin/env python3
"""Wall time above the final level in the first 400 ms of each burst, in ms, with a control over 400-800 ms.

usage: abs-cost.py <data dir holding one directory per run, each with result.json>
For a burst: the mean call wall of each whole pass, minus the median of the last quarter of the burst, times the calls of the
pass, summed over the passes that start in the window. The control applies the same sum to the 400-800 ms window, where a
start-of-burst effect should be over; it is not zero because a mean over a right-skewed set of passes sits above its median.
"""
import json
import statistics as st
import sys
from pathlib import Path


def extra_ms(burst, pp, lo_ms, hi_ms):
    w, o = burst["wall_ns"], burst["offset_ns"]
    n = len(w) // pp
    pw = [sum(w[i * pp:(i + 1) * pp]) / pp for i in range(n)]
    po = [o[i * pp] for i in range(n)]
    final = st.median(x for t, x in zip(po, pw) if t >= 0.75 * po[-1])
    return sum((x - final) * pp for t, x in zip(po, pw) if lo_ms * 1e6 <= t < hi_ms * 1e6) / 1e6


for d in sorted(Path(sys.argv[1]).iterdir()):
    f = d / "result.json"
    if not f.exists():
        continue
    r = json.loads(f.read_text())
    pp = r["meta"]["calls_per_pass"]
    first = [extra_ms(b, pp, 0, 400) for b in r["bursts"]]
    ctl = [extra_ms(b, pp, 400, 800) for b in r["bursts"]]
    print(f"{d.name:28s} first 400 ms, ms per burst: " + " ".join(f"{x:+.1f}" for x in first)
          + f"   median {st.median(first):+.1f}; control 400-800 ms median {st.median(ctl):+.1f}")
