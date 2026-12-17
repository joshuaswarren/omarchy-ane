#!/usr/bin/env python3
"""Exact minimum, over every way of choosing each program's named set, of the programs swapped per cycle (model-2).

Each job i names a set N(i) of programs that contains i and has exactly six members (its own program and five peers; the
capacity read from the group-scaling runs, 25 resident handles at 5 per peer). The search is a min-plus dynamic program over the
cycle, started from every possible N(0). It is compared with the group's order and the block order from link-order-model.py.
Sets of fewer than six programs are not searched. usage: optimum-order.py [kmax, default 12]
"""
import importlib.util
import itertools
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("model", HERE / "link-order-model.py")
if spec is None or spec.loader is None:
    sys.exit("cannot load link-order-model.py")
model = importlib.util.module_from_spec(spec)
spec.loader.exec_module(model)


def units(sets):
    k = len(sets)
    return sum(len(sets[i] ^ sets[(i + 1) % k]) for i in range(k))


def popcount(a):
    a = a.astype(np.uint16)
    c = np.zeros_like(a)
    while a.any():
        c += a & 1
        a >>= 1
    return c.astype(np.int16)


def optimum(k):
    allowed = []
    for i in range(k):
        masks = []
        for comb in itertools.combinations([j for j in range(k) if j != i], 5):
            m = 1 << i
            for j in comb:
                m |= 1 << j
            masks.append(m)
        allowed.append(np.array(masks, dtype=np.uint16))
    first = allowed[0]
    big = 10_000
    dp = np.where(first[:, None] == first[None, :], 0, big).astype(np.int16)  # dp[start][current]
    for i in range(1, k):
        cost = popcount(allowed[i - 1][:, None] ^ allowed[i][None, :])
        new = np.full((len(first), len(allowed[i])), big, dtype=np.int16)
        for s in range(0, len(first), 64):
            new[s:s + 64] = (dp[s:s + 64][:, :, None] + cost[None, :, :]).min(axis=1)
        dp = new
    close = popcount(allowed[k - 1][:, None] ^ first[None, :])
    return int((dp + close.T).min())


if __name__ == "__main__":
    kmax = int(sys.argv[1]) if len(sys.argv) > 1 else 12
    print("K  group  block  optimum  unlinked   (programs swapped per cycle; lower is cheaper)")
    for k in range(7, kmax + 1):
        print(f"{k:>2} {units(model.sets_group(k)):>6} {units(model.sets_block(k)):>6} {optimum(k):>8} {2 * k:>9}")
