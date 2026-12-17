#!/usr/bin/env python3
"""Count, for K programs on one fd run in round-robin, the switches whose job buffer set changes, for two link orders.

A job names its own program's buffers plus its linked peers' buffers, so a job's set is {itself} + its resident peers.
A switch between two jobs with equal sets costs the repeat floor; a switch between different sets pays the DART remap.

  g  ane_resident_group(): each program links the lowest-index peers that fit (libane/ane.c), keeping going after ENOSPC.
  b  block-pinned: programs 0..K-1 are cut into ceil(K/6) contiguous blocks of near-equal size
     (block of program i = i * nblocks // K), every program links every other program in its own block only.

Capacity: a peer costs 5 handles (4 tiles plus the bootstrap buffer) and the programs run here have about 25 resident
handles free, so a program holds 5 peers.

Predicted linked tax = floor + (changing switches / K) x (unlinked tax - floor), the formula the group-scaling receipt (#838)
used after the fact; here the counts are computed before any block run exists. usage: link-order-model.py [kmax]
"""
import sys

CAP = 25
PER = 5


def sets_group(k):
    res = [[] for _ in range(k)]
    for i in range(k):
        for j in range(k):
            if i != j and (len(res[i]) + 1) * PER <= CAP:
                res[i].append(j)
    return [frozenset([i, *res[i]]) for i in range(k)]


def sets_block(k):
    nb = (k + 5) // 6
    blk = [i * nb // k for i in range(k)]
    out = []
    for i in range(k):
        peers = [j for j in range(k) if j != i and blk[j] == blk[i]]
        assert len(peers) * PER <= CAP, (k, i, peers)
        out.append(frozenset([i, *peers]))
    return out


def changing(sets):
    k = len(sets)
    return sum(sets[i] != sets[(i + 1) % k] for i in range(k))


if __name__ == "__main__":
    KMAX = int(sys.argv[1]) if len(sys.argv) > 1 else 12
    print("K  group changing  block changing  block sets")
    for k in range(2, KMAX + 1):
        g, b = sets_group(k), sets_block(k)
        distinct = sorted({tuple(sorted(s)) for s in b})
        print(f"{k:>2} {changing(g):>8}/{k:<2}      {changing(b):>6}/{k:<2}       {len(distinct)} distinct: " + " ".join("{" + ",".join(map(str, d)) + "}" for d in distinct))
