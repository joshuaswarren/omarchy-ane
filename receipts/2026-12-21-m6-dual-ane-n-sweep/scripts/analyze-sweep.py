#!/usr/bin/env python3
"""Summarize a Dual-ANE n-sweep summary.tsv.

Per programs-per-engine value this reports the median dual/single ratio, its spread, the median
wall times, the dual-arm overhead, and how many runs failed or produced a bad kernel line.
Overhead is 2/ratio - 1: 0 means the two engines scaled ideally (dual wall = half the single
wall), 1 means the dual arm bought nothing. It is a transform of the measured ratio and assumes
nothing about how many calls an arm makes.
"""
import csv
import statistics
import sys


def load(path):
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def summarize(rows):
    by_n = {}
    for row in rows:
        by_n.setdefault(int(row["n"]), []).append(row)
    points = []
    failed = bad = fw = 0
    for n in sorted(by_n):
        group = by_n[n]
        ratios = [v for v in (_num(r.get("ratio")) for r in group) if v is not None]
        duals = [v for v in (_num(r.get("dual_us")) for r in group) if v is not None]
        singles = [v for v in (_num(r.get("single_us")) for r in group) if v is not None]
        # a missing or non-numeric rc counts as a failure: the conservative reading
        fails = sum(1 for r in group if _num(r.get("rc")) != 0)
        bads = sum(1 for r in group if (_num(r.get("bad_lines")) or 0) > 0)
        warns = sum(int(_num(r.get("fw_warn")) or 0) for r in group)
        failed += fails
        bad += bads
        fw += warns
        median = statistics.median(ratios) if ratios else None
        points.append({
            "n": n,
            "runs": len(group),
            "measured": len(ratios),
            "failed": fails,
            "bad_line_runs": bads,
            "fw_warn": warns,
            "ratio_median": median,
            "ratio_min": min(ratios) if ratios else None,
            "ratio_max": max(ratios) if ratios else None,
            "dual_median_us": statistics.median(duals) if duals else None,
            "single_median_us": statistics.median(singles) if singles else None,
            "overhead": (2.0 / median - 1.0) if median else None,
        })
    measured = [p for p in points if p["ratio_median"] is not None]
    argmin = min(measured, key=lambda p: p["ratio_median"])["n"] if measured else None
    return {
        "points": points,
        "argmin_n": argmin,
        "runs": len(rows),
        "failed_runs": failed,
        "bad_line_runs": bad,
        "fw_warn_total": fw,
    }


def render(summary):
    lines = ["n\truns\tmeasured\tfailed\tbad\tfw_warn\tratio_med\tratio_min\tratio_max\tdual_us\tsingle_us\toverhead"]
    for p in summary["points"]:
        def fmt(v, spec="%.3f"):
            return "NA" if v is None else spec % v
        lines.append("\t".join([
            str(p["n"]), str(p["runs"]), str(p["measured"]), str(p["failed"]),
            str(p["bad_line_runs"]), str(p["fw_warn"]), fmt(p["ratio_median"]),
            fmt(p["ratio_min"]), fmt(p["ratio_max"]), fmt(p["dual_median_us"], "%.0f"),
            fmt(p["single_median_us"], "%.0f"), fmt(p["overhead"]),
        ]))
    lines.append(
        "runs=%d failed=%d bad_line_runs=%d fw_warn=%d argmin_n=%s"
        % (summary["runs"], summary["failed_runs"], summary["bad_line_runs"],
           summary["fw_warn_total"], summary["argmin_n"])
    )
    return "\n".join(lines)


def batch_summary(rows):
    """Summarize a batched A/B summary.tsv, one row per rep."""
    ones = [v for v in (_num(r.get("one_batch_us")) for r in rows) if v is not None]
    fours = [v for v in (_num(r.get("four_batch_us")) for r in rows) if v is not None]
    ratios = [v for v in (_num(r.get("ratio")) for r in rows) if v is not None]
    one_ratios = [v for v in (_num(r.get("one_ratio")) for r in rows) if v is not None]
    failed = sum(1 for r in rows if _num(r.get("rc")) != 0)
    bad = sum(1 for r in rows if (_num(r.get("bad_lines")) or 0) > 0)
    fw = sum(int(_num(r.get("fw_warn")) or 0) for r in rows)
    one_med = statistics.median(ones) if ones else None
    four_med = statistics.median(fours) if fours else None
    return {
        "runs": len(rows),
        "failed": failed,
        "bad_line_runs": bad,
        "fw_warn_total": fw,
        "one_median_us": one_med,
        "four_median_us": four_med,
        "ratio_of_medians": (one_med / four_med) if one_med and four_med else None,
        "ratio_median": statistics.median(ratios) if ratios else None,
        "ratio_min": min(ratios) if ratios else None,
        "ratio_max": max(ratios) if ratios else None,
        "one_ratio_min": min(one_ratios) if one_ratios else None,
        "one_ratio_max": max(one_ratios) if one_ratios else None,
        "faster_reps": sum(1 for v in ratios if v > 1.0),
    }


def render_batch(summary):
    def fmt(value, spec="%.3f"):
        return "NA" if value is None else spec % value

    return "\n".join([
        "runs=%d failed=%d bad_line_runs=%d fw_warn=%d"
        % (summary["runs"], summary["failed"], summary["bad_line_runs"], summary["fw_warn_total"]),
        "one_median_us=%s four_median_us=%s ratio_of_medians=%s"
        % (fmt(summary["one_median_us"], "%.0f"), fmt(summary["four_median_us"], "%.0f"),
           fmt(summary["ratio_of_medians"])),
        "ratio_median=%s ratio_min=%s ratio_max=%s faster_reps=%d"
        % (fmt(summary["ratio_median"]), fmt(summary["ratio_min"]), fmt(summary["ratio_max"]),
           summary["faster_reps"]),
        "one_ratio_min=%s one_ratio_max=%s"
        % (fmt(summary["one_ratio_min"]), fmt(summary["one_ratio_max"])),
    ])


def main(argv):
    args = argv[1:]
    batch = False
    if args and args[0] == "--batch":
        batch = True
        args = args[1:]
    if len(args) != 1:
        print("usage: analyze-sweep.py [--batch] SUMMARY.tsv", file=sys.stderr)
        return 2
    rows = load(args[0])
    print(render_batch(batch_summary(rows)) if batch else render(summarize(rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
