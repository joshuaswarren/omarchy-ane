#!/usr/bin/env python3
"""Summarize results.tsv of g3spin-run.sh and score it against the criteria registered before the run.

    analyze.py results.tsv

MLP rows: per arm, the leg medians of the pass wall time, their mean, range, the busy time per job and the gain
against poll_spin_us=0. Criterion 2: mean leg median at 256 at least 3 percent below 0, and the slowest 256 leg faster
than the fastest 0 leg. Default rule: the smallest swept value whose mean leg median is within 1 percent of the best.
Encoder rows: median per arm; criterion 3: 256 within 0.5 percent of 0. Digests: one value over every MLP leg and one
over every encoder run. Exit 1 when a criterion fails.
"""
import statistics
import sys
from collections import defaultdict


def field(parts, key):
    for part in parts:
        if part.startswith(key + "="):
            return part.split("=", 1)[1]
    raise KeyError(key)


def main(path):
    mlp = defaultdict(list)
    busy = defaultdict(list)
    enc = defaultdict(list)
    mlp_digests, enc_digests, failed = set(), set(), []
    for line in open(path):
        parts = line.rstrip("\n").split("\t")
        kind, phase, arm = parts[0], parts[1], parts[2]
        if kind == "chain":
            print("chain", phase, arm, parts[5], parts[6])
            continue
        if field(parts, "rc") != "0":
            failed.append(" ".join(parts[:4]))
            continue
        key = arm if phase == "B" else f"{phase}:{arm}"
        if kind == "mlp":
            mlp[key].append(float(field(parts, "wall_median_ms")))
            busy[key].append(float(field(parts, "busy_per_job_ms")))
            mlp_digests.add(parts[6])
        elif kind == "enc":
            enc[key].append(float(field(parts, "median_ms")))
            enc_digests.add(parts[6])
            print("enc", key, field(parts, "median_ms"), "ms", field(parts, "level"))

    ok = not failed
    for row in failed:
        print("FAILED LEG", row)
    base = statistics.mean(mlp["spin0"])
    print(f"\n{'arm':<16}{'legs':>5}{'mean of leg medians ms':>24}{'range ms':>18}{'busy/job us':>13}{'vs spin0':>10}")
    for key, vals in mlp.items():
        print(f"{key:<16}{len(vals):>5}{statistics.mean(vals):>24.4f}{min(vals):>9.4f}-{max(vals):<8.4f}"
              f"{1000 * statistics.mean(busy[key]):>13.1f}{100 * (statistics.mean(vals) / base - 1):>9.1f}%")

    sweep = {int(k[4:]): statistics.mean(v) for k, v in mlp.items() if k.startswith("spin")}
    best = min(sweep.values())
    default = min(v for v, m in sweep.items() if m <= best * 1.01)
    gain = 100 * (1 - sweep[256] / sweep[0])
    separated = max(mlp["spin256"]) < min(mlp["spin0"])
    print(f"\ncriterion 2: spin256 is {gain:.1f}% below spin0 (need >= 3), slowest 256 leg {max(mlp['spin256']):.4f} "
          f"vs fastest 0 leg {min(mlp['spin0']):.4f}: {'PASS' if gain >= 3 and separated else 'FAIL'}")
    ok &= gain >= 3 and separated
    print(f"default rule: smallest value within 1% of the best ({best:.4f} ms): poll_spin_us={default}")

    e0, e256 = statistics.mean(enc["spin0"]), statistics.mean(enc["spin256"])
    drift = 100 * (e256 / e0 - 1)
    print(f"criterion 3: encoder spin256 {e256:.3f} ms vs spin0 {e0:.3f} ms ({drift:+.3f}%, need within 0.5): "
          f"{'PASS' if abs(drift) <= 0.5 else 'FAIL'}")
    ok &= abs(drift) <= 0.5
    print(f"criterion 1: MLP digests {sorted(mlp_digests)}, encoder digests {sorted(enc_digests)}: "
          f"{'PASS' if len(mlp_digests) == 1 and len(enc_digests) == 1 else 'FAIL'}")
    ok &= len(mlp_digests) == 1 and len(enc_digests) == 1
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
