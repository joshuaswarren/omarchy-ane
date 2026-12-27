#!/usr/bin/env python3
"""Batch-size telemetry for a Dual-ANE sweep: histograms and variance assertions.

usage: ane-batch-telemetry.py SUMMARY.tsv [--bucket US] [--max-level-spread X]
                                          [--max-spec-spread Y]

A sweep summary holds one row per invocation with that invocation's dual-wall median. Medians
alone hide the shape: two batch sizes can share a median while one of them has a slow tail. This
prints, per batch size, a histogram of the per-call cost so the levels can be compared on one
bucket grid, and the variance behind each level and each spec, then fails when a spread bound is
exceeded.

Rows are filtered through the analyzer's own usability rule, so a wedged or failed invocation is
never counted here either.
"""
import importlib.util
import math
import pathlib
import statistics
import sys

HERE = pathlib.Path(__file__).resolve().parent
USAGE = ("usage: ane-batch-telemetry.py SUMMARY.tsv [--bucket US] [--max-level-spread X]"
         " [--max-spec-spread Y]")


def _sibling(name):
    """Load a sibling script by file name, since the names carry hyphens."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), HERE / name)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load %s next to %s" % (name, __file__))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_an = _sibling("analyze-mix.py")


def _batch_size(rec):
    """The invocation's batch size, or a clear input error when it is missing or unusable."""
    n = rec["n"]
    if not isinstance(n, int) or n <= 0:
        raise ValueError("row rep=%r pos=%r label=%r has no usable batch size n=%r"
                         % (rec.get("rep"), rec.get("pos"), rec.get("label"), n))
    return n


def _value(rec, per_call):
    """The dual wall, or the per-call cost it implies for that invocation's batch size."""
    return rec["dual_us"] / float(_batch_size(rec)) if per_call else rec["dual_us"]


def histogram(values, bucket):
    """Bucket values into fixed-width bins, as (lo, hi, count), lowest bin first.

    A bin is [lo, hi). Only bins that hold a value are returned, so a gap between two clusters
    shows as the absence of a bin rather than as a zero row.
    """
    if not (bucket > 0):
        raise ValueError("bucket must be positive, got %r" % (bucket,))
    vals = [v for v in values if v is not None]
    if not vals:
        return []
    counts = {}
    for val in vals:
        low = (val // bucket) * bucket
        counts[low] = counts.get(low, 0) + 1
    return [(low, low + bucket, counts[low]) for low in sorted(counts)]


def variance_stats(values):
    """Count, median, min, max, spread, median absolute deviation and coefficient of variation.

    spread is max/min, the form the receipts quote. It is None when min is zero, and cv is None
    when the mean is zero, because neither ratio is defined there; an undefined spread is treated
    as a violation by assert_spread_within rather than as a pass.
    """
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return {}
    median = statistics.median(vals)
    low, high = vals[0], vals[-1]
    mean = statistics.fmean(vals)
    return {"count": len(vals), "median": median, "min": low, "max": high,
            "spread": (high / float(low)) if low > 0 else None,
            "mad": statistics.median([abs(v - median) for v in vals]),
            "cv": (statistics.pstdev(vals) / mean) if mean else None}


def batch_histogram(rows, bucket, per_call=True):
    """Per batch size, a histogram over the usable invocations. Keyed by n."""
    by = {}
    for rec in _an.usable(rows):
        by.setdefault(_batch_size(rec), []).append(_value(rec, per_call))
    return {n: {"bucket": bucket, "count": len(vals), "bins": histogram(vals, bucket)}
            for n, vals in sorted(by.items())}


def level_variance(rows, per_call=False):
    """Per batch size, the variance of the usable invocations. Keyed by n."""
    by = {}
    for rec in _an.usable(rows):
        by.setdefault(_batch_size(rec), []).append(_value(rec, per_call))
    return {n: variance_stats(vals) for n, vals in sorted(by.items())}


def spec_variance(rows):
    """Per spec label, the variance of the usable invocations' dual wall."""
    by = {}
    for rec in _an.usable(rows):
        by.setdefault(rec["label"], []).append(rec["dual_us"])
    return {label: variance_stats(vals) for label, vals in sorted(by.items())}


def assert_spread_within(stats_by_key, bound, what):
    """Raise AssertionError naming every key whose spread exceeds bound, or is undefined.

    An empty table violates too: a bound asked of zero usable observations cannot pass.
    """
    if not stats_by_key:
        raise AssertionError("spread bound %.3f has no usable %s observations" % (bound, what))
    offenders = []
    for key in sorted(stats_by_key, key=str):
        spread = stats_by_key[key].get("spread")
        if spread is None:
            offenders.append("%s %s spread=unbounded" % (what, key))
        elif spread > bound:
            offenders.append("%s %s spread=%.3f" % (what, key, spread))
    if offenders:
        raise AssertionError("spread bound %.3f exceeded: %s" % (bound, "; ".join(offenders)))


def _parse(argv):
    """Pull the summary path and the options out of argv without argparse's exit codes."""
    opts = {"bucket": 100.0, "max_level_spread": None, "max_spec_spread": None}
    path = None
    rest = list(argv[1:])
    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        if arg in ("--bucket", "--max-level-spread", "--max-spec-spread"):
            idx += 1
            if idx >= len(rest):
                raise ValueError("%s needs a value" % arg)
            try:
                value = float(rest[idx])
            except ValueError:
                raise ValueError("%s needs a number, got %r" % (arg, rest[idx])) from None
            if not math.isfinite(value) or value <= 0:
                raise ValueError("%s needs a positive finite number, got %r" % (arg, rest[idx]))
            if arg == "--bucket":
                opts["bucket"] = value
            elif arg == "--max-level-spread":
                opts["max_level_spread"] = value
            else:
                opts["max_spec_spread"] = value
        elif arg.startswith("--"):
            raise ValueError("unknown option %s" % arg)
        elif path is None:
            path = arg
        else:
            raise ValueError("unexpected argument %s" % arg)
        idx += 1
    return path, opts


def _spread_text(stats):
    spread = stats.get("spread")
    return "unbounded" if spread is None else "%.3f" % spread


def _cv_text(stats):
    cv = stats.get("cv")
    return "n/a" if cv is None else "%.4f" % cv


def main(argv):
    try:
        path, opts = _parse(argv)
    except ValueError as exc:
        print("%s (%s)" % (USAGE, exc), file=sys.stderr)
        return 2
    if path is None:
        print(USAGE, file=sys.stderr)
        return 2

    rows = _an.load(path)
    try:
        for rec in _an.usable(rows):
            _batch_size(rec)
    except ValueError as exc:
        print("%s: %s" % (path, exc), file=sys.stderr)
        return 2
    for n, hist in batch_histogram(rows, opts["bucket"], per_call=True).items():
        print("level %d per-call histogram count=%d bucket=%gus"
              % (n, hist["count"], hist["bucket"]))
        for low, high, count in hist["bins"]:
            print("  %9.1f-%9.1f us  %d" % (low, high, count))

    levels = level_variance(rows)
    for n, stats in levels.items():
        print("level %d count=%d median=%.1fus min=%.1f max=%.1f spread=%s mad=%.1f cv=%s"
              % (n, stats["count"], stats["median"], stats["min"], stats["max"],
                 _spread_text(stats), stats["mad"], _cv_text(stats)))

    specs = spec_variance(rows)
    for label, stats in specs.items():
        print("spec %s count=%d median=%.1fus min=%.1f max=%.1f spread=%s mad=%.1f cv=%s"
              % (label, stats["count"], stats["median"], stats["min"], stats["max"],
                 _spread_text(stats), stats["mad"], _cv_text(stats)))

    try:
        if opts["max_level_spread"] is not None:
            assert_spread_within(levels, opts["max_level_spread"], "level")
        if opts["max_spec_spread"] is not None:
            assert_spread_within(specs, opts["max_spec_spread"], "spec")
    except AssertionError as exc:
        print("bound violated: %s" % exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
