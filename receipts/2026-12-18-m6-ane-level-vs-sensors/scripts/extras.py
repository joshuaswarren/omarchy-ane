#!/usr/bin/env python3
"""Questions the level analysis leaves open, answered from the recorded data of one run directory.

    extras.py DIR

Per run: where in time the low-level windows fall, the level at the start and end of the run (median of the first and last 20 windows),
the 1 s window series range, and, for the two runs with a sampler, how far each temperature moved over the run (largest movers) and the
driver's device busy per job (ane_stats busy_ns / jobs) of both engines over the sampled span.
"""
import json
import sys
from pathlib import Path


def med(v):
    s = sorted(v)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def main(d):
    d = Path(d)
    for a in sorted(d.glob("[0-9][0-9]-*.analysis.json")):
        tag = a.name.split(".")[0]
        r = json.loads(a.read_text())
        s = r["series"]
        lv = r["levels"]
        print("== %s" % tag)
        print("windows %d, wall us min %.1f max %.1f, first-20 median %.1f, last-20 median %.1f"
              % (len(s), min(s), max(s), med(s[:20]), med(s[-20:])))
        if lv.get("split") is not None:
            low = [i for i, x in enumerate(s) if x <= lv["split"]]
            print("low-level windows (index of %d): %s  values %s" % (len(s), low, [round(s[i], 1) for i in low]))
        smp = d / (tag + ".samples")
        if smp.exists():
            rows = [json.loads(x) for x in smp.read_text().splitlines() if x]
            temps = sorted(k for k in rows[0] if k.startswith("temp"))
            mv = sorted(((max(r2[k] for r2 in rows) - min(r2[k] for r2 in rows), k) for k in temps), reverse=True)[:4]
            lab = r.get("labels", {})
            print("samples %d over %.0f s; temperature range over the run, largest four: %s"
                  % (len(rows), rows[-1]["t"] - rows[0]["t"], ", ".join("%s %s %.2f C" % (k, lab.get(k, ""), v) for v, k in mv)))
            allt = [r2[k] for r2 in rows for k in temps]
            print("all temperatures: min %.1f max %.1f C; fan %s rpm" % (min(allt), max(allt), sorted({r2["fan"] for r2 in rows})))
            for e in (0, 1):
                db = rows[-1]["busy_ns%d" % e] - rows[0]["busy_ns%d" % e]
                dj = rows[-1]["jobs%d" % e] - rows[0]["jobs%d" % e]
                if dj:
                    print("engine %d: %d jobs, device busy per job %.1f us over the sampled span" % (e, dj, db / dj / 1000))


if __name__ == "__main__":
    main(sys.argv[1])
