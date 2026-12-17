#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Does background activity change the per-pass time of an ANE stream? A randomized, paired A/B.

One stream runs back-to-back passes over a fixed program set the whole time. Every window_ms a condition is switched on for
that window: OFF (nothing), NULL (nothing either: a control that should come out at 1.0), E1 (the second ANE engine runs its own
passes flat out), E1LOW (the second engine runs one pass, then sleeps 2 ms: about a 58% duty for 8 programs of 0.3 ms), P<k> (k
passes once at the start of the window), C1 (one call once at the start of the window), SPIN (a process spinning on one CPU),
SPINE (same on an efficiency-core CPU) or MEM<kb>[_s<ms>][_p<on>_<off>][@<cpu>] (a process copying a <kb> KB buffer, 4096 by default, sleeping <ms> between copies, optionally copying <on> ms then pausing <off> ms, on <cpu> or --mem-cpu). A block is one window of every
condition in a random order (seeded). analyze() compares each condition with the OFF window of the same block: the ratio of the
median pass times, so a slow drift between blocks cancels. It reports the median of those ratios, the share of blocks in which
the condition was below OFF, and a two-sided sign-test p. timecourse() splits the windows by the offset from the window start
(0-5, 5-12, 12-25 ms) to tell a time-locked effect from one that lingers after the companion stops.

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
import re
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
                passes, offsets = [], []
                while clock() - t0 < window_s * 1e9:
                    offsets.append(clock() - t0)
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
                                "median_ns": st.median(passes) if passes else None, "pass_ns": passes,
                                "offset_ns": offsets})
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
        ratios, thr = [], []
        for b in by_block.values():
            o, x = b.get("OFF"), b.get(c)
            if o and x and o["n_pass"] >= MIN_PASSES and x["n_pass"] >= MIN_PASSES:
                ratios.append(x["median_ns"] / o["median_ns"])
                thr.append((x["n_pass"] / x["span_ns"]) / (o["n_pass"] / o["span_ns"]))
        below = sum(1 for r in ratios if r < 1)
        above = sum(1 for r in ratios if r > 1)
        out[c] = {"blocks": len(ratios), "median_ratio": st.median(ratios) if ratios else None,
                  "median_throughput_ratio": st.median(thr) if thr else None,
                  "share_below_off": below / len(ratios) if ratios else None,
                  "sign_p": sign_test_p(below, below + above),
                  "pooled_median_ns": st.median(w["median_ns"] for w in windows if w["cond"] == c and w["n_pass"] >= MIN_PASSES)}
    return out


def timecourse(windows, bins_ms=((0, 5), (5, 12), (12, 25))):
    """Per condition and bin of the offset from the window start: the median pass time divided by the OFF window median of the
    same block (one number per pass), so a time-locked effect shows in the early bins and a lingering one in the later ones."""
    off = {w["block"]: w["median_ns"] for w in windows if w["cond"] == "OFF" and w["n_pass"] >= MIN_PASSES}
    out = {}
    for c in sorted({w["cond"] for w in windows} - {"OFF"}):
        rows = []
        for lo, hi in bins_ms:
            vals = [p / off[w["block"]] for w in windows if w["cond"] == c and w["block"] in off
                    for p, o in zip(w["pass_ns"], w["offset_ns"]) if lo * 1e6 <= o < hi * 1e6]
            rows.append({"lo_ms": lo, "hi_ms": hi, "n": len(vals), "median": st.median(vals) if vals else None})
        out[c] = rows
    return out


def summarize(result):
    a = analyze(result["windows"])
    lines = ["backend %s, %d windows of %.0f ms, %d programs per pass, main cpu %s" %
             (result["meta"]["backend"], len(result["windows"]), 1e3 * result["meta"]["window_s"], result["meta"]["calls_per_pass"], result["meta"].get("main_cpu")),
             "OFF: median pass %.1f us over %d blocks" % (a["OFF"]["median_ns"] / 1e3, a["OFF"]["blocks"]),
             "cond   blocks  median ratio to OFF  share of blocks below OFF  sign-test p  pooled median pass (us)  passes per second vs OFF"]
    for c, v in a.items():
        if c == "OFF":
            continue
        lines.append("%-6s %5d  %10.4f (%+.1f%%)  %20.2f  %18.4f  %12.1f  %14.4f" % (c, v["blocks"], v["median_ratio"], 100 * (v["median_ratio"] - 1),
                                                                                v["share_below_off"], v["sign_p"], v["pooled_median_ns"] / 1e3, v["median_throughput_ratio"]))
    if all("offset_ns" in w for w in result["windows"]):
        tc = timecourse(result["windows"])
        lines.append("median pass relative to the OFF window of the same block, by offset from the window start (0-5 / 5-12 / 12-25 ms; n passes):")
        for c, rows in tc.items():
            lines.append("%-6s " % c + "  ".join("%.4f (n=%d)" % (r["median"], r["n"]) if r["median"] is not None else "-" for r in rows))
    return "\n".join(lines)


# ---- companions -------------------------------------------------------------------------------------------------------

def parse_mem(cond):
    """MEM<kb>[_s<ms>][_p<on>_<off>][@<cpu>] -> (buffer KB, sleep seconds between copies, cpu or None, (on seconds, off seconds) or
    None); None if cond is not a MEM condition. A bare MEM is a 4096 KB buffer copied flat out on --mem-cpu; _p<on>_<off> copies
    for <on> ms then pauses <off> ms, repeating from the start of the window."""
    m = re.fullmatch(r"MEM(\d*)(?:_s(\d+))?(?:_p(\d+)_(\d+))?(?:@(\d+))?", cond)
    if not m:
        return None
    kb = int(m.group(1)) if m.group(1) else 4096
    if kb == 0:
        return None
    pulse = None
    if m.group(3) is not None:
        on, off = int(m.group(3)), int(m.group(4))
        if on == 0 or off == 0:
            return None
        pulse = (on / 1e3, off / 1e3)
    return kb, (int(m.group(2)) / 1e3 if m.group(2) else 0.0), (int(m.group(5)) if m.group(5) else None), pulse


def pulse_phase(elapsed, on_s, off_s):
    """"on" or "off" at elapsed seconds into a repeating on_s / off_s cycle that starts on."""
    return "on" if elapsed % (on_s + off_s) < on_s else "off"


def should_run(pulse, elapsed):
    """Whether a companion with this pulse (or None for flat out) runs elapsed seconds after its window started."""
    return pulse is None or pulse_phase(elapsed, *pulse) == "on"


def mem_step(dst, src, sleep_s, sleep=time.sleep):
    """One copy of the memory companion, then the pause between copies when there is one."""
    dst[:] = src
    if sleep_s:
        sleep(sleep_s)


def _proc_worker(kind, kb, sleep_s, pulse, cpu, active, stop):
    if cpu is not None:
        os.sched_setaffinity(0, {cpu})
    copy = None
    if kind == "MEM":
        src, dst = bytearray(b"\x01" * (kb << 10)), bytearray(kb << 10)

        def copy():
            mem_step(dst, src, sleep_s)
    t_on = None
    while not stop.is_set():
        if not active.is_set():
            t_on = None
            time.sleep(0.0005)
            continue
        if t_on is None:
            t_on = time.perf_counter()
        if not should_run(pulse, time.perf_counter() - t_on):
            time.sleep(0.0005)
        elif copy is not None:
            copy()
        else:
            t = time.perf_counter_ns()
            while time.perf_counter_ns() - t < 200_000:
                pass


class Companions:
    """Process companions (SPIN, SPINE, MEM) and an engine-1 thread (E1, E1LOW, P<k>, C1). set_cond(c) turns exactly c on.
    E1 runs passes flat out, E1LOW one pass every 2 ms, P<k> k passes once at the start of each window, C1 one call once at the
    start of each window. NULL and OFF start nothing."""

    def __init__(self, conds, cpus, engine1_pass=None, engine1_call=None):
        self.state, self.done, self.wid = (None, 0), -1, 0
        self.procs, self.events, self.stop = {}, {}, multiprocessing.Event()
        for c in conds:
            mem = parse_mem(c)
            if c in ("SPIN", "SPINE") or mem:
                ev = multiprocessing.Event()
                args = (("SPIN", None, 0.0, None, cpus.get(c), ev, self.stop) if not mem
                        else ("MEM", mem[0], mem[1], mem[3], mem[2] if mem[2] is not None else cpus.get("MEM"), ev, self.stop))
                p = multiprocessing.Process(target=_proc_worker, args=args, daemon=True)
                p.start()
                self.procs[c], self.events[c] = p, ev
        self.e1, self.e1_call = engine1_pass, engine1_call
        self.thread = None
        if engine1_pass and any(c in ("E1", "E1LOW", "C1") or (c.startswith("P") and c[1:].isdigit()) for c in conds):
            self.thread = threading.Thread(target=self._e1_loop, daemon=True)
            self.thread.start()

    def _e1_loop(self):
        e1, e1_call = self.e1, self.e1_call
        while not self.stop.is_set():
            c, wid = self.state
            if e1 is not None and c == "E1":
                e1()
            elif e1 is not None and c == "E1LOW":
                e1()
                time.sleep(0.002)
            elif e1 is not None and c and c.startswith("P") and c[1:].isdigit() and self.done != wid:
                self.done = wid
                for _ in range(int(c[1:])):
                    e1()
            elif e1_call is not None and c == "C1" and self.done != wid:
                self.done = wid
                e1_call()
            else:
                time.sleep(0.0005)

    def set_cond(self, c):
        self.wid += 1
        self.state = (c, self.wid)
        for name, ev in self.events.items():
            (ev.set if name == c else ev.clear)()

    def close(self):
        self.set_cond(None)
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=2)
        for p in self.procs.values():
            p.join(timeout=2)


def pass_cap(stream, max_calls, programs_per_engine):
    """The cap in the unit run_companion_trials counts: calls reported by call_pass. A dual pass reports one pseudo-call that stands
    for two engines' passes, so the real-call cap is divided by the calls of both."""
    return max_calls // (2 * programs_per_engine) if stream == "dual" else max_calls


def make_dual_pass(pass0, pass1):
    """A stream that drives two engines at once: dual() runs pass1 on a helper thread while pass0 runs here, and returns one
    pseudo-call [(wall of the pair, longer device time, xor of both digests)]. Returns (dual, stop); an error in the helper is
    raised from dual(). The pair's wall time includes the hand-off to the helper, the same in every arm of an A/B."""
    req, done, stop_ev = threading.Event(), threading.Event(), threading.Event()
    slot = {}

    def helper():
        while True:
            req.wait()
            req.clear()
            if stop_ev.is_set():
                return
            try:
                slot["res"], slot["err"] = pass1(), None
            except Exception as exc:  # re-raised in dual()
                slot["res"], slot["err"] = None, exc
            done.set()

    th = threading.Thread(target=helper, daemon=True)
    th.start()

    def reduce(res):
        dg = 0
        for _, _, d in res:
            dg ^= d
        return sum(dev for _, dev, _ in res), dg

    def dual():
        t0 = time.perf_counter_ns()
        done.clear()
        req.set()
        r0 = pass0()
        done.wait()
        if slot["err"] is not None:
            raise slot["err"]
        d0, g0 = reduce(r0)
        d1, g1 = reduce(slot["res"])
        return [(time.perf_counter_ns() - t0, max(d0, d1), g0 ^ g1)]

    def stop():
        stop_ev.set()
        req.set()
        th.join(timeout=2)
    return dual, stop


def resident_two(spec, n, tools_dir):
    """Engine 0 as the stream, engine 1 as the companion: (stream_pass, companion_pass, companion_call, close, calls_per_pass)."""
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

    def one_call_1():
        t0 = time.perf_counter_ns()
        ns, dg = sess[1].call(hs[1][0])
        return time.perf_counter_ns() - t0, ns, dg
    return make(0), make(1), one_call_1, close, n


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
    ap.add_argument("--stream", choices=("single", "dual"), default="single", help="dual: the stream is both engines at once (no E1 companions)")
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
    e1 = e1_call = None
    if args.backend == "resident":
        call_pass, e1, e1_call, close, per_pass = resident_two(args.spec, args.n, tools_dir)
    elif args.backend == "direct":
        if any(c in ("E1", "E1LOW", "C1") or (c.startswith("P") and c[1:].isdigit()) for c in conds):
            raise SystemExit("E1, E1LOW, C1 and P<k> need the resident backend (two engines)")
        call_pass, close, per_pass = gap.direct_backend(args.anec, tools_dir)
    else:
        raise SystemExit("--backend is required")
    stop_dual = None
    if args.stream == "dual":
        if args.backend != "resident" or any(c in ("E1", "E1LOW", "C1") or (c.startswith("P") and c[1:].isdigit()) for c in conds):
            raise SystemExit("--stream dual needs the resident backend and no engine-1 companions")
        call_pass, stop_dual = make_dual_pass(call_pass, e1)
        e1 = e1_call = None
    comp = Companions(conds, {"SPIN": args.spin_cpu, "SPINE": args.spine_cpu, "MEM": args.mem_cpu}, e1, e1_call)
    try:
        with gap.pinned(args.main_cpu):
            windows = run_companion_trials(call_pass, conds, comp.set_cond, args.window_ms / 1e3, args.blocks, args.seed,
                                           max_calls=pass_cap(args.stream, args.max_calls, per_pass))
    finally:
        comp.close()
        if stop_dual:
            stop_dual()
        close()
        if lock is not None:
            lock.close()
    result = {"meta": {"backend": args.backend, "window_s": args.window_ms / 1e3, "blocks": args.blocks, "conds": conds, "seed": args.seed,
                       "calls_per_pass": 1 if args.stream == "dual" else per_pass, "stream": args.stream, "programs_per_engine": per_pass, "main_cpu": args.main_cpu,
                       "cpus": {"SPIN": args.spin_cpu, "SPINE": args.spine_cpu, "MEM": args.mem_cpu},
                       "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, "windows": windows}
    if args.out:
        Path(args.out).write_text(json.dumps(result))
    print(summarize(result))


if __name__ == "__main__":
    main()
