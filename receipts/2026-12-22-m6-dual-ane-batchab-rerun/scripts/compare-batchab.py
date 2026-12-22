#!/usr/bin/env python3
"""Compare two batched A/B summary TSVs, and summarise a per-arm TSV.

usage: compare-batchab.py EARLIER.tsv LATER.tsv [EARLIER_ARMS.tsv LATER_ARMS.tsv]

A rep is used only when both arms have a median, the ratio is present, rc is zero
and the kernel-log delta has no bad line. The bad-line and rc counters are summed
over every row, so an excluded rep is visible in the output.
"""
import csv
import statistics
import sys

INT_COLS = ("rep", "one_batch_us", "four_batch_us", "gpu_before", "gpu_after",
            "rc", "bad_lines", "fw_warn")
FLOAT_COLS = ("one_ratio", "ratio")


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
    """A rep with both arms measured, a ratio, a zero rc and a clean kernel-log delta."""
    return (row["one_batch_us"] is not None
            and row["four_batch_us"] is not None
            and row["ratio"] is not None
            and row["rc"] == 0
            and row["bad_lines"] == 0)


def summarize(rows):
    kept = [row for row in rows if usable(row)]
    if not kept:
        return {"reps": 0, "dropped": len(rows)}
    ratios = [row["ratio"] for row in kept]
    return {
        "reps": len(kept),
        "dropped": len(rows) - len(kept),
        "one_med": statistics.median(row["one_batch_us"] for row in kept),
        "four_med": statistics.median(row["four_batch_us"] for row in kept),
        "ratio_med": statistics.median(ratios),
        "ratio_min": min(ratios),
        "ratio_max": max(ratios),
        "ratio_span": round(max(ratios) - min(ratios), 6),
        "fw_sum": sum(row["fw_warn"] or 0 for row in rows),
        "bad_sum": sum(row["bad_lines"] or 0 for row in rows),
        "rc_sum": sum(row["rc"] or 0 for row in rows),
    }


def change(earlier, later):
    """Later against earlier, in percent, for each arm's median."""
    return {
        "ratio_old": earlier["ratio_med"],
        "ratio_new": later["ratio_med"],
        "one_pct": round(100.0 * (later["one_med"] / earlier["one_med"] - 1), 2),
        "four_pct": round(100.0 * (later["four_med"] / earlier["four_med"] - 1), 2),
    }


def arm_stats(path):
    """Per-arm median, min, max and max/min of the dual median."""
    per = {}
    with open(path, newline="") as handle:
        for raw in csv.DictReader(handle, delimiter="\t"):
            value = raw["dual_us"]
            if value in ("", "NA", None):
                continue
            per.setdefault(raw["arm"], []).append(int(value))
    return {arm: {"med": statistics.median(values), "min": min(values),
                  "max": max(values), "max_over_min": round(max(values) / min(values), 3)}
            for arm, values in per.items()}


def _print_summary(name, stats):
    print(f"--- {name} ---")
    if not stats.get("reps"):
        print("no usable reps")
        return
    print(f"reps={stats['reps']} dropped={stats['dropped']} rc_sum={stats['rc_sum']} "
          f"bad_sum={stats['bad_sum']} fw_sum={stats['fw_sum']}")
    print(f"one_med={stats['one_med']:.0f} four_med={stats['four_med']:.0f} "
          f"ratio_med={stats['ratio_med']:.3f} span={stats['ratio_span']:.3f} "
          f"[{stats['ratio_min']:.3f}..{stats['ratio_max']:.3f}]")


def _print_arms(name, stats):
    print(f"--- {name} arms ---")
    for arm in sorted(stats):
        s = stats[arm]
        print(f"{arm:>4} med={s['med']:.0f} min={s['min']} max={s['max']} "
              f"max/min={s['max_over_min']:.3f}")


def main(argv):
    if len(argv) not in (3, 5):
        print((__doc__ or "").strip())
        return 2
    earlier = summarize(load(argv[1]))
    later = summarize(load(argv[2]))
    _print_summary("earlier", earlier)
    _print_summary("later", later)
    if earlier.get("reps") and later.get("reps"):
        c = change(earlier, later)
        print("--- change (later vs earlier) ---")
        print(f"one arm {c['one_pct']:+.2f}%  four arm {c['four_pct']:+.2f}%  "
              f"ratio {c['ratio_old']:.3f} -> {c['ratio_new']:.3f}")
    if len(argv) == 5:
        _print_arms("earlier", arm_stats(argv[3]))
        _print_arms("later", arm_stats(argv[4]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
