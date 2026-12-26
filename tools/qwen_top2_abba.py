#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""ABBA for the host-side per-token Qwen top-two pick, not ANE token/s.

Both arms scan the same prebuilt, read-only float32 rows. A is the retired
copy/mask/argmax; B is qwen_m2_decode.top2. The default vocabulary size is
Qwen3.8-2B's 248,320. No weights, device, compiler, or model download.
"""

import argparse
import json
import os
import platform
import statistics
import struct
import time

import numpy as np

from qwen_m2_decode import top2


def prior_top2(logits):
    first = int(np.argmax(logits))
    rest = logits.copy()
    rest[first] = -np.inf
    second = int(np.argmax(rest))
    return first, float(logits[first]), second, float(logits[second])


def bits(result):
    i, v, j, w = result
    return struct.pack('<qdqd', i, v, j, w)


def make_rows(vocab):
    rng = np.random.default_rng(30418)
    rows = rng.standard_normal((8, vocab), dtype=np.float32)
    for i, row in enumerate(rows):
        row[(vocab - 1) * i // (len(rows) - 1)] = 12.0
    rows[4, -1] = 12.0  # equal winners on opposite sides of the row
    rows.flags.writeable = False
    return tuple(rows)


def timed(fn, rows, loops):
    start = time.perf_counter_ns()
    for _ in range(loops):
        for row in rows:
            fn(row)
    return (time.perf_counter_ns() - start) / (len(rows) * loops * 1000)


def bench(vocab, pairs, loops):
    rows = make_rows(vocab)
    if any(bits(prior_top2(row)) != bits(top2(row)) for row in rows):
        raise AssertionError('top-two ids or score bits differ from the copy/mask arm')
    arms = {'A': prior_top2, 'B': top2}
    for fn in arms.values():
        timed(fn, rows, loops)
    samples = {'A': [], 'B': []}
    blocks = []
    for _ in range(pairs):
        block = [timed(arms[arm], rows, loops) for arm in 'ABBA']
        for arm, v in zip('ABBA', block):
            samples[arm].append(v)
        blocks.append((block[0] + block[3]) / (block[1] + block[2]))
    med = {arm: statistics.median(values) for arm, values in samples.items()}
    return {'vocab': vocab, 'rows': len(rows), 'parity_rows': len(rows), 'pairs': pairs,
            'loops': loops,
            'samples_us': samples, 'median_us': med, 'paired_speedups': blocks,
            'paired_median_speedup': statistics.median(blocks)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--vocab', type=int, action='append', help='one or more vocabulary sizes')
    parser.add_argument('--pairs', default=6, type=int, choices=range(1, 21), metavar='1..20')
    parser.add_argument('--loops', default=32, type=int, choices=range(1, 257), metavar='1..256')
    parser.add_argument('--cpu', type=int, help='pin only this benchmark process to one allowed Linux CPU')
    args = parser.parse_args()
    vocab = args.vocab or [248320]
    if any(not 2 <= n <= 1_000_000 for n in vocab):
        parser.error('--vocab must be between 2 and 1000000')
    if args.cpu is not None:
        os.sched_setaffinity(0, {args.cpu})
    print(json.dumps({'scope': 'host top-two selection only', 'python': platform.python_version(),
                      'numpy': np.__version__, 'machine': platform.machine(), 'cpu': args.cpu,
                      'results': [bench(n, args.pairs, args.loops) for n in vocab]}, indent=2))


if __name__ == '__main__':
    main()
