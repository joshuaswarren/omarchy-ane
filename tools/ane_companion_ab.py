#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Does background activity change the per-pass time of an ANE stream? A randomized, paired A/B.

One stream runs back-to-back passes over a fixed program set the whole time. Every window_ms a condition is switched on for
that window: OFF (nothing), E1 (the second ANE engine runs its own passes flat out), E1LOW (the second engine runs one pass
every 2 ms), SPIN (a process spinning on one CPU), SPINE (same on an efficiency-core CPU) or MEM (a process streaming copies of
a 4 MB buffer). A block is one window of every condition in a random order (seeded). analyze() compares each condition with
the OFF window of the same block: the ratio of the median pass times, so a slow drift between blocks cancels. It reports the
median of those ratios, the share of blocks in which the condition was below OFF, and a two-sided sign-test p.

Backends: resident (M6: engine 0 is the stream, engine 1 the E1 companion; programs from a spec file) and direct (libane through
ane_direct, one .anec per program; no second engine, so E1 and E1LOW are not available). --main-cpu pins the stream's process;
the companion processes pin to --spin-cpu, --spine-cpu and --mem-cpu.

usage: ane_companion_ab.py --backend resident --spec spec32.json --n 8 --conds OFF,E1,E1LOW,SPIN,MEM --spin-cpu 9 --mem-cpu 10 \\
           --main-cpu 8 --blocks 80 --window-ms 25 --no-lock --out result.json
       ane_companion_ab.py --summarize result.json
"""
import argparse
import json
import math
import multiprocessing
import os
import random
import statistics as st
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ane_gap_response as gap

MIN_PASSES = 3


class CompanionError(Exception):
    pass


def make_schedule(conds, blocks, seed):
    rng = random.Random(seed)
    out = []
    for _ in range(blocks):
        b = list(conds)
        rng.shuffle(b)
        out.append(b)
    return out


def run_companion_trials(call_pass, conds, set_cond, window_s, blocks, seed, clock=time.perf_counter_ns, max_calls=40000):
    """One window per (block, condition). call_pass() returns [(wall_ns, dev_ns, digest), ...]. set_cond(c) switches the companion
    on for c before its window; set_cond(None) switches everything off and is always called at the end."""
    windows, total, ref = [], 0, None
    try:
        for b, order in enumerate(make_schedule(conds, blocks, seed)):
            for cond in order:
                set_cond(cond)
                t0 = clock()
                passes = []
                while clock() - t0 < window_s * 1e9:
                    res = call_pass()
                    total += len(res)
                    if total > max_calls:
                        raise CompanionError("call cap %d reached" % max_calls)
                    digest = 0
                    for _, _, dg in res:
                        digest ^= dg
                    if ref is None:
                        ref = digest
                    elif digest != ref:
                        raise CompanionError("pass digest %x differs from the first pass %x" % (digest, ref))
                    passes.append(sum(w for w, _, _ in res) / len(res))
                windows.append({"block": b, "cond": cond, "n_pass": len(passes), "span_ns": clock() - t0,
                                "median_ns": st.median(passes) if passes else None, "pass_ns": passes})
    finally:
        set_cond(None)
    return windows


def sign_test_p(k, n):
    """Two-sided exact sign test: k of n differences on one side, p = 0.5."""
    if n == 0:
        return 1.0
    m = min(k, n - k)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(m + 1)) / 2 ** n)


def analyze(windows):
    by_block = {}
    for w in windows:
        by_block.setdefault(w["block"], {})[w["cond"]] = w
    out = {}
    conds = sorted({w["cond"] for w in windows})
    off = [b["OFF"]["median_ns"] for b in by_block.values() if "OFF" in b and b["OFF"]["n_pass"] >= MIN_PASSES]
    out["OFF"] = {"median_ns": st.median(off) if off else None, "blocks": len(off)}
    for c in conds:
        if c == "OFF":
            continue
        ratios = []
        for b in by_block.values():
            o, x = b.get("OFF"), b.get(c)
            if o and x and o["n_pass"] >= MIN_PASSES and x["n_pass"] >= MIN_PASSES:
                ratios.append(x["median_ns"] / o["median_ns"])
        below = sum(1 for r in ratios if r < 1)
        above = sum(1 for r in ratios if r > 1)
        out[c] = {"blocks": len(ratios), "median_ratio": st.median(ratios) if ratios else None,
                  "share_below_off": below / len(ratios) if ratios else None,
                  "sign_p": sign_test_p(below, below + above),
                  "pooled_median_ns": st.median(w["median_ns"] for w in windows if w["cond"] == c and w["n_pass"] >= MIN_PASSES)}
    return out


def summarize(result):
    a = analyze(result["windows"])
    lines = ["backend %s, %d windows of %.0f ms, %d programs per pass, main cpu %s" %
             (result["meta"]["backend"], len(result["windows"]), 1e3 * result["meta"]["window_s"], result["meta"]["calls_per_pass"], result["meta"].get("main_cpu")),
             "OFF: median pass %.1f us over %d blocks" % (a["OFF"]["median_ns"] / 1e3, a["OFF"]["blocks"]),
             "cond   blocks  median ratio to OFF  share of blocks below OFF  sign-test p  pooled median pass (us)"]
    for c, v in a.items():
        if c == "OFF":
            continue
        lines.append("%-6s %5d  %10.4f (%+.1f%%)  %20.2f  %18.4f  %12.1f" % (c, v["blocks"], v["median_ratio"], 100 * (v["median_ratio"] - 1),
                                                                       v["share_below_off"], v["sign_p"], v["pooled_median_ns"] / 1e3))
    return "\n".join(lines)


# ---- companions -------------------------------------------------------------------------------------------------------

def _proc_worker(kind, cpu, active, stop):
    if cpu is not None:
        os.sched_setaffinity(0, {cpu})
    copy = None
    if kind == "MEM":
        import numpy as np
        src, dst = np.ones(4 << 20, dtype=np.uint8), np.zeros(4 << 20, dtype=np.uint8)

        def copy():
            np.copyto(dst, src)
    while not stop.is_set():
        if not active.is_set():
            time.sleep(0.0005)
        elif copy is not None:
            copy()
        else:
            t = time.perf_counter_ns()
            while time.perf_counter_ns() - t < 200_000:
                pass


class Companions:
    """Process companions (SPIN, SPINE, MEM) and an engine-1 thread (E1, E1LOW). set_cond(c) turns exactly c on."""

    def __init__(self, conds, cpus, engine1_pass=None):
        self.cond, self.procs, self.events, self.stop = None, {}, {}, multiprocessing.Event()
        for c in conds:
            if c in ("SPIN", "SPINE", "MEM"):
                ev = multiprocessing.Event()
                p = multiprocessing.Process(target=_proc_worker, args=("MEM" if c == "MEM" else "SPIN", cpus.get(c), ev, self.stop), daemon=True)
                p.start()
                self.procs[c], self.events[c] = p, ev
        self.e1 = engine1_pass
        self.thread = None
        if engine1_pass and ("E1" in conds or "E1LOW" in conds):
            self.thread = threading.Thread(target=self._e1_loop, daemon=True)
            self.thread.start()

    def _e1_loop(self):
        e1 = self.e1
        while not self.stop.is_set():
            c = self.cond
            if e1 is not None and c == "E1":
                e1()
            elif e1 is not None and c == "E1LOW":
                e1()
                time.sleep(0.002)
            else:
                time.sleep(0.0005)

    def set_cond(self, c):
        self.cond = c
        for name, ev in self.events.items():
            (ev.set if name == c else ev.clear)()

    def close(self):
        self.set_cond(None)
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=2)
        for p in self.procs.values():
            p.join(timeout=2)


def resident_two(spec, n, tools_dir):
    """Engine 0 as the stream, engine 1 as the companion: (stream_pass, companion_pass, close, calls_per_pass)."""
    sys.path.insert(0, str(tools_dir))
    import ane_chain
    import ane_wavefront_bench as bench
    progs = json.loads(Path(spec).read_text())["programs"]
    if len(progs) < 2 * n:
        raise CompanionError("spec has %d programs, need %d" % (len(progs), 2 * n))
    paths = sorted(Path("/sys/kernel/debug").glob("*/resident"))[:2]
    if len(paths) < 2:
        raise CompanionError("need two resident engines")
    sess = [ane_chain.open_resident(str(p)).open() for p in paths]
    hs = [bench.retain_all(sess[0], progs[:n]), bench.retain_all(sess[1], progs[n:2 * n])]

    def make(i):
        def one():
            out = []
            for h in hs[i]:
                t0 = time.perf_counter_ns()
                ns, dg = sess[i].call(h)
                out.append((time.perf_counter_ns() - t0, ns, dg))
            return out
        return one

    def close():
        for i in range(2):
            bench.free_all(sess[i], hs[i])
            sess[i].close()
    return make(0), make(1), close, n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", choices=("resident", "direct"))
    ap.add_argument("--spec")
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--anec", action="append", default=[])
    ap.add_argument("--conds")
    ap.add_argument("--window-ms", type=float, default=25)
    ap.add_argument("--blocks", type=int, default=80)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--main-cpu", type=int)
    ap.add_argument("--spin-cpu", type=int)
    ap.add_argument("--spine-cpu", type=int)
    ap.add_argument("--mem-cpu", type=int)
    ap.add_argument("--max-calls", type=int, default=40000)
    ap.add_argument("--no-lock", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--summarize")
    args = ap.parse_args()
    if args.summarize:
        print(summarize(json.loads(Path(args.summarize).read_text())))
        return
    conds = (args.conds or ("OFF,E1,E1LOW,SPIN,MEM" if args.backend == "resident" else "OFF,SPIN,SPINE,MEM")).split(",")
    if "OFF" not in conds:
        raise SystemExit("--conds must include OFF")
    tools_dir = Path(__file__).resolve().parent
    lock = gap.take_lock(args.no_lock)
    e1 = None
    if args.backend == "resident":
        call_pass, e1, close, per_pass = resident_two(args.spec, args.n, tools_dir)
    elif args.backend == "direct":
        if {"E1", "E1LOW"} & set(conds):
            raise SystemExit("E1 and E1LOW need the resident backend (two engines)")
        call_pass, close, per_pass = gap.direct_backend(args.anec, tools_dir)
    else:
        raise SystemExit("--backend is required")
    comp = Companions(conds, {"SPIN": args.spin_cpu, "SPINE": args.spine_cpu, "MEM": args.mem_cpu}, e1)
    try:
        with gap.pinned(args.main_cpu):
            windows = run_companion_trials(call_pass, conds, comp.set_cond, args.window_ms / 1e3, args.blocks, args.seed, max_calls=args.max_calls)
    finally:
        comp.close()
        close()
        if lock is not None:
            lock.close()
    result = {"meta": {"backend": args.backend, "window_s": args.window_ms / 1e3, "blocks": args.blocks, "conds": conds, "seed": args.seed,
                       "calls_per_pass": per_pass, "main_cpu": args.main_cpu,
                       "cpus": {"SPIN": args.spin_cpu, "SPINE": args.spine_cpu, "MEM": args.mem_cpu},
                       "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, "windows": windows}
    if args.out:
        Path(args.out).write_text(json.dumps(result))
    print(summarize(result))


if __name__ == "__main__":
    main()
