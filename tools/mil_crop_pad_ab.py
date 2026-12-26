#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""Matched host compiler-pass and reference-execution ABBA for static MIL pad/crop."""

import argparse
import json
from collections import Counter
from math import prod
from pathlib import Path

import numpy as np

import mil_eval
import mil_fold_prepass as candidate
from mil_slice_concat_ab import abba, assert_bit_parity, index, load_baseline, mil, optimize, ref_program


def graph(groups, *, constants):
    rng = np.random.default_rng(14003)
    if constants:
        rows, channels = 8, 64
        widths = [16, 488, 32, 928]
        out_rows, out_cols = 4, 16
    else:
        rows, channels = 256, 768
        widths = [16, 240, 32, 224]
        out_rows, out_cols = 128, 448
    wide_rows, wide_cols = rows + sum(widths[:2]), channels + sum(widths[2:])
    shape = f"tensor<fp16, [{rows}, {channels}]>"
    x = rng.integers(-8, 9, (rows, channels)).astype(np.float64)
    x[0, 1] = -0.0
    body = [index("p", widths), index("s", [out_rows, out_cols]),
            'string mode = const()[name = string("mode"), val = string("constant")];',
            'fp16 fill = const()[name = string("fill"), val = fp16(-0.0)];']
    if constants:
        body.append(f'{shape} x = const()[name = string("x"), val = {shape}({x.ravel().tolist()})];')
    names = []
    for i in range(groups):
        # Half the windows are entirely interior; the others keep part of the
        # original leading channel halo but discard the rest of the padded slab.
        body.extend([index(f"b{i}", [widths[0] + i % 3, widths[2] + (3 if i % 2 else -4)]),
                     (f'tensor<fp16, [{wide_rows}, {wide_cols}]> wide{i} = pad(x = x, pad = p, '
                      f'mode = mode, constant_val = fill)[name = string("wide{i}")];'),
                     (f'tensor<fp16, [{out_rows}, {out_cols}]> tile{i} = slice_by_size('
                      f'x = wide{i}, begin = b{i}, size = s)[name = string("tile{i}")];')])
        names.append(f"tile{i}")
    return mil(body, "" if constants else f"{shape} x", names), {} if constants else {"x": x}


def counts(text):
    ops, _ = candidate.parse_ops(text)
    kinds = Counter(op.kind for op in ops)
    return {"total_ops": len(ops), "non_const_ops": len(ops) - kinds["const"], "by_kind": dict(kinds),
            "pad_elements": sum(prod(op.dims) for op in ops if op.kind == "pad")}


def compare(base, *, groups, rounds, constants):
    text, inputs = graph(groups, constants=constants)
    old, _ = optimize(base, text)
    new, rewrite = optimize(candidate, text)
    ref, a, b = (ref_program(t, inputs) for t in (text, old, new))
    expected = mil_eval.run_mil(ref, inputs)
    assert_bit_parity(expected, mil_eval.run_mil(a, inputs))
    assert_bit_parity(expected, mil_eval.run_mil(b, inputs))
    raw, before, after = counts(text), counts(old), counts(new)
    if hasattr(base, "pass_crop_pad"):
        if after["pad_elements"] > before["pad_elements"] or after["pad_elements"] >= raw["pad_elements"]:
            raise ValueError("candidate did not preserve crop-pad materialization reduction")
    elif after["pad_elements"] >= before["pad_elements"]:
        raise ValueError("candidate did not reduce the padded materialization")
    return {"case": "constant-fold" if constants else "activation-crop", "bit_exact": True,
            "before": before, "after": after, "rewrite": rewrite,
            "host_prepass": abba(lambda: optimize(base, text), lambda: optimize(candidate, text), rounds),
            "numpy_reference": abba(lambda: mil_eval.run_mil(a, inputs), lambda: mil_eval.run_mil(b, inputs), rounds)}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--baseline", type=Path, required=True)
    ap.add_argument("--base-sha", required=True)
    ap.add_argument("--head-sha", required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--groups", type=int, default=8)
    ap.add_argument("--rounds", type=int, default=8)
    args = ap.parse_args()
    if min(args.groups, args.rounds) < 1:
        ap.error("groups and rounds must be positive")
    base = load_baseline(args.baseline)
    cases = [compare(base, groups=args.groups, rounds=args.rounds, constants=kind) for kind in (False, True)]
    args.output.write_text(json.dumps({"base": args.base_sha, "head": args.head_sha, "order": "ABBA",
                                       "rounds": args.rounds, "cases": cases}, indent=2) + "\n")
    print("| Case | Non-const ops A/B | Pad elements A/B | Host pass A -> B (ms) | NumPy A -> B (ms) |")
    print("|---|---:|---:|---:|---:|")
    for case in cases:
        before, after = case["before"], case["after"]
        host, ref = case["host_prepass"], case["numpy_reference"]
        print(f"| {case['case']} | {before['non_const_ops']}/{after['non_const_ops']} | "
              f"{before['pad_elements']}/{after['pad_elements']} | "
              f"{host['before_ms']:.3f} -> {host['after_ms']:.3f} | {ref['before_ms']:.3f} -> {ref['after_ms']:.3f} |")


if __name__ == "__main__":
    main()
