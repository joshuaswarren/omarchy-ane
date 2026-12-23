#!/usr/bin/env python3
"""Summarise one g3mem-probe2 row directory.

MLP legs: the ring keeps 256 jobs, a leg runs 4,000, so the active interval of a leg is taken as the span that ends
at the last job's end and lasts the sum of the pass wall times. Encoder arm: windows are the ring's rows."""
import collections
import json
import pathlib
import statistics
import sys


def timeline(path):
    rows = []
    for line in path.read_text().splitlines():
        parts = line.split()
        if line.startswith("#") or len(parts) < 8:
            continue
        rows.append(tuple(int(v) for v in parts[:8]))
    return rows


def samples(path):
    out = []
    for line in path.read_text().splitlines():
        parts = line.split()
        if len(parts) >= 4:
            out.append((int(parts[0]), int(parts[1], 16), int(parts[2], 16), parts[3]))
    return out


def state(word):
    return (word >> 4) & 0xF


def hist(words):
    counts = collections.Counter(words)
    total = sum(counts.values()) or 1
    return " ".join(f"{k}:{100 * v / total:.1f}%" for k, v in sorted(counts.items())) or "none"


def main():
    out = pathlib.Path(sys.argv[1])
    print("key\tkind\trc\tdigest\tn\twall_median_ms\twall_p10\twall_p90\tdevice_median_ms\tbusy_per_job_us\tsamples_in\tfabric_actual_in\tdcs_actual_in\tbusy_bit_in\tfabric_actual_out")
    for line in (out / "results.tsv").read_text().splitlines():
        f = line.split("\t")
        key, kind, rc, digest = f[0], f[1], f[2], f[3]
        kv = dict(x.split("=", 1) for x in f[4:] if "=" in x)
        t0, t1 = int(kv["t0"]), int(kv["t1"])
        rows = sorted((r for r in timeline(out / "logs" / f"{key}.timeline") if t0 <= r[1] <= t1 and r[5] == 0), key=lambda r: r[2])
        S = samples(out / "logs" / f"{key}.ps")
        jobs, busy = int(kv["jobs"]), int(kv["busy_ns"])
        bpj = f"{busy / jobs / 1000:.2f}" if jobs else "NA"
        if kind == "mlp":
            stamps = json.loads((out / "logs" / f"{key}.json").read_text())["stamps"]
            walls = [s[0] for s in stamps[1:]]
            devs = [s[1] for s in stamps[1:]]
            end = rows[-1][3] if rows else t1
            begin = end - int(sum(walls) * 1e6)
            inside = [s for s in S if begin <= s[0] <= end]
            outside = [s for s in S if s[0] < begin - 50_000_000 or s[0] > end + 50_000_000]
            q = statistics.quantiles(walls, n=10) if len(walls) >= 10 else [min(walls), max(walls)]
            wall = f"{len(walls)}\t{statistics.median(walls):.3f}\t{q[0]:.3f}\t{q[-1]:.3f}\t{statistics.median(devs):.3f}"
        else:
            exec_ms = [(r[3] - r[2]) / 1e6 for r in rows]
            inside = [s for s in S if any(r[2] <= s[0] <= r[3] for r in rows)]
            outside = [s for s in S if not any(r[1] - 50_000_000 <= s[0] <= r[3] + 50_000_000 for r in rows)]
            if exec_ms:
                wall = f"{len(exec_ms)}\t{statistics.median(exec_ms):.3f}\t{min(exec_ms):.3f}\t{max(exec_ms):.3f}\t{statistics.median(exec_ms):.3f}"
            else:
                wall = "0\tNA\tNA\tNA\tNA"
        busy_bit = sum(1 for s in inside if s[2] >> 31)
        print(f"{key}\t{kind}\t{rc}\t{digest}\t{wall}\t{bpj}\t{len(inside)}\t{hist(state(s[2]) for s in inside)}\t{hist(state(s[1]) for s in inside)}\t{busy_bit}\t{hist(state(s[2]) for s in outside)}")


if __name__ == "__main__":
    main()
