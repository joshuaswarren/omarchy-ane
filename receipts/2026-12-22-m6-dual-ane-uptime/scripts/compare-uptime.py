#!/usr/bin/env python3
"""Compare two n-sweep summary TSVs from the same boot at different uptimes.

usage: compare-uptime.py EARLIER.tsv LATER.tsv

Prints per-n medians for each run and the relative change in the dual/single
ratio. A row is used only when it has a dual median, a zero rc and no bad
kernel-log line, which is the same rule the sweep's own summary relies on.
"""
import csv
import statistics
import sys

INT_COLS = ("n", "rep", "dual_us", "single_us", "gpu_before", "gpu_after",
            "rc", "bad_lines", "fw_warn")
FLOAT_COLS = ("ratio",)


def load(path):
    rows = []
    with open(path, newline="") as handle:
        for raw in csv.DictReader(handle, delimiter="\t"):
            row = {}
            for key, value in raw.items():
                if key in INT_COLS:
                    row[key] = int(value) if value not in ("", "NA", None) else None
                elif key in FLOAT_COLS:
                    row[key] = float(value) if value not in ("", "NA", None) else None
                else:
                    row[key] = value
            rows.append(row)
    return rows


def usable(row):
    """An invocation with a dual median, a zero rc and a clean kernel-log delta."""
    return (row["dual_us"] is not None and row["rc"] == 0 and row["bad_lines"] == 0)


def per_n(rows):
    stats = {}
    for n in sorted({row["n"] for row in rows if row["n"] is not None}):
        kept = [row for row in rows if row["n"] == n and usable(row)]
        if not kept:
            continue
        ratios = [row["ratio"] for row in kept if row["ratio"] is not None]
        stats[n] = {
            "reps": len(kept),
            "dual_med": statistics.median(row["dual_us"] for row in kept),
            "single_med": statistics.median(row["single_us"] for row in kept),
            "ratio_med": statistics.median(ratios),
            "ratio_min": min(ratios),
            "ratio_max": max(ratios),
            "fw_sum": sum(row["fw_warn"] or 0 for row in kept),
        }
    return stats


def compare(earlier, later):
    table = []
    for n in sorted(set(earlier) & set(later)):
        old = earlier[n]["ratio_med"]
        new = later[n]["ratio_med"]
        table.append({"n": n, "ratio_old": old, "ratio_new": new,
                      "delta_pct": 100.0 * (new - old) / old,
                      "fw_old": earlier[n]["fw_sum"], "fw_new": later[n]["fw_sum"]})
    return table


def main(argv):
    if len(argv) != 3:
        print((__doc__ or "").strip())
        return 2
    earlier = per_n(load(argv[1]))
    later = per_n(load(argv[2]))
    for name, stats in (("earlier", earlier), ("later", later)):
        print(f"--- {name} ---")
        print(f"{'n':>3} {'reps':>5} {'dual_med':>9} {'single_med':>11} "
              f"{'ratio_med':>10} {'min':>7} {'max':>7} {'fw_sum':>7}")
        for n, s in stats.items():
            print(f"{n:>3} {s['reps']:>5} {s['dual_med']:>9.1f} {s['single_med']:>11.1f} "
                  f"{s['ratio_med']:>10.3f} {s['ratio_min']:>7.3f} {s['ratio_max']:>7.3f} "
                  f"{s['fw_sum']:>7}")
    print("--- change in ratio median (later vs earlier) ---")
    print(f"{'n':>3} {'earlier':>9} {'later':>9} {'delta%':>8} {'fw_old':>7} {'fw_new':>7}")
    for entry in compare(earlier, later):
        print(f"{entry['n']:>3} {entry['ratio_old']:>9.3f} {entry['ratio_new']:>9.3f} "
              f"{entry['delta_pct']:>+8.2f} {entry['fw_old']:>7} {entry['fw_new']:>7}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
