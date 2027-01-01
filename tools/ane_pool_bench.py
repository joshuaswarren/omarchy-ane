#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Dual-engine throughput A/B on resident sessions.

--engine takes a resident debugfs node or a /dev/accel/accelN device;
each path is opened through ane_chain.open_resident, which picks the
transport the path speaks.

--mode static assigns jobs alternately (engine0 gets jobs 0,2,4..., the
ane_chain spec model); --mode pool runs the same jobs through
EnginePool's work-conserving pull queue. Both retain the program once
per engine and report wall seconds and the per-engine split, so the
pair makes the static-vs-pull delta visible on real firmware. Both
measure through ioctl completion without copying outputs to Python bytes.

    ane_pool_bench.py --engine /sys/kernel/debug/ane/resident \
        --engine /sys/kernel/debug/ane1/resident \
        --pack /path/to/prog.anep \
        --fw ane_h18_prog-parakeet-whole.bin \
        --in-id 5 --in-len 6000 --in-id 6 --in-len 768000 \
        --out-id 4 --out-len 480000 --out-id 7 --out-len 750 \
        --jobs 400 --mode pool --reps 1

Retain layout defaults follow ane_chain's emitter layout for the pack;
pass --bufs/--text/--text-const/--kern/--kern-slot only to override.
"""

import argparse
import json
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ane_chain
import ane_engine_pool
from ane_engine_pool import EnginePool


def _layout(args, secs, ios):
    if not args.pack and (args.bufs is None or args.text is None):
        raise ane_chain.ChainError(
            "--pack is required unless both --bufs and --text are given: "
            "with no io surface list the emitter default maps text onto "
            "bufs and ane_h18_res_plan_ranges refuses the self-overlap")
    prog = {"file": args.pack}
    for key in ("bufs", "text", "text_const", "kern", "kern_slot"):
        value = getattr(args, key)
        if value is not None:
            prog[key] = int(value) if key == "kern_slot" else str(value)
    return ane_chain._resolve_layout("pack", prog, secs, ios)


def _io_pairs(args):
    if len(args.in_id) != len(args.in_len):
        raise ane_chain.ChainError(
            "--in-id and --in-len must repeat the same number of times")
    if len(args.out_id) != len(args.out_len):
        raise ane_chain.ChainError(
            "--out-id and --out-len must repeat the same number of times")
    return (list(zip(args.in_id, args.in_len)),
            list(zip(args.out_id, args.out_len)))


def _jobs(args):
    ins, outs = _io_pairs(args)
    inputs = [
        (in_id, bytes((i * 131 + 7) & 0xFF for i in range(in_len)))
        for in_id, in_len in ins
    ]
    return [{"inputs": inputs, "outputs": outs}
            for _ in range(args.jobs)]


def _run_pool(sessions, jobs, submit):
    pool = EnginePool(sessions)
    t0 = time.perf_counter()
    result = pool.run(jobs, submit)
    wall = time.perf_counter() - t0
    return wall, result.engine_calls


def _run_static(sessions, jobs, submit):
    """The ane_chain model: fixed per-engine job lists, one thread each."""
    calls = [[0, 0.0] for _ in sessions]
    errors = []

    def worker(engine_idx, session, my_jobs):
        for index, job in my_jobs:
            t0 = time.perf_counter()
            try:
                submit(session, engine_idx, job)
            except Exception as exc:  # noqa: BLE001 - reported like the pool
                errors.append((index, exc))
                return
            calls[engine_idx][0] += 1
            calls[engine_idx][1] += time.perf_counter() - t0

    t0 = time.perf_counter()
    threads = [
        threading.Thread(target=worker, args=(
            i, session, [(k, jobs[k]) for k in range(i, len(jobs),
                                                  len(sessions))]))
        for i, session in enumerate(sessions)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        index, exc = errors[0]
        raise ane_chain.ChainError("job %d failed: %s" % (index, exc))
    return time.perf_counter() - t0, calls


def _open_sessions(paths):
    return [ane_engine_pool.open_session_for_dispatch(path) for path in paths]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--engine", action="append", required=True,
                    help="engine session path: a resident debugfs node or "
                         "a /dev/accel/accelN device; repeat per engine")
    ap.add_argument("--fw", required=True,
                    help="firmware name for the retain (as /lib/firmware)")
    ap.add_argument("--pack", help="ANEP pack for the emitter-default layout")
    for key in ("bufs", "text", "text_const", "kern", "kern_slot"):
        ap.add_argument("--" + key.replace("_", "-"),
                        help="retain layout override")
    ap.add_argument("--in-id", type=int, action="append", required=True,
                    help="input surface id; repeat per input")
    ap.add_argument("--in-len", type=int, action="append", required=True,
                    help="input surface byte length; repeat per input")
    ap.add_argument("--out-id", type=int, action="append", required=True,
                    help="output surface id; repeat per output")
    ap.add_argument("--out-len", type=int, action="append", required=True,
                    help="output surface byte length; repeat per output")
    ap.add_argument("--jobs", type=int, default=400)
    ap.add_argument("--mode", choices=["static", "pool"], required=True)
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--warm", type=int, default=2,
                    help="warm jobs per engine, untimed")
    args = ap.parse_args()

    ins, outs = _io_pairs(args)

    secs, ios = ([], [])
    if args.pack:
        secs, ios = ane_chain.parse_anep(Path(args.pack).read_bytes())
    layout = _layout(args, secs, ios)

    sessions = _open_sessions(args.engine)
    try:
        retain_s = []
        handles = []
        for session in sessions:
            t0 = time.perf_counter()
            handles.append(session.retain(args.fw, layout["bufs"],
                                          layout["text"],
                                          layout["text_const"],
                                          layout["kern"],
                                          layout["kern_slot"]))
            retain_s.append(time.perf_counter() - t0)

        def submit(session, engine_idx, job):
            latency, digest, _ = session.call_multi(
                handles[engine_idx], job["inputs"], job["outputs"],
                copy_outputs=False)
            return latency, digest

        warm_job = {"inputs": [(in_id, b"\x00" * in_len)
                               for in_id, in_len in ins],
                    "outputs": outs}
        for _rep in range(args.warm):
            for i, session in enumerate(sessions):
                submit(session, i, warm_job)

        jobs = _jobs(args)
        runner = _run_static if args.mode == "static" else _run_pool
        rows = []
        for _rep in range(max(1, args.reps)):
            wall, calls = runner(sessions, jobs, submit)
            rows.append({
                "mode": args.mode,
                "wall_s": round(wall, 3),
                "jobs": args.jobs,
                "jobs_per_s": round(args.jobs / wall, 3),
                "engines": [
                    {"jobs": n, "seconds": round(s, 3),
                     "avg_ms": round(1000 * s / n, 2) if n else None}
                    for n, s in calls
                ],
            })
    finally:
        for session in sessions:
            session.close()
    print(json.dumps({
        "fw": args.fw, "mode": args.mode, "runs": rows,
        "copy_outputs": False,
        "retain_s": [round(r, 3) for r in retain_s],
        "layout": {k: hex(v) for k, v in layout.items()},
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
