#!/usr/bin/env python3
"""Replay libane's ane_resident_group link order and count the switches whose job buffer set changes.

Model of libane/ane.c. Every program owns 5 handles (4 tiles plus the bootstrap buffer). ane_resident_link(nn, peer) adds
all of the peer's handles or none of them (-ENOSPC when they do not fit the remaining capacity). ane_resident_group tries
i = 0.., j = 0.. (j != i) and keeps going after an ENOSPC, so each program ends up holding the lowest-index peers that fit.
A job names its program's OWN handles plus its resident handles, so the set of programs whose buffers a job names always
includes the program itself.

A switch between two jobs whose sets are equal costs the repeat floor; a switch between different sets pays the DART
remap. With round-robin over K programs the number of changing switches per cycle is the count printed below.

usage: link-order-sim.py [capacity in handles, default 25 = the nres the runs show]
"""
import sys

CAP = int(sys.argv[1]) if len(sys.argv) > 1 else 25
PER = 5


def job_sets(k):
    resident = [[] for _ in range(k)]
    for i in range(k):
        for j in range(k):
            if i != j and (len(resident[i]) + 1) * PER <= CAP:
                resident[i].append(j)
    return [frozenset([i, *resident[i]]) for i in range(k)], resident


for k in range(2, 9):
    sets, res = job_sets(k)
    changed = sum(sets[i] != sets[(i + 1) % k] for i in range(k))
    print(f"K={k} changing switches {changed}/{k}  residents per program {[len(r) for r in res]}")
    if k in (7, 8):
        for i in range(k):
            print(f"   program {i}: residents {res[i]} -> job names programs {sorted(sets[i])}")
