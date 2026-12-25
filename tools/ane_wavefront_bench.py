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
go to engine 1 (or the same first --n under --same-progs, the strictly
matched split) and the dual arm times one wavefront per engine against
the same total work back-to-back on engine 0.

    tools/ane_wavefront_bench.py --spec out/manifest.json \
        [--engines 0,1] [--n 16] [--pairs 6] [--json /tmp/out.json]

Bit-identity: xor of the serial per-call digests must equal the callm
burst digest; the bench refuses to report timings when they differ.

A kernel module without the callm verb (it answers the write with
EINVAL, ENOTTY or ENOSYS) is detected up front. The bench then runs in
"serial" mode: the burst arms are skipped, both dual-arm sides use plain
calls, and each engine's xor digest in the dual arm is checked against
its own solo serial run before any timing is reported. The JSON carries
"mode": "callm" or "serial" so a receipt names the path it measured.

Engine paths come from /dev/accel/accelN when a kernel exports the accel
ABI (one node per engine), else the debugfs resident nodes. Each arm is
bracketed with an ane_stats busy_ns/jobs read per engine (the coreglass
producer contract), so the JSON carries per-arm engine busy fractions
under "ane_stats" alongside the walls.
"""

import argparse
import glob
import json
import math
import os
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ane_chain  # noqa: E402
import ane_wavefront  # noqa: E402
import pcore_mask  # noqa: E402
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


def callm_supported(res, hs):
    """True when the kernel answers a one-handle callm burst. False when it
    refuses the verb with the errnos ane_wavefront reads as an old kernel
    (EINVAL, ENOTTY, ENOSYS) or the session has no callm; any other
    failure propagates."""
    try:
        res.callm(hs[:1])
    except Exception as exc:
        if ane_wavefront._callm_unsupported(exc):
            return False
        raise
    return True


def xor_digest(wave):
    """xor of the per-call digests of a serial-mode WavefrontResult."""
    d = 0
    for _, dg in wave.results:
        d ^= dg
    return d


def burst_arms(res0, h0, pairs, results):
    """Serial call vs callm burst on one engine: the parity gate, then
    ABBA pairs. Fills results["parity"], ["pairs"] and ["med_ns"]."""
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

    for i in range(pairs):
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


def eng_stats(path):
    """busy_ns/jobs for an accel session path - the ane_stats file the
    coreglass producer contract samples. None for debugfs sessions or
    drivers that export no file."""
    f = "/sys/class/accel/%s/device/ane_stats" % os.path.basename(path)
    try:
        out = {}
        for ln in Path(f).read_text().splitlines():
            k, _, v = ln.partition(" ")
            if v.lstrip("-").isdigit():
                out[k] = int(v)
        return out
    except OSError:
        return None


def eng_stats_delta(before, after, wall_ns):
    """Per-path counter delta with the busy fraction of the arm's wall."""
    out = {}
    for path in after:
        if before.get(path) is None or after[path] is None:
            continue
        d = {k: after[path].get(k, 0) - before[path].get(k, 0)
             for k in ("busy_ns", "jobs") if k in after[path]}
        if wall_ns and "busy_ns" in d:
            d["busy"] = round(d["busy_ns"] / wall_ns, 3)
        if d:
            out[path] = d
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--spec", required=True,
                    help="manifest json with a programs[] list")
    ap.add_argument("--engines", default="0,1",
                    help="engine index list, e.g. 0,1 or 0 - indexes the "
                         "/dev/accel nodes when a kernel exports them, "
                         "else the debugfs resident nodes")
    ap.add_argument("--n", type=int, default=16,
                    help="programs per engine (callm burst depth)")
    ap.add_argument("--pairs", type=int, default=6)
    ap.add_argument("--same-progs", action="store_true",
                    help="engine 1 retains the same first-n programs as "
                         "engine 0 instead of programs n..2n, so the "
                         "dual arm runs identical work on both engines "
                         "(the strictly matched split)")
    ap.add_argument("--warm", action="store_true",
                    help="keep the idle engine calling through the "
                         "serial arm (ANE_PREWARM-style keep-warm), so "
                         "the dual arm's first call skips the "
                         "post-idle wake cost")
    ap.add_argument("--warm-ms", type=float, default=3.0,
                    help="keep-warm cadence in ms (default 3)")
    ap.add_argument("--keepalive-ms", type=float, default=0,
                    help="arm each engine's session keep-alive at this "
                         "idle period in ms (0 = off): a daemon "
                         "re-issues the session's first handle while it "
                         "idles so a later burst's first call does not "
                         "pay the post-idle wake stall")
    ap.add_argument("--json", help="write results to this path")
    args = ap.parse_args()
    if args.warm_ms <= 0:
        ap.error("--warm-ms must be > 0 (0 would busy-call the "
                 "engine between stop checks)")
    if not math.isfinite(args.keepalive_ms) or args.keepalive_ms < 0:
        ap.error("--keepalive-ms must be finite and >= 0 (0 = off)")
    try:
        idxs = [int(i) for i in args.engines.split(",")]
    except ValueError:
        ap.error("--engines must be a comma-separated list of engine "
                 "indexes (e.g. 0,1 or 0), got %r" % args.engines)
    if not 1 <= len(idxs) <= 2:
        ap.error("--engines takes one or two engine indexes "
                 "(serial arm, optional dual arm)")
    if len(set(idxs)) != len(idxs) or any(i < 0 for i in idxs):
        ap.error("--engines indexes must be distinct and >= 0 "
                 "(a negative index would silently time the last node)")
    if args.n < 1:
        ap.error("--n must be >= 1 programs per engine")
    if args.pairs < 1:
        ap.error("--pairs must be >= 1: the medians need samples")

    pinned = pcore_mask.pin_fast_cluster()
    man = json.loads(Path(args.spec).read_text())
    progs = man["programs"]
    if len(progs) < args.n:
        raise ane_chain.ChainError(
            "spec has %d programs, --n wants %d" % (len(progs), args.n))

    # accel kernels expose one node per engine; older kernels expose the
    # debugfs resident nodes instead - prefer the accel ABI where it exists.
    paths = (sorted(glob.glob("/dev/accel/accel[0-9]*"))
             or sorted(glob.glob("/sys/kernel/debug/*/resident")))
    bad = [i for i in idxs if i >= len(paths)]
    if bad:
        ap.error("--engines index %s has no node: %d resident node(s) "
                 "found (%s)"
                 % (bad[0], len(paths), ", ".join(paths) or "none"))
    sessions = [ane_chain.open_resident(paths[i]).open() for i in idxs]
    results = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "engines": [paths[i] for i in idxs], "n": args.n,
               "warm_ms": args.warm_ms if args.warm else None}
    if pinned is not None:
        results["cpu_pin"] = pinned

    res0 = sessions[0]
    h0 = retain_all(res0, progs[:args.n])
    print("eng0: retained %d handles" % len(h0), flush=True)
    if args.keepalive_ms > 0:
        res0.arm_keepalive(h0[0], args.keepalive_ms / 1e3)
        results["keepalive_ms"] = args.keepalive_ms
    try:
        burst = callm_supported(res0, h0)
        results["mode"] = "callm" if burst else "serial"
        arm_paths = [paths[i] for i in idxs]
        st0 = {p: eng_stats(p) for p in arm_paths}
        t_a = time.perf_counter_ns()
        if burst:
            burst_arms(res0, h0, args.pairs, results)
        else:
            print("kernel has no callm verb: serial mode (plain calls in "
                  "both arms)", flush=True)
        results["ane_stats"] = {"burst_arm": eng_stats_delta(
            st0, {p: eng_stats(p) for p in arm_paths},
            time.perf_counter_ns() - t_a)}

        if len(sessions) > 1:
            want = args.n if args.same_progs else 2 * args.n
            if len(progs) < want:
                raise ane_chain.ChainError(
                    "dual arm wants %d programs, spec has %d"
                    % (want, len(progs)))
            res1 = sessions[1]
            progs1 = (progs[:args.n] if args.same_progs
                      else progs[args.n:2 * args.n])
            h1 = retain_all(res1, progs1)
            print("eng1: retained %d handles%s"
                  % (len(h1), " (same set as eng0)"
                     if args.same_progs else ""), flush=True)
            if args.keepalive_ms > 0:
                res1.arm_keepalive(h1[0], args.keepalive_ms / 1e3)
            try:
                # serial mode has exact per-call digests: each engine's
                # dual-arm xor must equal its own solo serial xor
                refs = None if burst else [serial_wave(res0, h0)[2],
                                           serial_wave(res1, h1)[2]]
                dual, single = [], []
                st0 = {p: eng_stats(p) for p in arm_paths}
                t_a = time.perf_counter_ns()
                for i in range(args.pairs):
                    t0 = time.perf_counter_ns()
                    waves = parallel_wavefront([res0, res1], [h0, h1])
                    dwall = time.perf_counter_ns() - t0
                    if refs is not None:
                        got = [xor_digest(w) for w in waves]
                        if got != refs:
                            raise ane_chain.ChainError(
                                "dual-arm digest differs from the solo "
                                "serial run (%s vs %s) - refusing to time"
                                % (["%016x" % g for g in got],
                                   ["%016x" % r for r in refs]))
                    # --warm: keep res1 busy through the serial arm so
                    # its next dual-arm first call does not pay the
                    # post-idle wake cost (the t8152 first-call stall).
                    # The warm call is one PROCEDURE_CALL on res1's own
                    # last handle: it re-executes a program the next
                    # burst re-executes anyway, on device-resident
                    # surfaces, so digest parity is unaffected.
                    warm = None
                    if args.warm:
                        warm_call = ((lambda: res1.callm([h1[-1]]))
                                     if burst else
                                     (lambda: res1.call(h1[-1])))
                        warm = ane_chain.start_keep_warm(
                            warm_call, args.warm_ms / 1e3)
                    t0 = time.perf_counter_ns()
                    if burst:
                        res0.callm(h0)
                        res0.callm(h0)
                    else:
                        serial_wave(res0, h0)
                        serial_wave(res0, h0)
                    swall = time.perf_counter_ns() - t0
                    if warm is not None:
                        warm[0].set()
                        warm[1].join()
                    dual.append(dwall)
                    single.append(swall)
                    results.setdefault("dual_pairs", []).append(
                        {"dual_ns": dwall, "single_ns": swall})
                    print("dual pair%d: dual=%.0fus single=%.0fus"
                          % (i, dwall / 1e3, swall / 1e3), flush=True)
                if refs is not None:
                    results["dual_parity"] = {"eng0": {"identical": True},
                                              "eng1": {"identical": True}}
                results["dual_med_ns"] = {
                    "dual": statistics.median(dual),
                    "single": statistics.median(single)}
                results["ane_stats"]["dual_arm"] = eng_stats_delta(
                    st0, {p: eng_stats(p) for p in arm_paths},
                    time.perf_counter_ns() - t_a)
                if args.keepalive_ms > 0:
                    results["keepalive_pings"] = [
                        res.keepalive.pings for res in (res0, res1)]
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
