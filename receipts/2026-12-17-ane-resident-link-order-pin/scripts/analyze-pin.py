#!/usr/bin/env python3
"""Summarise one runs.txt written by run-pin.sh.

Per K: the linked-handle counts of each arm, tax per arm, the block-vs-group wall change in each aligned triple of runs
(each triple holds s, g and b once), device busy per job, whether every digest at that K is identical, and the tax the
changing-switch model predicts for g and b next to the measured value. Then the filed predictions are checked and printed
as HELD or MISSED. Exit 1 only for an integrity problem: a digest mismatch, a nonzero rc, a missing DONE line, an
unparsed run line or a K without 18 runs. A missed prediction is a result, not an error.
"""
import importlib.util
import re
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

spec = importlib.util.spec_from_file_location("model", Path(__file__).with_name("link-order-model.py"))
if spec is None or spec.loader is None:
    sys.exit("cannot load link-order-model.py next to this script")
model = importlib.util.module_from_spec(spec)
spec.loader.exec_module(model)

LINE = re.compile(
    r"^K=(\d+) arm=(\S+) run=(\S+) rc=(\d+) \| (\S+) programs=(\d+) wall_us=([\d.]+) busy_us=([\d.]+) "
    r"tax_us=(-?[\d.]+) jobs=(\d+) extra_handles=\d+ digest=([0-9a-f]+) group_rc=(-?\d+) own_tiles=(\d+) nres=(\S+)$"
)
KS = (7, 8, 10, 12)


def parse(path):
    rows, meta, done, bad = [], {}, False, []
    for raw in Path(path).read_text().splitlines():
        if raw.startswith("DONE"):
            done = True
        elif raw.startswith("STOP"):
            bad.append(raw)
        elif raw.startswith("K="):
            m = LINE.match(raw)
            if not m:
                bad.append("unparsed: " + raw[:80])
                continue
            g = m.groups()
            rows.append({"k": int(g[0]), "arm": g[1], "run": g[2], "rc": int(g[3]), "wall": float(g[6]),
                         "busy": float(g[7]), "tax": float(g[8]), "digest": g[10], "grc": int(g[11]),
                         "nres": g[13]})
        elif " " in raw:
            key, _, val = raw.partition(" ")
            meta[key] = val
    return rows, meta, done, bad


def main(path):
    rows, meta, done, bad = parse(path)
    if not done:
        bad.append("no DONE line")
    print(f"host {meta.get('host', '?')}  boot {meta.get('boot', '?')}  kernel {meta.get('kernel', '?')}  "
          f"head {meta.get('head', '?')}  n_calls {meta.get('n_calls', '?')}")
    floors = [r for r in rows if r["arm"] == "r"]
    floor = st.mean(r["tax"] for r in floors) if floors else float("nan")
    print(f"floor (repeat, no switching): tax {floor:6.2f} us ({len(floors)} runs)")
    byk = defaultdict(list)
    for r in rows:
        if r["arm"] in ("s", "g", "b"):
            byk[r["k"]].append(r)
    res = {}
    print(f"{'K':>2} {'nres g':<8} {'nres b':<8} {'tax s':>6} {'tax g':>6} {'tax b':>6} {'b-g tax':>8} {'model g':>8} {'model b':>8}"
          f" {'b vs g wall change per triple, %':<42} {'median':>7} {'busy b/g':>8} digest")
    for k in KS:
        rs = byk.get(k, [])
        if len(rs) != 18:
            bad.append(f"K={k} has {len(rs)} runs, want 18")
            continue
        if any(r["rc"] for r in rs):
            bad.append(f"K={k} nonzero rc")
            continue
        by = {a: [r for r in rs if r["arm"] == a] for a in "sgb"}
        tax = {a: st.mean(r["tax"] for r in by[a]) for a in "sgb"}
        trip = []
        for i in range(0, 18, 3):
            t = {r["arm"]: r for r in rs[i:i + 3]}
            if set(t) != {"s", "g", "b"}:
                bad.append(f"K={k} triple at run {i + 1} is not s,g,b once each")
                continue
            trip.append(100.0 * (t["b"]["wall"] - t["g"]["wall"]) / t["g"]["wall"])
        gch, bch = model.changing(model.sets_group(k)), model.changing(model.sets_block(k))
        mg = floor + gch / k * (tax["s"] - floor)
        mb = floor + bch / k * (tax["s"] - floor)
        digests = {r["digest"] for r in rs}
        if len(digests) != 1:
            bad.append(f"K={k} digest mismatch {sorted(digests)}")
        busy = st.mean(r["busy"] for r in by["b"]) / st.mean(r["busy"] for r in by["g"])
        ng, nb = sorted({r["nres"] for r in by["g"]}), sorted({r["nres"] for r in by["b"]})
        res[k] = {"gap": tax["g"] - tax["b"], "digest_ok": len(digests) == 1, "tax": tax, "model": (mg, mb)}
        print(f"{k:>2} {';'.join(ng)[:8]:<8} {';'.join(nb)[:8]:<8} {tax['s']:6.2f} {tax['g']:6.2f} {tax['b']:6.2f} {tax['b'] - tax['g']:+8.2f}"
              f" {mg:8.2f} {mb:8.2f} {' '.join(f'{x:+6.1f}' for x in trip):<42} {st.median(trip):+7.1f} {busy:8.3f}"
              f" {'identical' if len(digests) == 1 else 'MISMATCH'}")
    if bad:
        print("PROBLEMS: " + "; ".join(bad))
        return 1
    print("filed predictions (tax gap = group minus block, microseconds):")
    c = abs(res[7]["gap"])
    print(f"  K=7 control, both orders change the set at 2 of 7 switches: |gap| {c:5.2f}  limit 5.00  -> {'HELD' if c <= 5 else 'MISSED'}")
    for k in (8, 10, 12):
        print(f"  K={k:<2} block tax below group tax: gap {res[k]['gap']:+6.2f}  -> {'HELD' if res[k]['gap'] > 0 else 'MISSED'}")
    big = res[12]["gap"]
    print(f"  K=12 gap at least 10 us: {big:+6.2f} -> {'HELD' if big >= 10 else 'MISSED'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
