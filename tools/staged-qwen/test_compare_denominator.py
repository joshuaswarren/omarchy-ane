#!/usr/bin/env python3
"""Self-test for tools/staged-qwen/compare_denominator.py per_rep.

per_rep groups records by pass and returns the median of each pass's
metric in pass order. Host-run (stdlib + numpy).
"""
import importlib.util
import statistics
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "compare_denominator", REPO / "tools/staged-qwen/compare_denominator.py")
cd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cd)


def main():
    fails = []

    def check(name, got, want):
        if got != want:
            fails.append(f"{name}: got {got!r} want {want!r}")

    # median per pass, pass-ordered
    recs = [
        {"pass": 0, "prompt_idx": 0, "decode_tok_rate": 10.0},
        {"pass": 0, "prompt_idx": 1, "decode_tok_rate": 30.0},
        {"pass": 0, "prompt_idx": 2, "decode_tok_rate": 20.0},
        {"pass": 1, "prompt_idx": 0, "decode_tok_rate": 40.0},
        {"pass": 1, "prompt_idx": 1, "decode_tok_rate": 60.0},
    ]
    check("medians", cd.per_rep(recs, "decode_tok_rate"), [20.0, 50.0])

    # even count -> mean of the two middle values
    recs2 = [{"pass": 0, "prompt_idx": i, "m": v} for i, v in enumerate([1.0, 2.0, 3.0, 10.0])]
    check("even median", cd.per_rep(recs2, "m"), [2.5])

    # a pass missing entirely just drops out
    recs3 = [{"pass": 0, "prompt_idx": 0, "m": 1.0},
             {"pass": 2, "prompt_idx": 0, "m": 9.0}]
    check("sparse passes", cd.per_rep(recs3, "m"), [1.0, 9.0])

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
