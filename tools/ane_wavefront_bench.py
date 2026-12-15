#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Wavefront ABBA bench for resident sessions: serial call vs callm
burst on one engine, then single- vs dual-engine parallel wavefront.

Takes a resident-style spec whose "programs" carry the retain layout
(the w82 shexp manifest shape):

    {"programs": [{"file": "program-0.anep",
                   "runProg": {"bufs": "0x..", "text": "0x..",
                               "text_const": "0x..", "kern": "0x..",
                               "kern_slot": 1}}, ...]}

Programs must use embedded inputs - callm submits PROCEDURE_CALL
elements only, so a burst carries no per-call IO. The first --n
programs go to engine 0; when two engines are given, programs --n..2n
go to engine 1 and the dual arm times one wavefront per engine against
the same total work back-to-back on engine 0.

    tools/ane_wavefront_bench.py --spec out/manifest.json \
        [--engines 0,1] [--n 16] [--pairs 6] [--json /tmp/out.json]

Bit-identity: xor of the serial per-call digests must equal the callm
burst digest; the bench refuses to report timings when they differ.
"""

import argparse
import glob
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ane_chain  # noqa: E402
from ane_wavefront import parallel_wavefront  # noqa: E402


def _iv(v):
    return int(v, 16) if isinstance(v, str) else int(v)


def retain_all(res, progs):
    hs = []
    for p in progs:
        rp = p["runProg"]
        hs.append(res.retain(Path(p["file"]).name, _iv(rp["bufs"]),
                             _iv(rp["text"]), _iv(rp["text_const"]),
                             _iv(rp["kern"]), _iv(rp["kern_slot"])))
    return hs


def free_all(res, hs):
    for h in reversed(hs):
        try:
            res.free(h)
        except Exception:
            pass


def serial_wave(res, hs):
    t0 = time.perf_counter_ns()
    dg, ns = 0, 0
    for h in hs:
        n, d = res.call(h)
        ns += n
        dg ^= d
    return time.perf_counter_ns() - t0, ns, dg


def callm_wave(res, hs):
    t0 = time.perf_counter_ns()
    ns, dg, n = res.callm(hs)
    return time.perf_counter_ns() - t0, ns, dg, n


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--spec", required=True,
                    help="manifest json with a programs[] list")
    ap.add_argument("--engines", default="0,1",
                    help="debugfs resident index list, e.g. 0,1 or 0")
    ap.add_argument("--n", type=int, default=16,
                    help="programs per engine (callm burst depth)")
    ap.add_argument("--pairs", type=int, default=6)
    ap.add_argument("--json", help="write results to this path")
    args = ap.parse_args()

    man = json.loads(Path(args.spec).read_text())
    progs = man["programs"]
    if len(progs) < args.n:
        raise ane_chain.ChainError(
            "spec has %d programs, --n wants %d" % (len(progs), args.n))

    paths = sorted(glob.glob("/sys/kernel/debug/*/resident"))
    idxs = [int(i) for i in args.engines.split(",")]
    sessions = [ane_chain.open_resident(paths[i]).open() for i in idxs]
    results = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "engines": [paths[i] for i in idxs], "n": args.n}

    res0 = sessions[0]
    h0 = retain_all(res0, progs[:args.n])
    print("eng0: retained %d handles" % len(h0), flush=True)
    try:
        # parity reference: the burst's xor digest must equal the xor
        # of the serial per-call digests
        s0 = serial_wave(res0, h0)
        c0 = callm_wave(res0, h0)
        results["parity"] = {"serial_dgxor": "%016x" % s0[2],
                             "callm_digest": "%016x" % c0[2],
                             "callm_n": c0[3],
                             "identical": s0[2] == c0[2]
                             and c0[3] == len(h0)}
        print("parity: serial_xor=%016x callm=%016x n=%d identical=%s"
              % (s0[2], c0[2], c0[3], results["parity"]["identical"]),
              flush=True)
        if not results["parity"]["identical"]:
            raise ane_chain.ChainError(
                "callm digest does not match serial xor - refusing "
                "to time a divergent burst")

        for i in range(args.pairs):
            pair = {}
            for fn in (serial_wave, callm_wave, callm_wave, serial_wave):
                r = fn(res0, h0)
                key = "serial" if fn is serial_wave else "callm"
                pair.setdefault(key, []).append(r[0])
            results.setdefault("pairs", []).append(pair)
            print("pair%d: %s" % (i, pair), flush=True)

        s_all = [w for p in results["pairs"] for w in p["serial"]]
        c_all = [w for p in results["pairs"] for w in p["callm"]]
        results["med_ns"] = {"serial": statistics.median(s_all),
                             "callm": statistics.median(c_all)}
        print("eng0 med: serial=%.0fus callm=%.0fus ratio=%.3f"
              % (results["med_ns"]["serial"] / 1e3,
                 results["med_ns"]["callm"] / 1e3,
                 results["med_ns"]["serial"]
                 / results["med_ns"]["callm"]), flush=True)

        if len(sessions) > 1:
            if len(progs) < 2 * args.n:
                raise ane_chain.ChainError(
                    "dual arm wants %d programs, spec has %d"
                    % (2 * args.n, len(progs)))
            res1 = sessions[1]
            h1 = retain_all(res1, progs[args.n:2 * args.n])
            print("eng1: retained %d handles" % len(h1), flush=True)
            try:
                dual, single = [], []
                for i in range(args.pairs):
                    t0 = time.perf_counter_ns()
                    parallel_wavefront([res0, res1], [h0, h1])
                    dwall = time.perf_counter_ns() - t0
                    t0 = time.perf_counter_ns()
                    res0.callm(h0)
                    res0.callm(h0)
                    swall = time.perf_counter_ns() - t0
                    dual.append(dwall)
                    single.append(swall)
                    results.setdefault("dual_pairs", []).append(
                        {"dual_ns": dwall, "single_ns": swall})
                    print("dual pair%d: dual=%.0fus single=%.0fus"
                          % (i, dwall / 1e3, swall / 1e3), flush=True)
                results["dual_med_ns"] = {
                    "dual": statistics.median(dual),
                    "single": statistics.median(single)}
                print("dual med: %.0fus vs single %.0fus ratio=%.3f"
                      % (statistics.median(dual) / 1e3,
                         statistics.median(single) / 1e3,
                         statistics.median(single)
                         / statistics.median(dual)), flush=True)
            finally:
                free_all(sessions[1], h1)
    finally:
        free_all(res0, h0)

    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=1))
    print("done", flush=True)


if __name__ == "__main__":
    main()
