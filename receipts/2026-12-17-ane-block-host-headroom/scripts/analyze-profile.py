#!/usr/bin/env python3
"""Summarise one profile directory written by profile-block.sh (runs.txt, run<n>-<arm>.txt, ring<n>-<arm>.txt), or a stored copy where
those files are consolidated into raw.txt as `##RUN <n> <arm>` and `##RING <n> <arm>` sections.

Per arm (P pipelined default, S serial): the block wall (mean over rounds, per run), the driver's device busy per job over the
run (busy_ns / jobs) and the device floor per block (two jobs per block), the ring's device busy and host gap percentiles, and
how far the wall sits above the floor. Then the decision rule filed with the queue row is applied:
  host side closed       the pipelined block wall is within 15% of its device floor, so no dispatch or submission change can
                         win more than that and a default-on PR would be chasing noise;
  host side has headroom the pipelined block wall is 15% or more above its device floor.
When the runs are whole blocks of P S S P (a matched ABBA) it also prints, per block, the pipelined block wall against the serial one,
the sign count and median of those deltas, the device busy per job and ring tails per arm, and applies a second filed rule:
  pipelined default confirmed   the median block delta is 3% or more in favour of P;
  serial is faster              the median block delta is 3% or more in favour of S;
  no difference worth a change  anything inside 3%.
Exit 1 on an integrity problem: a missing DONE, a nonzero rc, an unparsed file, a digest mismatch or fewer than 4 runs per arm.
"""
import re
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

WALL = re.compile(r"total wall ([\d.]+) ms / (\d+) rounds = ([\d.]+) ms mean .*median block ([\d.]+) ms; device-sum ([\d.]+) ms/block")
RUNLINE = re.compile(r"^run (\d+) arm=(\w) rc=(\d+) busy_ns=(\d+) jobs=(\d+)")
BUSY = re.compile(r"device busy .*p10\s+([\d.]+) p50\s+([\d.]+) p90\s+([\d.]+) max\s+([\d.]+)")
GAP = re.compile(r"host gap .*p10\s+([\d.]+) p50\s+([\d.]+) p90\s+([\d.]+) max\s+([\d.]+)")
TASKS = re.compile(r"busy @ tasks=(\d+) .*p10\s+([\d.]+) p50\s+([\d.]+) p90\s+([\d.]+)")
CALLS = re.compile(r"^calls (\d+)")


def abba(arms):
    """Matched ABBA: run i of an arm is paired with the block it sits in (P S S P)."""
    pr, sr = arms["P"], arms["S"]
    nb = len(pr) // 2
    deltas, bdelta, gdelta = [], [], []
    for i in range(nb):
        p = st.mean(r["wall"] for r in pr[2 * i:2 * i + 2])
        s = st.mean(r["wall"] for r in sr[2 * i:2 * i + 2])
        deltas.append(100.0 * (p - s) / s)
        bdelta.append(100.0 * (st.mean(r["per_job"] for r in pr[2 * i:2 * i + 2]) / st.mean(r["per_job"] for r in sr[2 * i:2 * i + 2]) - 1))
        gdelta.append(st.mean(r["gap50"] for r in pr[2 * i:2 * i + 2]) - st.mean(r["gap50"] for r in sr[2 * i:2 * i + 2]))
    med = st.median(deltas)
    print(f"matched ABBA, {nb} blocks of P S S P ({len(pr)} P runs, {len(sr)} S runs):")
    print(f"  block wall, pipelined vs serial: median {med:+.2f}%  mean {st.mean(deltas):+.2f}%  range {min(deltas):+.2f}% to {max(deltas):+.2f}%  "
          f"pipelined faster in {sum(d < 0 for d in deltas)} of {nb} blocks")
    print(f"  per-run wall, median of runs: P {st.median(r['wall'] for r in pr):.1f} us  S {st.median(r['wall'] for r in sr):.1f} us")
    print(f"  driver busy per job, pipelined vs serial: median {st.median(bdelta):+.1f}%  higher in {sum(d > 0 for d in bdelta)} of {nb} blocks")
    print(f"  ring host gap p50, pipelined minus serial: median {st.median(gdelta):+.1f} us")
    print(f"  tails (median over runs of the ring max): device busy P {st.median(r['busymax'] for r in pr):.0f} us  S {st.median(r['busymax'] for r in sr):.0f} us;"
          f" host gap P {st.median(r['gapmax'] for r in pr):.0f} us  S {st.median(r['gapmax'] for r in sr):.0f} us")
    verdict = ("pipelined default confirmed" if med <= -3 else "serial is faster" if med >= 3 else "no difference worth a change")
    print(f"decision rule (3% of block wall): {verdict}")


def main(d):
    d = Path(d)
    bad, meta, done = [], {}, False
    runs = {}
    digests = {}
    for line in (d / "runs.txt").read_text().splitlines():
        m = RUNLINE.match(line)
        if m:
            runs[int(m[1])] = {"arm": m[2], "rc": int(m[3]), "busy_ns": int(m[4]), "jobs": int(m[5])}
        elif line.startswith("DONE"):
            done = True
        elif " y_sha256=" in line:
            digests[int(line.split()[1])] = line.split("y_sha256=")[1]
        elif line.startswith(("ABORT", "PARITY")):
            bad.append(line)
        elif " " in line:
            k, _, v = line.partition(" ")
            meta[k] = v
    if not done:
        bad.append("no DONE line")
    arms = defaultdict(list)
    ordered = []
    blocks, cur = {}, None
    if (d / "raw.txt").exists():
        for line in (d / "raw.txt").read_text().splitlines(keepends=True):
            m = re.match(r"^##(RUN|RING) (\d+) (\w)$", line.strip())
            if m:
                cur = (m[1], int(m[2]), m[3])
                blocks[cur] = []
            elif cur:
                blocks[cur].append(line)

    def text_of(kind, n, arm):
        if blocks:
            return "".join(blocks[(kind, n, arm)])
        return (d / f"{kind.lower()}{n}-{arm}.txt").read_text()

    for n, r in sorted(runs.items()):
        if r["rc"]:
            bad.append(f"run {n} rc {r['rc']}")
            continue
        try:
            run_text, ring = text_of("RUN", n, r["arm"]), text_of("RING", n, r["arm"])
        except (KeyError, FileNotFoundError):
            bad.append(f"run {n}: output missing")
            continue
        w = WALL.search(run_text)
        if not w:
            bad.append(f"run {n}: wall line not parsed")
            continue
        b, g, c = BUSY.search(ring), GAP.search(ring), CALLS.search(ring)
        if not (b and g and c):
            bad.append(f"run {n}: ring not parsed")
            continue
        groups = {int(t[0]): float(t[2]) for t in TASKS.findall(ring)}
        ordered.append(r["arm"])
        arms[r["arm"]].append({
            "wall": float(w[1]) * 1000 / int(w[2]), "median": float(w[4]) * 1000, "rounds": int(w[2]), "devsum": float(w[5]) * 1000,
            "per_job": r["busy_ns"] / r["jobs"] / 1000, "busy50": float(b[2]), "gap50": float(g[2]),
            "calls": int(c[1]), "groups": groups,
            "busymax": float(b[4]), "gapmax": float(g[4]), "gap_p90": float(g[3])})
    if len({digests.get(n) for n in runs}) != 1:
        bad.append("digest mismatch across runs")
    print(f"host {meta.get('host', '?')}  boot {meta.get('boot', '?')}  kernel {meta.get('kernel', '?')}  head {meta.get('head', '?')}  rounds {meta.get('rounds', '?')}  "
          f"resident linking {'on' if meta.get('resident', '1') == '1' else 'OFF'}")
    res = {}
    print(f"{'arm':>3} {'runs':>4} {'wall/block':>10} {'median':>7} {'busy/job':>8} {'floor/block':>11} {'printed dev-sum':>15} {'wall/floor':>10} {'above floor':>11} {'ring busy p50':>14} {'groups':<12} {'gap p50':>7}")
    for a in "PS":
        rs = arms.get(a, [])
        if len(rs) < 4:
            bad.append(f"arm {a} has {len(rs)} usable runs, want at least 4")
            continue
        wall = st.mean(r["wall"] for r in rs)
        floor = 2 * st.mean(r["per_job"] for r in rs)
        groups = sorted({k: st.mean(r["groups"].get(k, float("nan")) for r in rs) for k in rs[0]["groups"]}.items())
        res[a] = {"wall": wall, "floor": floor}
        print(f"{a:>3} {len(rs):>4} {wall:10.1f} {st.mean(r['median'] for r in rs):7.1f} {floor / 2:8.1f} {floor:11.1f} {st.mean(r['devsum'] for r in rs):15.1f} {wall / floor:10.3f} {wall - floor:+9.1f}us"
              f" {st.mean(r['busy50'] for r in rs):14.1f} {','.join(f'{k}:{v:.0f}' for k, v in groups):<12} {st.mean(r['gap50'] for r in rs):7.1f}")
    if bad:
        print("PROBLEMS: " + "; ".join(bad))
        return 1
    if len(ordered) >= 16 and len(ordered) % 4 == 0 and ordered == list("PSSP") * (len(ordered) // 4):
        abba(arms)
    over = (res["P"]["wall"] - res["P"]["floor"]) / res["P"]["wall"] * 100
    print(f"pipelined block is {res['P']['wall'] - res['P']['floor']:+.1f} us ({over:.1f}% of its wall) above the device floor; "
          f"serial is {res['S']['wall'] - res['S']['floor']:+.1f} us above it")
    print("decision rule (15% of wall): " + ("host side closed" if over < 15 else "host side has headroom"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
