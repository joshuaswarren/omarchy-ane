#!/usr/bin/env python3
"""Recompute the receipt's numbers from the summaries the runs left behind.

usage: compare-runlength-diversity.py PAIRS_SUMMARY.tsv DIVERSITY_SUMMARY.tsv
                                 [CONTROL_SUMMARY.tsv SUSTAINED_RESULT.json]

The two optional inputs add a levels table: the same 6-pair burst hours apart,
a 300-pair run, and one long run, on one consistent ratio.

A row counts only when its bench exit code is 0 and its kernel-log delta added
no bad line. A wedged engine fails the bench, so it arrives as a nonzero exit
code. Exits nonzero when any row is unusable, so a receipt built on a failed
run cannot pass silently.
"""
import csv
import json
import statistics
import sys


def load_rows(path):
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def usable(row):
    try:
        return int(row["rc"]) == 0 and int(row["bad_lines"]) == 0
    except (KeyError, TypeError, ValueError):
        return False


def unusable_count(rows):
    return sum(0 if usable(r) else 1 for r in rows)


def _f(row, key):
    return float(row[key])


def pairs_stats(rows):
    """Per pair count: reps, dual and single medians, ratio median and spread."""
    out = {}
    for r in rows:
        if not usable(r):
            continue
        out.setdefault(int(r["pairs"]), []).append(r)
    stats = {}
    for pairs, group in out.items():
        dual = [_f(x, "dual_us") for x in group]
        single = [_f(x, "single_us") for x in group]
        ratio = [_f(x, "ratio") for x in group]
        stats[pairs] = {
            "reps": len(group),
            "dual_med": statistics.median(dual),
            "single_med": statistics.median(single),
            "ratio_med": statistics.median(ratio),
            "ratio_min": min(ratio),
            "ratio_max": max(ratio),
            "spread": max(ratio) / min(ratio),
        }
    return stats


def ratio_median_span(stats):
    """max/min of the per-pair-count ratio medians."""
    meds = [s["ratio_med"] for s in stats.values()]
    return max(meds) / min(meds)


def diversity_stats(rows):
    """Per arm: reps, dual median, dual spread and ratio median."""
    out = {}
    for r in rows:
        if not usable(r):
            continue
        out.setdefault(r["arm"], []).append(r)
    stats = {}
    for arm, group in out.items():
        dual = [_f(x, "dual_us") for x in group]
        ratio = [_f(x, "ratio") for x in group]
        stats[arm] = {
            "reps": len(group),
            "dual_med": statistics.median(dual),
            "single_med": statistics.median([_f(x, "single_us") for x in group]),
            "dual_min": min(dual),
            "dual_max": max(dual),
            "spread": max(dual) / min(dual),
            "ratio_med": statistics.median(ratio),
        }
    return stats


def diversity_compare(stats):
    """identical dual median over disjoint dual median, and the percentage difference."""
    ident = stats["identical"]["dual_med"]
    disj = stats["disjoint"]["dual_med"]
    return {
        "identical_over_disjoint": ident / disj,
        "pct": (ident / disj - 1) * 100,
    }


def sustained_overall(path):
    """Medians of one long run, from the bench's --json output, in microseconds."""
    with open(path) as fh:
        pairs = json.load(fh)["dual_pairs"]
    return {"reps": 1,
            "dual_med": statistics.median([p["dual_ns"] for p in pairs]) / 1e3,
            "single_med": statistics.median([p["single_ns"] for p in pairs]) / 1e3}


def levels(measurements):
    """(label, runs, dual median, single median, single over dual) per measurement.

    Every ratio here is the single median over the dual median, for bursts and
    for the long run alike, so the table does not mix two statistics.
    """
    return [(label, s["reps"], s["dual_med"], s["single_med"],
             s["single_med"] / s["dual_med"]) for label, s in measurements]


def single_move(table):
    """Largest rise and largest fall of the single median against the first row."""
    base = table[0][3]
    moves = [row[3] / base for row in table[1:]]
    return max(moves), min(moves)


def main(argv):
    if len(argv) not in (3, 5):
        print(__doc__)
        return 2
    pairs_rows = load_rows(argv[1])
    bad = unusable_count(pairs_rows)
    if bad:
        print("unusable rows in %s: %d" % (argv[1], bad))
        return 1
    ps = pairs_stats(pairs_rows)
    print("run length (n=16 programs per engine, ratio = single/dual):")
    print("  pairs reps dual_med single_med ratio_med ratio_min ratio_max spread")
    for p in sorted(ps):
        s = ps[p]
        print("  %5d %4d %8.0f %10.0f %9.3f %9.3f %9.3f %6.3f"
              % (p, s["reps"], s["dual_med"], s["single_med"], s["ratio_med"],
                 s["ratio_min"], s["ratio_max"], s["spread"]))
    print("  ratio-median span across pair counts: %.3f" % ratio_median_span(ps))

    div_rows = load_rows(argv[2])
    bad = unusable_count(div_rows)
    if bad:
        print("unusable rows in %s: %d" % (argv[2], bad))
        return 1
    ds = diversity_stats(div_rows)
    print("program diversity (both arms n=16, 6 pairs):")
    print("  arm       reps dual_med dual_min dual_max spread ratio_med")
    for arm in sorted(ds):
        s = ds[arm]
        print("  %-9s %4d %8.0f %8.0f %8.0f %6.3f %9.3f"
              % (arm, s["reps"], s["dual_med"], s["dual_min"], s["dual_max"],
                 s["spread"], s["ratio_med"]))
    cmp_ = diversity_compare(ds)
    print("  identical/disjoint dual median: %.4f (%+.2f%%)"
          % (cmp_["identical_over_disjoint"], cmp_["pct"]))
    if len(argv) == 5:
        control = load_rows(argv[3])
        bad = unusable_count(control)
        if bad:
            print("unusable rows in %s: %d" % (argv[3], bad))
            return 1
        cs = pairs_stats(control)
        # in time order: the sweep, the A/B's disjoint arm, the long run, the control
        table = levels([
            ("15:13 UTC sweep, 4 pairs", ps[4]),
            ("15:13 UTC sweep, 8 pairs", ps[8]),
            ("20:26 UTC A/B, 6 pairs", ds["disjoint"]),
            ("21:17 UTC sustained, 7200 pairs", sustained_overall(argv[4])),
            ("21:27 UTC control, 6 pairs", cs[6]),
            ("21:27 UTC control, 300 pairs", cs[300])])
        print("levels (ratio is single median over dual median in every row):")
        print("  measurement                   runs dual_med single_med ratio")
        for label, runs, dual, single, ratio in table:
            print("  %-29s %4d %8.0f %10.0f %6.3f" % (label, runs, dual, single, ratio))
        up, down = single_move(table)
        print("  single median against the first row: up to %+.1f%%, down to %+.1f%%"
              % ((up - 1) * 100, (down - 1) * 100))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
