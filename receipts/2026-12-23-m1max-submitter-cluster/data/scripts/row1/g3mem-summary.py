#!/usr/bin/env python3
"""Summarise one g3mem-probe run directory: per arm, the encoder time and the p-state words seen inside and outside
the engine's execution windows (windows from the driver's ane_timeline, same clock as the sampler)."""
import collections
import pathlib
import statistics
import sys


def timeline(path):
    rows = []
    for line in path.read_text().splitlines():
        parts = line.split()
        if line.startswith("#") or len(parts) < 6:
            continue
        rows.append(tuple(int(v) for v in parts[:8]) + (0,) * (8 - len(parts[:8])))
    return rows


def main():
    out = pathlib.Path(sys.argv[1])
    print("arm\tload\trc\tcalls\tmedian_ms\tmin_ms\tmax_ms\taux\tsamples_in\twords_in(dcs,fabric,perf)\tsamples_out\twords_out")
    for line in (out / "results.tsv").read_text().splitlines():
        f = line.split("\t")
        key, load, rc = f[0], f[1], f[2]
        kv = dict(x.split("=", 1) for x in f[4:] if "=" in x)
        t0, t1 = int(kv["t0"]), int(kv["t1"])
        rows = [r for r in timeline(out / "logs" / f"{key}.timeline") if t0 <= r[1] <= t1 and r[5] == 0]
        rows.sort(key=lambda r: r[2])
        exec_ms = [(r[3] - r[2]) / 1e6 for r in rows]
        inside, outside = collections.Counter(), collections.Counter()
        for sample in (out / "logs" / f"{key}.ps").read_text().splitlines():
            parts = sample.split()
            if len(parts) < 4:
                continue
            t = int(parts[0])
            word = (parts[1], parts[2], parts[3])
            (inside if any(r[2] <= t <= r[3] for r in rows) else outside)[word] += 1
        fmt = lambda c: " ".join(f"{'/'.join(k)}x{v}" for k, v in c.most_common(6)) or "none"
        if exec_ms:
            stats = f"{statistics.median(exec_ms):.3f}\t{min(exec_ms):.3f}\t{max(exec_ms):.3f}"
        else:
            stats = "NA\tNA\tNA"
        aux = ",".join(str(a) for a in sorted({r[7] for r in rows})) or "NA"
        print(f"{key}\t{load}\t{rc}\t{len(rows)}\t{stats}\t{aux}\t{sum(inside.values())}\t{fmt(inside)}\t{sum(outside.values())}\t{fmt(outside)}")


if __name__ == "__main__":
    main()
