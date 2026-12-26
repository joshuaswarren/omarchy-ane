#!/usr/bin/env python3
"""Compare the production prefill partition planner with a baseline source file."""

import argparse
import json
import platform
import runpy
from statistics import median
from time import perf_counter_ns

from session_prefill import ENVELOPE_ROWS, envelope_partition


def compare(base, rows, fams):
    arms = (base, envelope_partition)
    plan = base(rows, fams)
    assert envelope_partition(rows, fams) == plan, (rows, fams)
    legs = []
    for _ in range(9):
        for arm in (0, 1, 1, 0):
            start = perf_counter_ns()
            for _ in range(8):
                arms[arm](rows, fams)
            legs.append((perf_counter_ns() - start) / 8_000)
    a = median(legs[0::4] + legs[3::4])
    b = median(legs[1::4] + legs[2::4])
    wins = sum(legs[i] + legs[i + 3] > legs[i + 1] + legs[i + 2]
               for i in range(0, len(legs), 4))
    return dict(rows=rows, families=fams, plan=plan, a_us=a, b_us=b,
                speedup=a / b, rounds_won=wins, legs_us=legs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", help="path to baseline session_prefill.py")
    args = parser.parse_args()
    base = runpy.run_path(args.baseline)["envelope_partition"]
    full = sorted(ENVELOPE_ROWS)
    lean = [32, 64, 128, 256]
    family_sets = [full, lean, [], [64], [96, 144], [35, 49, 77], [31, 32]]
    probes = [*range(1, 321), 511, 512, 513, 2047, 2048, 2049, 4096]
    for fams in family_sets:
        for rows in probes:
            assert envelope_partition(rows, fams) == base(rows, fams), (rows, fams)
    cases = [compare(base, rows, full) for rows in (128, 257, 512, 2048, 2049)]
    cases.append(compare(base, 513, lean))
    print(json.dumps(dict(python=platform.python_version(), order="ABBA",
                          parity_cases=len(family_sets) * len(probes),
                          rounds=9, calls_per_leg=8, cases=cases), indent=2))


if __name__ == "__main__":
    main()
