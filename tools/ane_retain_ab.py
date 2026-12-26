#!/usr/bin/env python3
"""Retain one program set per engine on a dual-ANE host: one engine after the other (arm S) against both engines at once, one
thread per engine (arm D), interleaved S D D S ... and run-paired.

Each cycle: retain every program of every engine (wall timed), call every retained program once serially (digest of each call),
free everything (wall timed; always, also after a failure). Arm S retains and frees one engine after the other, arm D both at once.
Every digest of every cycle must equal the first cycle's: concurrent retains and frees must not change what a program computes (a
program retained after a concurrent free must answer as before). The walls compared are the retain wall and the free wall, each
alone; the calls are in neither.

  ane_retain_ab.py --spec spec32.json [--n 16] [--cycles 12] --json out.json      (live; needs both debugfs resident nodes)
  ane_retain_ab.py --summarize out.json
"""
import argparse
import glob
import json
import math
import statistics as st
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ane_wavefront  # noqa: E402


class RetainError(Exception):
    pass


def cycle(arm, engines, prog_sets, retain_fn, clock=time.perf_counter_ns):
    """One cycle; returns {"retain_ns", "free_ns", "digests": [[per program] per engine]}. Both arms go through
    ane_wavefront.parallel_retain and parallel_free, the functions the loaders use: S with parallel=False, D with parallel=True.
    Every handle is freed after a failure too; a free that fails on an otherwise good cycle raises RetainError."""
    jobs = [((e, i), e, p) for e, progs in enumerate(prog_sets) for i, p in enumerate(progs)]
    handles = [[] for _ in engines]
    out, free_err = None, None
    try:
        t0 = clock()
        got = ane_wavefront.parallel_retain(engines, jobs, retain_fn, parallel=(arm == "D"))
        wall = clock() - t0
        for (e, i), (_idx, h) in sorted(got.items()):
            handles[e].append(h)
        digests = [[eng.call(h)[1] for h in handles[i]] for i, eng in enumerate(engines)]
        out = {"retain_ns": wall, "digests": digests}
    finally:
        t0 = clock()
        try:
            ane_wavefront.parallel_free(engines, handles, parallel=(arm == "D"))
        except Exception as exc:        # noqa: BLE001  after a failure the original error is the one that matters
            free_err = exc
        free_ns = clock() - t0
    if free_err is not None:
        raise RetainError("free failed on an otherwise good cycle (arm %s): %r" % (arm, free_err)) from free_err
    out["free_ns"] = free_ns
    return out


def run(engines, prog_sets, retain_fn, order="SDDS" * 3, clock=time.perf_counter_ns, free_out=None):
    """Returns [(arm, retain_ns)]; with free_out a list, also appends (arm, free_ns) per cycle in the same order."""
    cycles, ref = [], None
    for arm in order:
        c = cycle(arm, engines, prog_sets, retain_fn, clock)
        if ref is None:
            ref = c["digests"]
        elif c["digests"] != ref:
            raise RetainError("digest of a retained program differs from the first cycle (arm %s, cycle %d)" % (arm, len(cycles) + 1))
        cycles.append((arm, float(c["retain_ns"])))
        if free_out is not None:
            free_out.append((arm, float(c["free_ns"])))
    return cycles


def summarize(cycles):
    if not ({"S", "D"} <= {a for a, _ in cycles}):
        raise RetainError("need cycles of both arms, S and D")
    med = {arm: st.median(v for a, v in cycles if a == arm) for arm in ("S", "D")}
    pcts = []
    for i, (a, v) in enumerate(cycles):
        if a != "D":
            continue
        refs = []
        for rng in (range(i - 1, -1, -1), range(i + 1, len(cycles))):
            for j in rng:
                if cycles[j][0] == "S":
                    refs.append(cycles[j][1])
                    break
        if refs:
            pcts.append(100 * (1 - v / st.mean(refs)))
    return {"median_ns": med, "saving_pct": st.median(pcts), "pairs_pct": pcts, "n_pairs": len(pcts),
            "faster_in": sum(1 for x in pcts if x > 0)}


def render(s, free=None, what="retain"):
    text = ("%s wall, median over cycles: one engine after the other %.2f ms, both at once %.2f ms\n"
            "both at once faster by %+.1f %% (median over %d paired cycles; faster in %d of %d)\n"
            "per paired cycle: %s %%" % (what, s["median_ns"]["S"] / 1e6, s["median_ns"]["D"] / 1e6, s["saving_pct"], s["n_pairs"],
                                         s["faster_in"], s["n_pairs"], " ".join("%+.1f" % x for x in s["pairs_pct"])))
    return text if free is None else text + "\n" + render(free, what="free")


def _receipt_cycles(doc, key):
    """Receipt rows -> [(arm, wall_ns)]: every row is [arm, positive finite ns];
    anything else is refused, not crashed on or averaged in as nan."""
    rows = doc.get(key)
    if rows is None:
        return None
    if not isinstance(rows, list):
        raise RetainError("malformed receipt: %s is not a list" % key)
    out = []
    for i, row in enumerate(rows):
        try:
            ok = (isinstance(row, (list, tuple)) and len(row) == 2
                  and isinstance(row[0], str)
                  and not isinstance(row[1], bool) and isinstance(row[1], (int, float))
                  and math.isfinite(row[1]) and row[1] > 0)
        except OverflowError:
            # a JSON whole number past the float range overflows isfinite
            # itself (#1031's _finite): refused, not a traceback
            ok = False
        if not ok:
            raise RetainError("malformed receipt: %s[%d] is not [arm, positive finite wall_ns]" % (key, i))
        out.append((row[0], float(row[1])))
    return out


def live(args):
    import ane_chain
    from ane_wavefront_bench import _iv
    progs = json.loads(Path(args.spec).read_text())["programs"]
    if len(progs) < 2 * args.n:
        raise RetainError("spec has %d programs, need %d" % (len(progs), 2 * args.n))
    paths = sorted(glob.glob("/sys/kernel/debug/*/resident"))
    engines = [ane_chain.open_resident(paths[i]).open() for i in (0, 1)]
    # the same program files on both engines: engine 1 retains the first n programs too (the engine-solo receipt showed the engines agree)
    sets = [progs[:args.n], progs[:args.n]]

    def retain_fn(eng, p):
        rp = p["runProg"]
        return eng.retain(Path(p["file"]).name, _iv(rp["bufs"]), _iv(rp["text"]), _iv(rp["text_const"]), _iv(rp["kern"]), _iv(rp["kern_slot"]))
    free = []
    cycles = run(engines, sets, retain_fn, order=("SDDS" * (args.cycles // 4)), free_out=free)
    Path(args.json).write_text(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "n": args.n,
                                           "engines": paths[:2], "cycles": [[a, w] for a, w in cycles],
                                           "free_cycles": [[a, w] for a, w in free]}, indent=1))
    print(render(summarize(cycles), summarize(free)))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--spec")
    ap.add_argument("--n", type=int, default=16)
    ap.add_argument("--cycles", type=int, default=12, help="a multiple of 4")
    ap.add_argument("--json")
    ap.add_argument("--summarize")
    a = ap.parse_args(argv)
    if a.summarize:
        try:
            with open(a.summarize) as fh:
                doc = json.load(fh)
            if not isinstance(doc, dict):
                raise RetainError("malformed receipt: top level is not an object")
            cycles, free = _receipt_cycles(doc, "cycles"), _receipt_cycles(doc, "free_cycles")
            if cycles is None:
                raise RetainError("malformed receipt: no cycles")
            print(render(summarize(cycles), summarize(free) if free else None))
        except (OSError, ValueError, RetainError) as e:
            print("refused: %s" % e, file=sys.stderr)
            return 2
        return 0
    if not (a.spec and a.json) or a.cycles % 4:
        ap.error("--spec and --json are required, and --cycles must be a multiple of 4")
    live(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
