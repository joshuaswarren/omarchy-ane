#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""Matched ABBA for static MIL routing (host pass and NumPy reference, not ANE)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import platform
import statistics
import sys
from collections import Counter
from math import prod
from pathlib import Path
from time import perf_counter_ns

import numpy as np

import mil_eval
import mil_fold_prepass as candidate


def mil(body, sig, returns):
    return (f"program(1.3)\n{{\n    func main<ios18>({sig}) {{\n"
            + "\n".join(f"        {line}" for line in body)
            + f"\n    }} -> ({', '.join(returns)});\n}}\n")


def index(name, values):
    ty = f"tensor<int32, [{len(values)}]>"
    return f'{ty} {name} = const()[name = string("{name}"), val = {ty}({list(values)})];'


def routing_graph(groups, rows, width):
    """Eight-way expert packing, select one lane, then rejoin two of its tiles."""
    lane_names = [f"fp16_lane{i}" for i in range(8)]
    sig = ", ".join(f"tensor<fp16, [{rows}, {width}]> {n}" for n in lane_names)
    body = []
    returns = []
    for i in range(groups):
        axis, flag, bank, lane, out = (f"{s}{i}" for s in ("ax", "il", "bank", "lane", "out"))
        # Vary the selected lane across groups while keeping the input and
        # output shapes identical for baseline and candidate.
        body += [f'int32 {axis} = const()[name = string("{axis}"), val = int32(1)];',
                 f'bool {flag} = const()[name = string("{flag}"), val = bool(false)];',
                 (f'tensor<fp16, [{rows}, {8*width}]> {bank} = concat(axis = {axis}, '
                  f'interleave = {flag}, values = ({", ".join(lane_names)}))[name = string("{bank}")];'),
                 index(f"b{i}", [0, (i % 8) * width]), index(f"s{i}", [rows, width]),
                 (f'tensor<fp16, [{rows}, {width}]> {lane} = slice_by_size(begin = b{i}, '
                  f'size = s{i}, x = {bank})[name = string("{lane}")];')]
        tiles = []
        for j, (offset, count) in enumerate(((0, width // 2), (width // 2, width - width // 2))):
            tile = f"tile{i}_{j}"
            body += [index(f"b_{tile}", [0, offset]), index(f"s_{tile}", [rows, count]),
                     (f'tensor<fp16, [{rows}, {count}]> {tile} = slice_by_size(begin = b_{tile}, '
                      f'size = s_{tile}, x = {lane})[name = string("{tile}")];')]
            tiles.append(tile)
        body.append(f'tensor<fp16, [{rows}, {width}]> {out} = concat(axis = {axis}, '
                    f'interleave = {flag}, values = ({", ".join(tiles)}))[name = string("{out}")];')
        returns.append(out)
    rng = np.random.default_rng(10815)
    inputs = {n: rng.standard_normal((rows, width)) for n in lane_names}
    for x in inputs.values():
        x[0, 0] = -0.0
    return mil(body, sig, returns), inputs


def ref_program(text, inputs):
    ops, returns = candidate.parse_ops(text)
    return ({n: x.shape for n, x in inputs.items()}, candidate.eval_literal_consts(ops),
            [(o.name, o.kind, o.args) for o in ops if o.kind != "const"], returns)


def assert_bit_parity(expected, actual):
    assert list(expected) == list(actual), "output names/order differ"
    for name, a in expected.items():
        b = actual[name]
        assert a.dtype == b.dtype and a.shape == b.shape, f"{name}: shape or dtype differs"
        assert a.tobytes() == b.tobytes(), f"{name}: output bytes differ"


def load_baseline(path):
    spec = importlib.util.spec_from_file_location("mil_fold_before", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def optimize(module, text):
    ops, returns, report = module.fold_program(text)
    return module.emit_text(ops, returns, module.split_text(text)[0]), report


def op_counts(text):
    ops, _ = candidate.parse_ops(text)
    kinds = Counter(o.kind for o in ops)
    return {"ops": len(ops), "non_const_ops": len(ops) - kinds["const"],
            "by_kind": dict(kinds),
            "concat_elements": sum(prod(o.dims) for o in ops if o.kind == "concat")}


def abba(before, after, rounds):
    calls = [before, after]
    samples = [[], []]
    for call in calls:
        call()
    for _ in range(rounds):
        for side in (0, 1, 1, 0):
            start = perf_counter_ns()
            calls[side]()
            samples[side].append((perf_counter_ns() - start) / 1e6)
    a, b = map(statistics.median, samples)
    return {"before_ms": a, "after_ms": b, "speedup": a / b,
            "before_samples_ms": samples[0], "after_samples_ms": samples[1]}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--baseline", type=Path, required=True, help="Base SHA's mil_fold_prepass.py")
    ap.add_argument("--groups", type=int, default=24)
    ap.add_argument("--rows", type=int, default=1024)
    ap.add_argument("--lane-width", type=int, default=64)
    ap.add_argument("--rounds", type=int, default=7)
    args = ap.parse_args()
    if min(args.groups, args.rows, args.rounds) < 1 or args.lane_width < 2:
        ap.error("positive groups, rows and rounds, and lane width >= 2 are required")

    base = load_baseline(args.baseline)
    text, inputs = routing_graph(args.groups, args.rows, args.lane_width)
    old_text, _ = optimize(base, text)
    new_text, report = optimize(candidate, text)
    old_ref, new_ref = (ref_program(t, inputs) for t in (old_text, new_text))
    assert_bit_parity(*(mil_eval.run_mil(ref_program(t, inputs), inputs)
                        for t in (text, old_text)))
    assert_bit_parity(mil_eval.run_mil(old_ref, inputs), mil_eval.run_mil(new_ref, inputs))
    raw, before, after = (op_counts(t) for t in (text, old_text, new_text))
    assert after["concat_elements"] == 0 < raw["concat_elements"]
    assert after["non_const_ops"] <= before["non_const_ops"]
    assert after["non_const_ops"] == args.groups
    print(json.dumps({
        "scope": "static synthetic expert routing; no coremlc or ANE timing",
        "platform": platform.platform(), "numpy": np.__version__, "bit_exact": True,
        "groups": args.groups, "rows": args.rows, "lane_width": args.lane_width,
        "order": "ABBA", "rounds": args.rounds, "before": before, "after": after,
        "rewrites": {k: report[k] for k in ("slices_routed", "adjacent_slices_joined")},
        "host_parse_optimize_emit": abba(lambda: optimize(base, text),
                                          lambda: optimize(candidate, text), args.rounds),
        "reference_first_result": abba(lambda: mil_eval.run_mil(old_ref, inputs),
                                       lambda: mil_eval.run_mil(new_ref, inputs), args.rounds),
    }, indent=2))


if __name__ == "__main__":
    main()
