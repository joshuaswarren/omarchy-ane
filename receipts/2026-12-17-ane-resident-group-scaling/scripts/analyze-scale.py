#!/usr/bin/env python3
"""Summarise one runs.txt written by run-group-scale.sh.

For each K it pairs the adjacent s/g runs (the order is s g g s s g g s), reports the per-pair wall and tax change
of the linked arm, whether the driver's busy time per job stayed equal, whether every output digest is identical
(s and g, all runs), and what ane_resident_group returned with each program's linked-handle count. Exits 1 on a
digest mismatch, a nonzero rc, a missing DONE line or fewer than 8 runs for a K.
"""
import re
import statistics as st
import sys
from collections import defaultdict

LINE = re.compile(
    r"^K=(\d+) arm=(\S+) run=(\S+) rc=(\d+) \| (\S+) programs=(\d+) wall_us=([\d.]+) busy_us=([\d.]+) "
    r"tax_us=(-?[\d.]+) jobs=(\d+) extra_handles=\d+ digest=([0-9a-f]+) group_rc=(-?\d+) own_tiles=(\d+) nres=(\S+)$"
)


def parse(path):
    rows, meta, done = [], {}, False
    with open(path) as fh:
        lines = fh.read().splitlines()
    for raw in lines:
        raw = raw.rstrip("\n")
        if raw.startswith("DONE"):
            done = True
            continue
        m = LINE.match(raw)
        if m:
            g = m.groups()
            rows.append({"k": int(g[0]), "arm": g[1], "run": g[2], "rc": int(g[3]), "wall": float(g[6]),
                         "busy": float(g[7]), "tax": float(g[8]), "digest": g[10], "grc": int(g[11]),
                         "own": int(g[12]), "nres": g[13]})
        elif raw.startswith("K="):
            rows.append({"k": int(raw.split()[0][2:]), "arm": "BAD", "run": "?", "rc": 1, "raw": raw})
        elif " " in raw and not raw.startswith("STOP"):
            key, _, val = raw.partition(" ")
            meta[key] = val
    return rows, meta, done


def main(path):
    rows, meta, done = parse(path)
    bad = []
    if not done:
        bad.append("no DONE line")
    print(f"host {meta.get('host','?')}  boot {meta.get('boot','?')}  kernel {meta.get('kernel','?')}  head {meta.get('head','?')}  n_calls {meta.get('n_calls','?')}")
    floors = [r for r in rows if r["arm"] == "r"]
    if floors:
        print(f"floor (repeat, no switching): tax {st.mean(r['tax'] for r in floors):6.2f} us  wall {st.mean(r['wall'] for r in floors):7.2f} us  ({len(floors)} runs)")
    byk = defaultdict(list)
    for r in rows:
        if r["arm"] in ("s", "g") or r["arm"] == "BAD":
            byk[r["k"]].append(r)
    print(f"{'K':>2} {'own':>3} {'group_rc':>8} {'nres per program':<22} {'tax s':>7} {'tax g':>7} {'wall s':>8} {'wall g':>8}"
          f" {'g vs s wall (4 pairs, %)':<30} {'median':>7} {'busy g/s':>8} {'(median)':>8} digest")
    for k in sorted(byk):
        rs = byk[k]
        if any(r["rc"] for r in rs) or any(r["arm"] == "BAD" for r in rs):
            bad.append(f"K={k} nonzero rc or unparsed line")
            continue
        if len(rs) != 8:
            bad.append(f"K={k} has {len(rs)} runs, want 8")
        s = [r for r in rs if r["arm"] == "s"]
        g = [r for r in rs if r["arm"] == "g"]
        pairs = []
        for i in range(0, len(rs) - 1, 2):
            a, b = rs[i], rs[i + 1]
            if {a["arm"], b["arm"]} == {"s", "g"}:
                ps, pg = (a, b) if a["arm"] == "s" else (b, a)
                pairs.append(100.0 * (pg["wall"] - ps["wall"]) / ps["wall"])
        digests = {r["digest"] for r in rs}
        if len(digests) != 1:
            bad.append(f"K={k} digest mismatch: {sorted(digests)}")
        grc = sorted({r["grc"] for r in g})
        nres = sorted({r["nres"] for r in g})
        own = sorted({r["own"] for r in rs})
        ms, mg = st.mean(r["wall"] for r in s), st.mean(r["wall"] for r in g)
        ts, tg = st.mean(r["tax"] for r in s), st.mean(r["tax"] for r in g)
        busy = st.mean(r["busy"] for r in g) / st.mean(r["busy"] for r in s)
        busy_med = st.median(r["busy"] for r in g) / st.median(r["busy"] for r in s)
        ptxt = " ".join(f"{p:+6.1f}" for p in pairs)
        print(f"{k:>2} {','.join(map(str, own)):>3} {','.join(map(str, grc)):>8} {';'.join(nres):<22} {ts:7.2f} {tg:7.2f} {ms:8.2f} {mg:8.2f}"
              f" {ptxt:<30} {st.median(pairs):+7.1f} {busy:8.3f} {busy_med:8.3f} {'identical' if len(digests) == 1 else 'MISMATCH'}")
    if bad:
        print("PROBLEMS: " + "; ".join(bad))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
