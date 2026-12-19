#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""First-call cost after an idle gap on a two-engine M6: engine against thread.

The dual-engine profile on the 2026-12-18 boot found one defect: engine 1's first call in the last dual arm of a block, after about
22 ms with no call on that engine, took roughly 0.85 ms longer in wall time than its reply ns says, and the next call was normal. Two
causes fit: the engine (or the driver in front of it) is slow to answer after an idle gap, or the new thread that makes the call starts
late on a CPU that was idle. This tool separates them. Every cell is a burst of K plain calls on one engine, made after a gap that
is counted from that engine's own previous call (a priming call opens each cell), by one of three submitters:
  P  the persistent main thread, asleep through the gap
  W  the persistent main thread, spinning through the gap (its CPU stays warm; the engine is idle)
  F  a new thread for every burst, the main thread asleep through the gap
  N  the persistent main thread asleep through the gap while the OTHER engine keeps making calls until the burst starts (opt-in, --modes)
  C  as N, but the burst is two fresh threads started together, one per engine, the cold engine's thread first (what the dual profile's
     last arm does; opt-in)
  R  as C with the other engine's thread started first (opt-in)
The cost of a call is its wall time minus the reply ns the engine reports. Late in P and W as well as F: the engine. Late only in F: the
thread. Cells are visited in a seeded shuffled order every round, so a drift in the machine cannot line up with a cell. Each call's
digest is checked against a solo reference and the run aborts on a difference.

usage: ane_wake_probe.py --spec spec.json [--k 3] [--rounds 25] [--gaps 0,2,5,10,22,50,100,500] [--seed 1] [--out result.json]
       ane_wake_probe.py --summarize result.json
"""
import argparse
import glob
import json
import random
import statistics as st
import threading
import time
from pathlib import Path

MODES = ("P", "W", "F")
_sleep = time.sleep


def _read_stats(path):
    with open(path) as fh:
        return fh.read()


def timed_calls(session, handles):
    out = []
    for h in handles:
        t0 = time.perf_counter_ns()
        ns, digest = session.call(h)
        out.append((time.perf_counter_ns() - t0, ns, digest))
    return out


def wait(mode, gap_s):
    if gap_s <= 0:
        return
    if mode == "W":
        end = time.perf_counter() + gap_s
        while time.perf_counter() < end:
            pass
    else:
        _sleep(gap_s)


def neighbor_busy(session, handles, refs, gap_s):
    """Keep the other engine calling for gap_s, then stop it before the burst; a wrong digest on it aborts the run."""
    stop, errors = threading.Event(), []

    def work():
        while not stop.is_set():
            for i, (_, _, digest) in enumerate(timed_calls(session, handles)):
                if digest != refs[i]:
                    errors.append(RuntimeError("neighbor call %d: digest differs from its solo reference" % i))
                    return
    t = threading.Thread(target=work, name="wake-neighbor")
    t.start()
    _sleep(gap_s)
    stop.set()
    t.join()
    if errors:
        raise errors[0]


def pair_start(mode, session, handles, neighbor, seq):
    """Two fresh threads started together, one per engine; the thread started first is wake-pair-1, the second wake-pair-2."""
    other_session, other_handles, _ = neighbor
    jobs = [("e", session, handles), ("o", other_session, other_handles)]
    if mode == "R":
        jobs.reverse()
    box = {}
    threads = [threading.Thread(target=lambda k=k, s=s, h=h: box.__setitem__(k, timed_calls(s, h)), name=f"wake-pair-{n}-{seq}")
               for n, (k, s, h) in enumerate(jobs, 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return box["e"], box["o"]


def burst(mode, session, handles, gap_s, seq, neighbor=None, stats=()):
    """(calls on the engine under test, calls on the other engine or None). stats: ane_stats nodes read once the gap is over and
    just before the first call, as profile-dual.py does at the start of every arm."""
    if mode in ("N", "C", "R") and gap_s > 0:
        neighbor_busy(*neighbor, gap_s)
    else:
        wait(mode, gap_s)
    for path in stats:
        _read_stats(path)
    if mode in ("C", "R"):
        return pair_start(mode, session, handles, neighbor, seq)
    if mode != "F":
        return timed_calls(session, handles), None  # P, W and N: the persistent main thread
    box = []
    t = threading.Thread(target=lambda: box.extend(timed_calls(session, handles)), name=f"wake-{seq}")
    t.start()
    t.join()
    return box, None


def run(sessions, handles, refs, gaps_ms, rounds, seed, modes=MODES, primes=(0,), stats_paths=(), blocked=False):
    """primes: the index of the handle the priming call runs. 0 is the burst's own first program (the earlier rows); -1 is the engine's
    last program, so the burst's first call is a different resident program than the engine's last call, as in the dual profile."""
    # with stats_paths every cell runs twice, with and without the stats nodes read just before the burst
    reads = (False, True) if stats_paths else (False,)
    cells = [(m, e, g, pr, rd) for m in modes for e in range(len(sessions)) for g in gaps_ms for pr in primes for rd in reads]
    rng = random.Random(seed)
    if blocked:
        # every round of a cell back to back, so the engine under test sees the same gap again and again, as in the dual profile
        schedule = [(rnd, cell) for cell in cells for rnd in range(rounds)]
    else:
        schedule = []
        for rnd in range(rounds):
            order = cells[:]
            rng.shuffle(order)
            schedule += [(rnd, cell) for cell in order]
    records = []
    seq = 0
    for rnd, (mode, e, gap, pr, rd) in schedule:
        seq += 1
        session, hs = sessions[e], handles[e]
        prime = timed_calls(session, [hs[pr]])
        calls, other = burst(mode, session, hs, gap / 1000.0, seq, (sessions[1 - e], handles[1 - e], refs[1 - e]),
                             stats_paths if rd else ())
        for eng, cs in ((e, calls), (1 - e, other)):
            for i, (_, _, digest) in enumerate(cs or ()):
                if digest != refs[eng][i]:
                    raise RuntimeError("engine %d call %d: digest differs from its solo reference" % (eng, i))
        rec = {"round": rnd, "mode": mode, "engine": e, "gap_ms": gap, "prime": pr, "stats": rd, "prime_wall_ns": prime[0][0],
               "wall_ns": [c[0] for c in calls], "reply_ns": [c[1] for c in calls]}
        if other:
            rec["other_wall_ns"], rec["other_reply_ns"] = [c[0] for c in other], [c[1] for c in other]
        records.append(rec)
    return records


def analyze(records):
    cells = {}
    for r in records:
        cells.setdefault((r["mode"], r["engine"], r["gap_ms"], r.get("prime", 0), r.get("stats", False)), []).append(r)
    rows = []
    for (mode, engine, gap, prime, stats), rs in sorted(cells.items()):
        first = sorted((r["wall_ns"][0] - r["reply_ns"][0]) / 1e3 for r in rs)
        second = [(r["wall_ns"][1] - r["reply_ns"][1]) / 1e3 for r in rs if len(r["wall_ns"]) > 1]
        row = {"mode": mode, "engine": engine, "gap_ms": gap, "prime": prime, "stats": stats, "n": len(rs), "first_med_us": st.median(first),
               "first_p90_us": first[int(0.9 * (len(first) - 1))], "frac_gt100": sum(x > 100 for x in first) / len(first),
               "second_med_us": st.median(second) if second else 0.0}
        others = [(r["other_wall_ns"][0] - r["other_reply_ns"][0]) / 1e3 for r in rs if "other_wall_ns" in r]
        if others:  # a pair mode: the other engine's first call, started with this one's
            row["other_frac_gt100"] = sum(x > 100 for x in others) / len(others)
        rows.append(row)
    return rows


def summary(rows):
    lines = ["cost = call wall minus reply ns; first call of a burst, after a gap counted from that engine's previous call",
             "mode engine gap_ms     n  first median   first p90   share over 100 us   second call median"]
    several = len({r.get("prime", 0) for r in rows}) > 1  # the prime is a column only when the run had more than one
    both = len({r.get("stats", False) for r in rows}) > 1  # so is the stats setting
    for r in rows:
        tag = ("  prime %+d" % r["prime"]) if several else ""
        tag += ("  stats read" if r.get("stats") else "  no stats read") if both else ""
        lines.append("  %s   engine %d  gap %-4d %3d  %9.1f us %9.1f us   %6.0f%%   %9.1f us%s"
                     % (r["mode"], r["engine"], r["gap_ms"], r["n"], r["first_med_us"], r["first_p90_us"], 100 * r["frac_gt100"], r["second_med_us"], tag))
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec")
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--rounds", type=int, default=25)
    ap.add_argument("--gaps", default="0,2,5,10,22,50,100,500")
    ap.add_argument("--modes", default="P,W,F")
    ap.add_argument("--primes", default="0")
    ap.add_argument("--stats-paths", help="comma-separated ane_stats nodes to read just before a burst; every cell then runs with and without "
                    "(explicit paths, not a glob: a wrapper that word-splits its arguments would expand a glob)")
    ap.add_argument("--blocked", action="store_true", help="run every round of a cell back to back instead of shuffling the cells each round")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out")
    ap.add_argument("--summarize")
    args = ap.parse_args()
    if args.summarize:
        print(summary(analyze(json.loads(Path(args.summarize).read_text())["records"])))
        return
    import ane_chain
    import ane_wavefront_bench as bench
    progs = json.loads(Path(args.spec).read_text())["programs"]
    half = len(progs) // 2
    paths = sorted(glob.glob("/sys/kernel/debug/*/resident"))[:2]
    if len(paths) != 2:
        raise SystemExit("need two resident engines, found %d" % len(paths))
    sessions = [ane_chain.open_resident(p).open() for p in paths]
    handles = [bench.retain_all(sessions[0], progs[:args.k]), bench.retain_all(sessions[1], progs[half:half + args.k])]
    try:
        refs = [[c[2] for c in timed_calls(sessions[i], handles[i])] for i in range(2)]
        for _ in range(3):  # warm-up passes, not recorded
            for i in range(2):
                timed_calls(sessions[i], handles[i])
        records = run(sessions, handles, refs, [int(g) for g in args.gaps.split(",")], args.rounds, args.seed, modes=tuple(args.modes.split(",")),
                      primes=tuple(int(p) for p in args.primes.split(",")),
                      stats_paths=tuple(args.stats_paths.split(",")) if args.stats_paths else (), blocked=args.blocked)
    finally:
        for i in range(2):
            bench.free_all(sessions[i], handles[i])
            sessions[i].close()
    if args.out:
        Path(args.out).write_text(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "k": args.k, "seed": args.seed,
                                              "records": records}))
    print(summary(analyze(records)))


if __name__ == "__main__":
    main()
