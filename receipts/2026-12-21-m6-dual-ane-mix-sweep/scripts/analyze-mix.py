#!/usr/bin/env python3
"""Summarise a mix-controlled Dual-ANE batch-size sweep.

usage: analyze-mix.py SUMMARY.tsv

The sweep runs every spec once per rep, in an order rotated by one position per rep. Each level
covers the same 32 programs with the same program-to-engine mapping, so a level's dual medians
summed over its specs estimate the same 16 calls per engine and compare directly across levels.
A spec's own median says whether the programs differ; the position effect, each invocation divided
by its spec's median, says whether the order inside a rep matters instead.
"""
import csv
import statistics
import sys

INT_COLS = ("rep", "pos", "n", "dual_us", "single_us", "gpu_before", "gpu_after",
            "rc", "bad_lines", "fw_warn", "wedge_lines")
FLOAT_COLS = ("ratio",)
LEVELS = {4: "n4", 8: "n8", 16: "n16"}
EXPECTED = {"n4": 4, "n8": 2, "n16": 1}
CALLS_PER_LEVEL = 16


def load(path):
    """Read a tab-separated summary, coercing the numeric columns and leaving NA as None."""
    with open(path, newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter="\t"))
    out = []
    for row in rows:
        rec = dict(row)
        for col in INT_COLS:
            text = (rec.get(col) or "").strip()
            rec[col] = int(text) if text.lstrip("-").isdigit() else None
        for col in FLOAT_COLS:
            try:
                rec[col] = float(rec[col])
            except (TypeError, ValueError):
                rec[col] = None
        out.append(rec)
    return out


def usable(rows):
    """Invocations with a dual median, a zero rc and a clean, wedge-free kernel-log delta."""
    return [r for r in rows
            if r["dual_us"] is not None and r["rc"] == 0 and r["bad_lines"] == 0
            and r["wedge_lines"] == 0]


def level_sums(rows):
    """Per rep, each level's dual medians summed over its specs, for complete reps only."""
    acc = {}
    for rec in usable(rows):
        key = LEVELS.get(rec["n"])
        if key is None:
            continue
        levels = acc.setdefault(rec["rep"], {k: [0, 0] for k in EXPECTED})
        levels[key][0] += rec["dual_us"]
        levels[key][1] += 1
    return {rep: {k: v[k][0] for k in EXPECTED}
            for rep, v in acc.items()
            if all(v[k][1] == EXPECTED[k] for k in EXPECTED)}


def level_summary(rows):
    """Per level, the median over reps of that level's sum, and the per-call cost it implies."""
    sums = level_sums(rows)
    out = {}
    for key in EXPECTED:
        vals = [sums[rep][key] for rep in sorted(sums)]
        if vals:
            median = statistics.median(vals)
            out[key] = {"median": median, "min": min(vals), "max": max(vals),
                        "reps": len(vals), "per_call": median / float(CALLS_PER_LEVEL)}
    return out


def label_medians(rows):
    """Per spec, the median dual wall over its invocations."""
    by = {}
    for rec in usable(rows):
        by.setdefault(rec["label"], []).append(rec["dual_us"])
    return {k: statistics.median(v) for k, v in sorted(by.items())}


def position_effect(rows):
    """Per position in the rep, the median of an invocation divided by its spec's median."""
    meds = label_medians(rows)
    by = {}
    for rec in usable(rows):
        base = meds.get(rec["label"])
        if base:
            by.setdefault(rec["pos"], []).append(rec["dual_us"] / float(base))
    return {k: statistics.median(v) for k, v in sorted(by.items())}


def summarize(rows):
    """Everything the receipt quotes, from one summary file."""
    levels = level_summary(rows)
    ratios = {}
    if "n4" in levels and "n16" in levels:
        ratios["n16_over_n4"] = levels["n16"]["median"] / levels["n4"]["median"]
    if "n8" in levels and "n16" in levels:
        ratios["n16_over_n8"] = levels["n16"]["median"] / levels["n8"]["median"]
    return {"reps": len(level_sums(rows)), "failed": len(rows) - len(usable(rows)),
            "levels": levels, "ratios": ratios,
            "labels": label_medians(rows), "positions": position_effect(rows)}


def main(argv):
    if len(argv) != 2:
        print("usage: analyze-mix.py SUMMARY.tsv", file=sys.stderr)
        return 2
    summary = summarize(load(argv[1]))
    print("reps=%d failed=%d" % (summary["reps"], summary["failed"]))
    for key in ("n4", "n8", "n16"):
        level = summary["levels"].get(key)
        if level:
            print("level %s median_sum=%.0fus per_call=%.1fus min=%.0f max=%.0f reps=%d"
                  % (key, level["median"], level["per_call"], level["min"], level["max"],
                     level["reps"]))
    for name, value in sorted(summary["ratios"].items()):
        print("%s=%.3f" % (name, value))
    for label, value in summary["labels"].items():
        print("label %s median=%.0fus" % (label, value))
    for pos, value in summary["positions"].items():
        print("position %d normalised_median=%.3f" % (pos, value))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
