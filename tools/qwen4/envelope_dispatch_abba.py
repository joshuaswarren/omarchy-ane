#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""Matched envelope dispatch ABBA with fake programs, no ANE or native builds."""

import argparse
import ast
import importlib.util
import json
import platform
import queue
import statistics
import sys
import threading
import time
from pathlib import Path

import numpy as np
import session_prefill


class _Prog:
    def __init__(self, src, dst, delta, direct):
        self.src = src if direct else np.empty_like(src)
        self.dst = dst if direct else np.empty_like(dst)
        self.delta = delta
        self.execs = 0

    def send(self, ins):
        np.copyto(self.src, ins[0])

    def read(self, outs):
        np.copyto(outs[0], self.dst)

    def exec_only(self):
        self.execs += 1
        np.add(self.src, self.delta, out=self.dst)
        return 0.000125   # synthetic receipt field; no sleeping or device time


def _blocks(count, mode):
    blocks = []
    for i in range(count):
        direct = mode == "direct" or mode == "mixed" and i % 2 == 0
        x, gu, xp, y = [np.zeros((1, 4), dtype=np.int32) for _ in range(4)]
        blocks.append({"direct": direct, "xin": x, "gu_out": gu, "xp": xp, "y": y,
                       "gu": _Prog(x, gu, 1, direct), "dn": _Prog(xp, y, 5, direct)})
    return blocks


def _bridge(block):
    np.add(block["gu_out"], 3, out=block["xp"])


def _finish(block, renorm, snap):
    if not block["direct"]:
        block["dn"].read((block["y"],))
    if snap is not None:
        np.copyto(snap, block["y"])
    if renorm:
        np.add(block["y"], 7, out=block["xin"])


def load_before(path):
    tree = ast.parse(path.read_text(), filename=str(path))
    if any(isinstance(n, ast.FunctionDef) and n.name == "_plan_prefill" for n in tree.body):
        # Future PRs can benchmark against a base that already uses plans.
        spec = importlib.util.spec_from_file_location("session_prefill_before", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module
    envelope = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "envelope_run")
    names = {"_DagExec", "pipelined_layers", "_noop"}
    nodes = [n for n in envelope.body if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in names]
    # Only the original, unmodified scheduler definitions are loaded. In
    # particular, the baseline envelope function never opens a device lock
    # or probes/compiles a native bridge during the CPU benchmark.
    return compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec")


def _make_replay(source, blocks, layers):
    if hasattr(source, "_plan_prefill"):
        end_t = [None] * layers

        def stamp(ly):
            end_t[ly] = time.perf_counter()

        plan = source._plan_prefill(blocks, layers, _bridge, _finish, stamp)
        worker = source._DagExec()
        return lambda: worker.run(plan)[0], worker.close, len(plan.fns)

    def bridge_unused_pool(_pool, block):
        _bridge(block)

    scope = {"np": np, "queue": queue, "threading": threading, "time": time,
             "blocks": blocks, "finish": _finish, "do_bridge": bridge_unused_pool}
    exec(source, scope)  # noqa: S102 - scheduler definitions from the exact base checkout
    schedule = scope["pipelined_layers"]

    class Count:
        def run(self, fns, _kinds, _prereq, _layer_of, _layers):
            self.nodes = len(fns)
            return [], 0

    count = Count()
    schedule(None, layers, False, count)
    worker = scope["_DagExec"]()
    return lambda: schedule(None, layers, False, worker)[1], worker.close, count.nodes


def measure(base, mode, count, layers, rounds, replays):
    before_blocks = _blocks(count, mode)
    after_blocks = _blocks(count, mode)
    before, close_old, old_nodes = _make_replay(base, before_blocks, layers)
    after, close_new, new_nodes = _make_replay(session_prefill, after_blocks, layers)
    samples = [[], []]

    def replay(run, blocks):
        for i, block in enumerate(blocks):
            block["xin"].fill(i + 1)
        return run()

    try:
        # Check all output bytes, synthetic device time and the same number
        # of GE/DE executions. Neither timing arm skips actual fake work.
        for _ in range(3):
            assert replay(before, before_blocks) == replay(after, after_blocks)
            for a, b in zip(before_blocks, after_blocks):
                assert a["y"].tobytes() == b["y"].tobytes()
                assert a["gu"].execs == b["gu"].execs and a["dn"].execs == b["dn"].execs
        calls = ((before, before_blocks), (after, after_blocks))
        for _ in range(rounds):
            for side in (0, 1, 1, 0):
                start = time.perf_counter_ns()
                for _ in range(replays):
                    replay(*calls[side])
                samples[side].append((time.perf_counter_ns() - start) / (1e6 * replays))
    finally:
        close_old()
        close_new()
    a, b = map(statistics.median, samples)
    return {"layout": mode, "before_nodes": old_nodes, "after_nodes": new_nodes,
            "device_calls": count * layers * 2, "bit_exact": True,
            "before_ms": a, "after_ms": b, "speedup": a / b,
            "before_samples_ms": samples[0], "after_samples_ms": samples[1]}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--baseline", type=Path, required=True, help="Base SHA's session_prefill.py")
    ap.add_argument("--blocks", type=int, default=16)
    ap.add_argument("--layers", type=int, default=8)
    ap.add_argument("--rounds", type=int, default=7)
    ap.add_argument("--replays", type=int, default=4)
    args = ap.parse_args()
    if min(args.blocks, args.layers, args.rounds, args.replays) <= 0:
        ap.error("blocks, layers, rounds and replays must be positive")
    source = load_before(args.baseline)
    print(json.dumps({"scope": "steady-state CPU dispatch with tiny fake surfaces; no ANE execution",
                      "platform": platform.platform(), "numpy": np.__version__, "order": "ABBA",
                      "blocks": args.blocks, "layers": args.layers, "rounds": args.rounds,
                      "replays_per_sample": args.replays,
                      "cases": [measure(source, layout, args.blocks, args.layers, args.rounds, args.replays)
                                for layout in ("direct", "mixed", "staged")]}, indent=2))


if __name__ == "__main__":
    main()
