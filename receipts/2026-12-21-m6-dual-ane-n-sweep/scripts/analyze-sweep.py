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


def main(argv):
    if len(argv) != 2:
        print("usage: analyze-sweep.py SUMMARY.tsv", file=sys.stderr)
        return 2
    print(render(summarize(load(argv[1]))))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
