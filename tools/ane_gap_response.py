#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Per-call ANE latency right after an idle gap.

A burst is back-to-back passes over a fixed set of programs for --burst-s seconds, started after an idle gap of a chosen length.
Per call it records the start offset from the burst start, the wall time around the call, and the device time the driver or the
reply reports. analyze() compares the median call time in four windows after the burst start with the median over the last quarter
of the same burst, and finds the settle time: the end of the last 25 ms block whose median pass is more than 3% above that final level (0 when none is).

Two backends, one analysis:
  resident  the debugfs ASCII session of an ane_h18 engine (ane_chain.open_resident), programs from a spec file; the reply ns is
            the device time and each pass's xor digest must not change.
  direct    libane through tools/qwen4/ane_direct.Prog, one .anec per program; ane_exec wall time is both numbers, no outputs read.

Under the idle guard the device lock is already held on an inherited fd; the tool takes /var/tmp/ane-run.lock itself only when it
is not (ane_run_lock.held_lock_fd), or never with --no-lock (a run under sudo, which drops the inherited fd). --max-calls bounds
the calls of a whole run.

usage: ane_gap_response.py --backend resident --spec spec.json --n 8 --gaps 10,0.2,3 --burst-s 0.8 --out result.json
       ane_gap_response.py --backend direct --anec gu.anec --anec down.anec --gaps 10,0.2,3 --out result.json
       ane_gap_response.py --summarize result.json
"""
import argparse
import contextlib
import ctypes
import glob
import os
import json
import math
import statistics as st
import sys
import time
from pathlib import Path

WINDOWS_MS = ((0, 50), (50, 200), (200, 400), (400, 800))
FINAL_FRACTION = 0.75  # the final window is the last quarter of the burst
SETTLE_BLOCK_MS = 25  # settle time = end of the last 25 ms block whose median pass is more than SETTLE_TOL above the final level
SETTLE_TOL = 0.03
MS = 1_000_000


class GapError(Exception):
    pass


def run_gap_trials(call_pass, gaps_s, burst_s, sleep=time.sleep, clock=time.perf_counter_ns, max_calls=20000, stats=None, get_cpu=None):
    """One burst per gap. call_pass() returns [(wall_ns, dev_ns, digest), ...] for one pass over the programs.
    With get_cpu (sched_getcpu), the burst also records pass_cpu: the CPU of every pass, -1 when it changed during the pass."""
    bursts, total, ref = [], 0, None
    for gap in gaps_s:
        sleep(gap)
        s0 = stats() if stats else (0, 0)
        t0 = clock()
        offsets, walls, devs, per_pass, pass_cpu = [], [], [], 1, []
        while clock() - t0 < burst_s * 1e9:
            pass_off = clock() - t0
            cpu0 = get_cpu() if get_cpu else None
            res = call_pass()
            if get_cpu:
                cpu1 = get_cpu()
                pass_cpu.append(cpu0 if cpu0 == cpu1 else -1)
            per_pass = len(res)
            total += len(res)
            if total > max_calls:
                raise GapError("call cap %d reached" % max_calls)
            digest = 0
            used = 0
            for wall, dev, dg in res:
                offsets.append(pass_off + used)
                walls.append(wall)
                devs.append(dev)
                used += wall
                digest ^= dg
            if ref is None:
                ref = digest
            elif digest != ref:
                raise GapError("pass digest %x differs from the first pass %x" % (digest, ref))
        s1 = stats() if stats else (0, 0)
        bursts.append({"gap_s": gap, "offset_ns": offsets, "wall_ns": walls, "dev_ns": devs, "per_pass": per_pass,
                       "busy_ns": s1[0] - s0[0], "jobs": s1[1] - s0[1]})
        if get_cpu:
            bursts[-1]["pass_cpu"] = pass_cpu
    return bursts



def _finite(v):
    """A real, finite number: bools are not numbers, and a JSON whole number past
    the float range makes math.isfinite raise OverflowError - refused like NaN."""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:
        return False


def _series(burst, key):
    """A burst field that must be a list of finite numbers; anything else is a malformed receipt, not a sum."""
    vals = burst.get(key)
    if not isinstance(vals, list) or any(not _finite(v) for v in vals):
        raise GapError("burst %s is not a list of finite numbers" % key)
    return vals


def _burst_geometry(burst, per_pass):
    """(calls per pass, walls, offsets, whole passes) of one receipt burst.

    A --summarize file can be hand-edited or truncated: per_pass must be a positive
    integer and offset_ns must index every pass wall_ns describes, or refuse."""
    if not isinstance(burst, dict):
        raise GapError("a burst is a JSON object, not %s" % type(burst).__name__)
    pp = per_pass or burst.get("per_pass") or 1
    if not isinstance(pp, int) or isinstance(pp, bool) or pp < 1:
        raise GapError("calls per pass %r is not a positive integer" % (pp,))
    walls, offs = _series(burst, "wall_ns"), _series(burst, "offset_ns")
    n_pass = len(walls) // pp
    if len(offs) < n_pass * pp:
        raise GapError("burst has %d offsets for the %d passes of %d calls its walls describe"
                       % (len(offs), n_pass, pp))
    return pp, walls, offs, n_pass


def analyze(burst, per_pass=None):
    """Windows, final level and settle time, all on whole passes: a pass is the sum of its calls' walls, so programs of different
    length inside a pass do not make the medians swing between two levels. per_pass defaults to the burst's own record, else 1."""
    pp, walls, offs, n_pass = _burst_geometry(burst, per_pass)
    gap_s = burst.get("gap_s")
    if not _finite(gap_s):
        raise GapError("burst gap_s %r is not a finite number" % (gap_s,))
    jobs, busy = burst.get("jobs"), burst.get("busy_ns")
    if jobs is not None and not _finite(jobs):
        raise GapError("burst jobs %r is not a finite number" % (jobs,))
    if busy is not None or jobs:
        if not _finite(busy):
            raise GapError("burst busy_ns %r is not a finite number" % (busy,))
    if n_pass < 1:
        # A truncated or stale burst (fewer walls than one pass, or none)
        # used to die on po[-1].
        raise GapError("burst has %d walls for %d-call passes - no whole pass"
                       % (len(walls), pp))
    pw = [sum(walls[i * pp:(i + 1) * pp]) / pp for i in range(n_pass)]  # mean call wall of each pass
    po = [offs[i * pp] for i in range(n_pass)]
    final_from = FINAL_FRACTION * po[-1]
    final = st.median(w for o, w in zip(po, pw) if o >= final_from)
    if final <= 0:
        # Every window's excess divides by the final level; a zeroed
        # burst must refuse, not ZeroDivisionError.
        raise GapError("final pass level %s ns is not positive" % final)
    windows = []
    for lo, hi in WINDOWS_MS:
        sel = [w for o, w in zip(po, pw) if lo * MS <= o < hi * MS]
        med = st.median(sel) if sel else None
        windows.append({"lo_ms": lo, "hi_ms": hi, "n": len(sel) * pp, "median_ns": med,
                        "excess_pct": None if med is None else 100 * (med / final - 1)})
    blocks = {}
    for o, w in zip(po, pw):
        blocks.setdefault(int(o // (SETTLE_BLOCK_MS * MS)), []).append(w)
    slow = [k for k, v in blocks.items() if st.median(v) > final * (1 + SETTLE_TOL)]
    settle_ms = 0 if not slow else (max(slow) + 1) * SETTLE_BLOCK_MS
    return {"gap_s": gap_s, "n": len(walls), "final_ns": final, "windows": windows, "settle_ms": settle_ms,
            "busy_per_job_ns": burst["busy_ns"] / burst["jobs"] if burst.get("jobs") else None}


def cluster_view(burst, clusters, per_pass=None):
    """For each window after the burst start: the share of passes by the cluster their CPU belongs to (keys of clusters, plus
    "moved" for passes whose CPU changed and "other"), the median pass per cluster, and how far above the "fast" cluster's median
    the "slow" one's is (None when either has no pass). Needs a burst recorded with get_cpu."""
    pp, walls, offs, _ = _burst_geometry(burst, per_pass)
    cpus = burst.get("pass_cpu")
    if not isinstance(cpus, list) or any(not isinstance(c, int) or isinstance(c, bool) for c in cpus):
        raise GapError("burst pass_cpu is not a list of CPUs")
    if not isinstance(clusters, dict) or any(not isinstance(v, list) for v in clusters.values()):
        raise GapError("clusters is not a name -> cpu list map")
    if "fast" not in clusters or "slow" not in clusters:
        raise GapError("clusters has no fast and slow entries")
    n_pass = min(len(walls) // pp, len(cpus))
    if len(offs) < n_pass * pp:
        raise GapError("burst has %d offsets for the %d passes of %d calls its walls describe"
                       % (len(offs), n_pass, pp))
    pw = [sum(walls[i * pp:(i + 1) * pp]) / pp for i in range(n_pass)]
    po = [offs[i * pp] for i in range(n_pass)]

    def name(c):
        if c == -1:
            return "moved"
        return next((k for k, v in clusters.items() if c in v), "other")
    out = []
    for lo, hi in WINDOWS_MS:
        sel = [(name(c), w) for o, w, c in zip(po, pw, cpus) if lo * MS <= o < hi * MS]
        names = list(clusters) + ["moved", "other"]
        share = {k: (sum(1 for n, _ in sel if n == k) / len(sel) if sel else 0.0) for k in names}
        med = {k: (st.median(w for n, w in sel if n == k) if any(n == k for n, _ in sel) else None) for k in names}
        f, s = med.get("fast"), med.get("slow")
        out.append({"lo_ms": lo, "hi_ms": hi, "n": len(sel), "share": share, "median_ns": med,
                    "slow_over_fast_pct": None if f is None or s is None or f <= 0 else 100 * (s / f - 1)})
    return out


def summarize(result):
    if not isinstance(result, dict):
        raise GapError("a receipt is a JSON object, not %s" % type(result).__name__)
    meta = result.get("meta")
    if not isinstance(meta, dict):
        raise GapError("receipt has no meta object")
    for key in ("backend", "burst_s", "calls_per_pass", "gaps_s"):
        if key not in meta:
            raise GapError("receipt meta has no %s" % key)
    if not _finite(meta["burst_s"]):
        raise GapError("receipt meta burst_s %r is not a finite number" % (meta["burst_s"],))
    cpp = meta["calls_per_pass"]
    if not isinstance(cpp, int) or isinstance(cpp, bool) or cpp < 1:
        raise GapError("receipt meta calls_per_pass %r is not a positive integer" % (cpp,))
    if not isinstance(result.get("bursts"), list):
        raise GapError("receipt bursts is not a list")
    lines = ["backend %s, burst %.2f s, %d programs per pass, gaps %s" %
             (meta["backend"], meta["burst_s"], meta["calls_per_pass"], meta["gaps_s"]),
             "gap_s   calls  final_us  excess% in " + " ".join("%d-%dms" % w for w in WINDOWS_MS) + "   settle_ms  busy/job_us"]
    for b in result["bursts"]:
        a = analyze(b, meta["calls_per_pass"])
        ex = " ".join("%8s" % ("-" if w["excess_pct"] is None else "%+.1f" % w["excess_pct"]) for w in a["windows"])
        bj = "-" if a["busy_per_job_ns"] is None else "%.1f" % (a["busy_per_job_ns"] / 1e3)
        lines.append("%5.2f %7d %9.1f %s %10.0f %11s" % (a["gap_s"], a["n"], a["final_ns"] / 1e3, ex, a["settle_ms"], bj))
    if result.get("clusters") and all(isinstance(b, dict) and "pass_cpu" in b for b in result["bursts"]):
        lines.append("share of passes on the slow cluster (slow-over-fast median pass %) by window, per burst:")
        for b in result["bursts"]:
            v = cluster_view(b, result["clusters"], meta["calls_per_pass"])
            lines.append("%5.2f " % b["gap_s"] + " ".join("%3.0f%%(%s)" % (100 * w["share"]["slow"], "-" if w["slow_over_fast_pct"] is None else "%+.0f" % w["slow_over_fast_pct"]) for w in v))
    return "\n".join(lines)


def resident_backend(spec, n, tools_dir):
    sys.path.insert(0, str(tools_dir))
    import ane_chain
    import ane_wavefront_bench as bench
    progs = json.loads(Path(spec).read_text())["programs"]
    if len(progs) < n:
        raise GapError("spec has %d programs, need %d" % (len(progs), n))
    paths = sorted(glob.glob("/sys/kernel/debug/*/resident"))
    if not paths:
        raise GapError("no resident debugfs session")
    res = ane_chain.open_resident(paths[0]).open()
    hs = bench.retain_all(res, progs[:n])

    def call_pass():
        out = []
        for h in hs:
            t0 = time.perf_counter_ns()
            ns, dg = res.call(h)
            out.append((time.perf_counter_ns() - t0, ns, dg))
        return out

    def close():
        bench.free_all(res, hs)
        res.close()
    return call_pass, close, len(hs)


def direct_backend(anecs, tools_dir):
    sys.path.insert(0, str(Path(tools_dir) / "qwen4"))
    import ane_direct
    progs = [ane_direct.Prog(a) for a in anecs]

    def call_pass():
        out = []
        for p in progs:
            ns = int(p.exec_only() * 1e9)
            out.append((ns, ns, 0))
        return out

    def close():
        for p in reversed(progs):
            p.free()
    return call_pass, close, len(progs)


def take_lock(no_lock, held=None, lock_path=None):
    """The device lock file to close at the end, or None when the guard's inherited fd already holds it or --no-lock is given.

    --no-lock is for a run under sudo, which closes the guard's inherited fd: held_lock_fd() then reads None and a flock on the
    lock file would wait on the guard's own lock for ever. Pass it only when a guard or the caller holds the lock."""
    import fcntl
    import ane_run_lock
    if no_lock or (held or ane_run_lock.held_lock_fd)() is not None:
        return None
    f = open(lock_path or ane_run_lock.DEFAULT_LOCK_PATH, "w")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


@contextlib.contextmanager
def pinned(cpu, set_aff=os.sched_setaffinity, get_aff=os.sched_getaffinity):
    """Pin the calling thread's process to one CPU for the block and restore the original mask on every exit; None does nothing."""
    if cpu is None:
        yield
        return
    orig = get_aff(0)
    set_aff(0, {cpu})
    try:
        yield
    finally:
        set_aff(0, orig)


def fast_slow_clusters():
    """{"fast": CPUs of the cpufreq policy with the highest max frequency, "slow": the CPUs of all the others}."""
    pols = []
    for p in sorted(Path("/sys/devices/system/cpu/cpufreq").glob("policy*")):
        cpus = [int(x) for x in (p / "related_cpus").read_text().split()]
        pols.append((int((p / "cpuinfo_max_freq").read_text()), p.name, cpus))
    pols.sort(reverse=True)
    return {"fast": pols[0][2], "slow": [c for _, _, cpus in pols[1:] for c in cpus]}


def stats_reader(pattern="/sys/devices/platform/soc/*/ane_stats"):
    nodes = sorted(glob.glob(pattern))

    def read():
        busy = jobs = 0
        for node in nodes:
            d = dict(line.split() for line in Path(node).read_text().split("\n") if line.strip())
            busy += int(d["busy_ns"])
            jobs += int(d["jobs"])
        return busy, jobs
    return read if nodes else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", choices=("resident", "direct"))
    ap.add_argument("--spec")
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--anec", action="append", default=[])
    ap.add_argument("--gaps", default="10,0.2,3,10,0.2")
    ap.add_argument("--burst-s", type=float, default=0.8)
    ap.add_argument("--max-calls", type=int, default=20000)
    ap.add_argument("--no-lock", action="store_true", help="do not take /var/tmp/ane-run.lock (the caller or the guard holds it)")
    ap.add_argument("--pin-cpu", type=int, help="pin the process to this CPU for the whole run")
    ap.add_argument("--record-cpu", action="store_true", help="record the CPU of every pass (sched_getcpu) and the fast/slow cluster map")
    ap.add_argument("--out")
    ap.add_argument("--summarize")
    args = ap.parse_args()
    if args.summarize:
        try:
            print(summarize(json.loads(Path(args.summarize).read_text())))
        except (OSError, ValueError, GapError) as e:
            print(f"refused: {e}", file=sys.stderr)
            sys.exit(2)
        return
    tools_dir = Path(__file__).resolve().parent
    sys.path.insert(0, str(tools_dir))
    lock = take_lock(args.no_lock)
    gaps = [float(g) for g in args.gaps.split(",")]
    if args.backend == "resident":
        call_pass, close, per_pass = resident_backend(args.spec, args.n, tools_dir)
    elif args.backend == "direct":
        if not args.anec:
            raise SystemExit("--backend direct needs --anec")
        call_pass, close, per_pass = direct_backend(args.anec, tools_dir)
    else:
        raise SystemExit("--backend is required")
    try:
        with pinned(args.pin_cpu):
            bursts = run_gap_trials(call_pass, gaps, args.burst_s, max_calls=args.max_calls, stats=stats_reader(),
                                    get_cpu=ctypes.CDLL(None).sched_getcpu if args.record_cpu else None)
    finally:
        close()
    result = {"meta": {"backend": args.backend, "burst_s": args.burst_s, "gaps_s": gaps, "calls_per_pass": per_pass, "pin_cpu": args.pin_cpu,
                       "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, "bursts": bursts}
    if args.record_cpu:
        result["clusters"] = fast_slow_clusters()
    if args.out:
        Path(args.out).write_text(json.dumps(result))
    print(summarize(result))
    if lock is not None:
        lock.close()


if __name__ == "__main__":
    main()
