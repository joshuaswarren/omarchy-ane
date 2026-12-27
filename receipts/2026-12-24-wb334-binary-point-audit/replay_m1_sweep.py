#!/usr/bin/env python3
"""Rebuild the random row of mil-hwx-compiler #124's M1 receipt and add its products in other ways. Needs numpy, no device.

The receipt gives the relative error of 256 sums at some B, and "158 overflow" at B = 31. Its script seeds the inputs, so a
model has to give those numbers. Order: which orders of the K products give 158. Rounding: which rules give the errors.
"""
import math
import random
import struct

import numpy as np

K = 256
MEASURED = {4: "0.529", 8: "2.87e-2", 12: "1.18e-3", 16: "2.22e-4", 20: "2.12e-4"}


def fp16(value):
    return struct.unpack("<e", struct.pack("<e", value))[0]


rng = random.Random(334)
x = np.array([fp16(rng.gauss(0, 1)) for _ in range(K)])
w = np.array([[fp16(rng.gauss(0, 1) / math.sqrt(K)) for _ in range(K)] for _ in range(K)])
products = x * w  # exact in fp64
exact = np.array([math.fsum(row) for row in products])
exponents = np.maximum(np.frexp(x)[1] - 1, -14) + np.maximum(np.frexp(w)[1] - 1, -14)  # of the two operands, added


def leaves(sums):
    return (sums >= 2.0 ** 31) | (sums < -2.0 ** 31)


def to_fp16(sums, ties_away):
    even = sums.astype(np.float16).astype(float)  # numpy gives a tie to the even neighbour
    other = 2 * sums - even  # as far away on the other side: an fp16 number only in a tie
    away = ties_away & (np.abs(other) > np.abs(even)) & (other.astype(np.float16) == other)
    return np.where(away, other, even)


def order():
    steps = np.rint(products * 2.0 ** 31)
    index = np.arange(K)
    print("outputs of 256 that overflow at B = 31; the M1 gave 158")
    for name, permutation in (("index order", index), ("reversed", index[::-1]), ("even, then odd", np.r_[0:K:2, 1:K:2]),
                              ("bit-reversed", np.array([int(f"{i:08b}"[::-1], 2) for i in index]))):
        print(f"  {name}: {leaves(np.cumsum(steps[:, permutation], 1)).any(1).sum()}")
    print(f"  only the final sum counts: {leaves(steps.sum(1)).sum()}")
    for size in (2, 4, 8, 16, 32, 64, 128):
        blocks = steps.reshape(K, K // size, size)
        runs = leaves(np.cumsum(blocks, 2)).any((1, 2)) | leaves(np.cumsum(blocks.sum(2), 1)).any(1)
        lanes = leaves(np.cumsum(blocks, 1)).any((1, 2)) | leaves(np.cumsum(blocks.sum(1), 1)).any(1)
        print(f"  groups of {size} added first: {runs.sum()}; {size} interleaved lanes: {lanes.sum()}")
    shuffle = np.random.default_rng(0)
    counts = [leaves(np.cumsum(steps[:, shuffle.permutation(K)], 1)).any(1).sum() for _ in range(500)]
    print(f"  500 random orders: {min(counts)} to {max(counts)}; {np.mean(np.equal(counts, 158)):.1%} give 158")


def rounding():
    def nearest(s):  # ties away from zero, as in tools/ane_accumulator.py
        return np.sign(s) * np.floor(np.abs(s) + 0.5)
    rules = {"nearest": lambda s, b: nearest(s), "truncated toward zero": lambda s, b: np.trunc(s), "floor": lambda s, b: np.floor(s),
             "lost below one step, else nearest": lambda s, b: np.where(np.abs(s) < 1, 0, nearest(s)),
             "lost when the operands' exponents add up to less than -B, else nearest":
                 lambda s, b: np.where(exponents + b < 0, 0, nearest(s))}
    print("relative error at B = " + ", ".join(map(str, MEASURED)))
    print("  M1: " + ", ".join(MEASURED.values()))
    for ties_away in (False, True):
        print(f"  the sum rounded to fp16 with ties {'away from zero' if ties_away else 'to even'}:")
        for name, rule in rules.items():
            errors = [np.linalg.norm(to_fp16(rule(products * 2.0 ** b, b).sum(1) / 2.0 ** b, ties_away) - exact) / np.linalg.norm(exact)
                      for b in MEASURED]
            print(f"    {name}: " + ", ".join(f"{error:.3g}" for error in errors))


if __name__ == "__main__":
    order()
    rounding()
