#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Engine-solo A/B on a dual-ANE host: the SAME programs retained on each engine, run serially one engine at a time in an
interleaved order (0 1 1 0 0 1 1 0 ...), and how much faster one engine is than the other.

The dual-engine wavefront bench retains different programs on the two engines, so its per-engine busy time per job mixes engine
speed with program mix. This isolates the engine. Every call's digest must equal the first engine-0 pass's digest for the same
position (the engines must agree on the output), or the run is refused.

  ane_engine_solo_ab.py --spec spec32.json [--n 16] [--passes 24] [--blocks 16] --json out.json
  ane_engine_solo_ab.py --summarize out.json
"""
import argparse
import glob
import json
import statistics as st
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


class SoloError(Exception):
    pass


def run_block(session, handles, clock=time.perf_counter_ns):
    """One pass: every handle called once, in order. Returns (wall ns, [digest per handle])."""
    t0 = clock()
    digests = []
    for h in handles:
        _ns, d = session.call(h)
        digests.append(d)
    return clock() - t0, digests


def ab(sessions, handle_sets, order, passes, clock=time.perf_counter_ns):
    """order: engine index per block. Returns [(engine, median pass wall ns)] in run order."""
    ref = None
    blocks = []
    for e in order:
        walls = []
        for _ in range(passes):
            wall, digests = run_block(sessions[e], handle_sets[e], clock)
            if ref is None:
                ref = digests
            elif digests != ref:
                bad = next(i for i, (a, b) in enumerate(zip(digests, ref)) if a != b)
                raise SoloError("digest of program %d on engine %d differs from the first run (%x against %x)" % (bad, e, digests[bad], ref[bad]))
            walls.append(wall)
        blocks.append((e, st.median(walls)))
    return blocks


def summarize(blocks):
    """Engine 1 against engine 0: pooled medians, and each engine-1 block against the mean of the nearest engine-0 blocks before and
    after it in run order. paired_pct is positive when engine 1 is faster."""
    if not ({0, 1} <= {e for e, _ in blocks}):
        raise SoloError("need blocks of both engines")
    med = {e: st.median(w for x, w in blocks if x == e) for e in (0, 1)}
    pcts = []
    for i, (e, w) in enumerate(blocks):
        if e != 1:
            continue
        refs = []
        for rng in (range(i - 1, -1, -1), range(i + 1, len(blocks))):
            for j in rng:
                if blocks[j][0] == 0:
                    refs.append(blocks[j][1])
                    break
        if refs:
            pcts.append(100 * (1 - w / st.mean(refs)))
    return {"median_ns": med, "paired_pct": st.median(pcts), "n_pairs": len(pcts),
            "engine_faster_in": {1: sum(1 for p in pcts if p > 0)}}


def render(s):
    return ("pass wall, median over blocks: engine 0 %.1f us, engine 1 %.1f us\n"
            "engine 1 faster than engine 0 by %+.1f %% (median of %d paired blocks, positive = engine 1 faster; engine 1 faster in %d of %d)" % (
                s["median_ns"][0] / 1e3, s["median_ns"][1] / 1e3, s["paired_pct"], s["n_pairs"], s["engine_faster_in"][1], s["n_pairs"]))


def live(args):
    import ane_chain
    from ane_wavefront_bench import free_all, retain_all
    progs = json.loads(Path(args.spec).read_text())["programs"][:args.n]
    paths = sorted(glob.glob("/sys/kernel/debug/*/resident"))
    sessions = [ane_chain.open_resident(paths[i]).open() for i in (0, 1)]
    hs = [retain_all(s, progs) for s in sessions]
    try:
        order = [e for _ in range(args.blocks // 4) for e in (0, 1, 1, 0)]
        blocks = ab(sessions, hs, order, args.passes)
    finally:
        for s, h in zip(sessions, hs):
            free_all(s, h)
    out = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "n": args.n, "passes": args.passes,
           "engines": [paths[0], paths[1]], "blocks": [[e, w] for e, w in blocks]}
    Path(args.json).write_text(json.dumps(out, indent=1))
    print(render(summarize(blocks)))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--spec")
    ap.add_argument("--n", type=int, default=16)
    ap.add_argument("--passes", type=int, default=24)
    ap.add_argument("--blocks", type=int, default=16, help="a multiple of 4")
    ap.add_argument("--json")
    ap.add_argument("--summarize")
    a = ap.parse_args(argv)
    if a.summarize:
        with open(a.summarize) as fh:
            print(render(summarize([(e, w) for e, w in json.load(fh)["blocks"]])))
        return 0
    if not (a.spec and a.json) or a.blocks % 4:
        ap.error("--spec and --json are required, and --blocks must be a multiple of 4")
    live(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
