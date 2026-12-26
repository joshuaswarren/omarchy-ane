#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Matched ABBA for staged-Qwen GGUF host preparation; no device or model download."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import statistics
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

import numpy as np
from gguf import GGMLQuantizationType, GGUFReader, GGUFWriter

from staged_gguf_weights import load_host_weights

ORDER = "ABBA"


def fixture(path, rows, width, *, quantized=True):
    rng = np.random.default_rng(14018)
    writer = GGUFWriter(path, "qwen3_5")
    writer.add_uint32("qwen3_5.attention.key_length", 128)
    if quantized:
        blocks = rows * (width // 256)
        raw = rng.integers(0, 256, (blocks, 210), dtype=np.uint8)
        raw[:, 208:210] = (rng.uniform(1e-4, .01, blocks).astype("<f2")
                          .view(np.uint8).reshape(blocks, 2))
        writer.add_tensor("token_embd.weight", raw.reshape(rows, -1), raw_dtype=GGMLQuantizationType.Q6_K)
    else:
        host = rng.standard_normal((rows, width), dtype=np.float32)
        host[0, 0] = -0.0
        writer.add_tensor("token_embd.weight", host)
    writer.add_tensor("output_norm.weight", rng.standard_normal(width, dtype=np.float32))
    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_tensors_to_file()
    writer.close()


def exact_base(path):
    # The base runner normally loads the device at module scope. Extract
    # only its exact loader so ABBA cannot start an ANE backend.
    tree = ast.parse(path.read_text(), filename=str(path))
    func = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "load_gguf_parts")
    env = {"np": np, "f16": np.float16}
    exec(compile(ast.Module(body=[func], type_ignores=[]), str(path), "exec"), env)
    load = env[func.name]

    def materialize(path):
        embedding, norm, head = load(path)
        head_t = np.ascontiguousarray(head.T, np.float32)
        return embedding, norm, head_t, GGUFReader(path).fields

    return materialize


def digest(values):
    h = hashlib.sha256()
    for a in values[:3]:
        h.update(f"{a.shape}:{a.dtype.str}\n".encode())
        h.update(memoryview(a).cast("B"))
    for key, field in values[3].items():
        h.update(key.encode() + b"\0")
        for part in field.parts:
            h.update(part.tobytes())
    return h.hexdigest()


def compare(path, base, blocks):
    arms = {"A": base, "B": load_host_weights}
    expected = digest(base(path))
    if digest(load_host_weights(path)) != expected:
        raise ValueError("cold-start embedding, norm, head or metadata differ")
    legs = []
    for arm in ORDER * blocks:
        start = perf_counter_ns()
        values = arms[arm](path)
        elapsed = perf_counter_ns() - start
        if digest(values) != expected:
            raise ValueError(f"materialized output changed in arm {arm}")
        del values
        legs.append({"arm": arm, "ms": elapsed / 1e6})
    med = {arm: statistics.median(leg["ms"] for leg in legs if leg["arm"] == arm) for arm in arms}
    return {"sha256": expected, "median_ms": med, "speedup": med["A"] / med["B"], "legs": legs}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--baseline", type=Path, required=True)
    ap.add_argument("--base-sha", required=True)
    ap.add_argument("--head-sha", required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--blocks", type=int, default=3)
    args = ap.parse_args()
    if args.blocks < 1:
        ap.error("--blocks must be positive")
    base = exact_base(args.baseline)
    cases = []
    with TemporaryDirectory(prefix="staged-host-weights-") as tmp:
        for rows in (8192, 32769):
            path = Path(tmp) / f"q6k-{rows}.gguf"
            fixture(path, rows, 2048)
            cases.append({"rows": rows, **compare(path, base, args.blocks)})
    args.output.write_text(json.dumps({"base": args.base_sha, "head": args.head_sha,
                                       "order": ORDER * args.blocks, "cases": cases}, indent=2) + "\n")
    print("| Q6_K head shape | Byte parity | Base -> PR (ms) | Reduction |")
    print("|---|---|---:|---:|")
    for case in cases:
        a, b = (case["median_ms"][arm] for arm in "AB")
        print(f"| {case['rows']} x 2048 | exact | {a:.2f} -> {b:.2f} | {100 * (1 - b / a):.1f}% |")


if __name__ == "__main__":
    main()
