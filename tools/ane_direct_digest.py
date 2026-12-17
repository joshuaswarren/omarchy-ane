#!/usr/bin/env python3
"""Output digest of compiled programs through the direct libane backend, on fixed inputs, for bit-exact before/after checks.

  ANE_LIBANE=<libane.so> ane_direct_digest.py --anec a.anec [--anec b.anec ...] [--runs 3] [--seed 1]

Per program: a fixed finite fp16 input of the size the driver reports for input surface 0, `runs` executions, and the sha256 of the
output surface 0 after each. All runs must agree (else the program is refused as nondeterministic); one line per program:
    <last three path parts of the anec> <sha256>
Run it under each arm of an A/B (for example with and without ANE_PIN_FAST=1) and compare the lines.
"""
import argparse
import hashlib
import os
import sys

import numpy as np


class DigestError(Exception):
    pass


def fixed_input(nbytes, seed):
    """nbytes of finite fp16 values (standard normal, seeded), as a uint8 array; an odd size gets one pad byte."""
    n = (nbytes + 1) // 2
    raw = np.random.default_rng(seed).standard_normal(n).astype(np.float16).tobytes()
    return np.frombuffer(raw, dtype=np.uint8)[:nbytes].copy()


def program_digest(prog, in_bytes, out_bytes, runs, seed):
    seen = []
    for _ in range(runs):
        x = fixed_input(in_bytes, seed)
        y = np.zeros(out_bytes, dtype=np.uint8)
        prog.exec([x], [y])
        seen.append(hashlib.sha256(bytes(y)).hexdigest())
    if len(set(seen)) != 1:
        raise DigestError("output differs between runs of the same input: %s" % " ".join(s[:12] for s in seen))
    return seen[0]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--anec", action="append", required=True)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args(argv)
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "qwen4"))
    import ane_direct
    progs = [ane_direct.Prog(p) for p in a.anec]
    try:
        for path, p in zip(a.anec, progs):
            ins, outs = ane_direct._src_size(p.nn, 0), ane_direct._dst_size(p.nn, 0)
            print("/".join(path.split("/")[-3:]), program_digest(p, int(ins), int(outs), a.runs, a.seed), flush=True)
    finally:
        for p in reversed(progs):
            p.free()
    return 0


if __name__ == "__main__":
    sys.exit(main())
