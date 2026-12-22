#!/usr/bin/env python3
"""Time-resolved view of one long ane_wavefront_bench run.

The bench appends one entry to ``dual_pairs`` per pair, in execution order,
and keeps both engines open for the whole loop. Cutting that list into
equal-count bins is therefore a time-ordered view of a run in which the
engines never cool between pairs.

usage: sustain-analyze.py RESULT.json [--samples samples.tsv] [--bins N]
                                     [--max-drift X]
``--max-drift`` makes the exit code 1 when the last bin's median dual wall
differs from the first bin's by more than X (a fraction).
"""
import argparse
import bisect
import json
import statistics
import sys
from pathlib import Path

SAMPLE_HEADER = "mono_s maxtemp_c eng0_busy_ns eng1_busy_ns gpu_busy_pct"


def _chunk(values, index, bins):
    lo = index * len(values) // bins
    hi = (index + 1) * len(values) // bins
    return values[lo:hi]


def _p90(values):
    ordered = sorted(values)
    return ordered[int(0.9 * (len(ordered) - 1))]


def summarize(result, bins=10):
    """Per-bin medians of the dual and single walls, and drift end vs start."""
    pairs = result["dual_pairs"]
    if len(pairs) < bins:
        raise ValueError(
            f"{len(pairs)} pairs is fewer than {bins} bins")
    dual = [p["dual_ns"] for p in pairs]
    single = [p["single_ns"] for p in pairs]
    rows = []
    for b in range(bins):
        d, s = _chunk(dual, b, bins), _chunk(single, b, bins)
        dmed, smed = statistics.median(d), statistics.median(s)
        rows.append({"bin": b, "pairs": len(d), "dual_med_ns": dmed,
                     "single_med_ns": smed, "ratio": smed / dmed,
                     "dual_p90_ns": _p90(d)})
    ratios = [r["ratio"] for r in rows]
    walls = [r["dual_med_ns"] for r in rows]
    return {
        "pairs": len(pairs), "bins": rows,
        # end state against start state: a slow middle is not drift
        "dual_drift": walls[-1] / walls[0] - 1.0,
        "single_drift": rows[-1]["single_med_ns"]
                        / rows[0]["single_med_ns"] - 1.0,
        "dual_spread": max(walls) / min(walls),
        "ratio_span": max(ratios) / min(ratios),
        "overall": {"dual_med_ns": statistics.median(dual),
                    "single_med_ns": statistics.median(single)},
    }


def read_samples(path):
    """Rows of uptime, maxtemp_mc, eng0_busy_ns, eng1_busy_ns, gpu_busy_pct."""
    with open(path) as fh:
        return [[float(x) for x in line.split()] for line in fh
                if len(line.split()) == 5 and not line.startswith("mono_s")]


def loop_start(rows):
    """Uptime at which engine 0 began the measured loop.

    The first sample that shows real engine-0 work sits part-way through its
    own interval. Stepping back by the work done in that interval, over the
    duty cycle of the interval after it, recovers the start to well inside one
    sample.
    """
    base = rows[0][2]
    k = next((i for i, r in enumerate(rows) if r[2] - base > 0.5e9), None)
    if k is None or k + 1 >= len(rows):
        raise ValueError("engine 0 shows no work after the first sample")
    duty = ((rows[k + 1][2] - rows[k][2])
            / ((rows[k + 1][0] - rows[k][0]) * 1e9))
    if duty <= 0:
        raise ValueError("engine 0 shows no duty cycle after the loop start")
    return rows[k][0] - (rows[k][2] - base) / 1e9 / duty


def temp_bands(result, samples, edges=(70, 75, 80, 85)):
    """Median walls of the pairs that fell in each temperature band.

    A pair happens at the loop start plus the walls of every pair before it.
    Its temperature is the sampled trace interpolated at that time.
    """
    rows = read_samples(samples)
    t0 = loop_start(rows)
    times = [r[0] for r in rows]
    placed, elapsed = [], 0.0
    for p in result["dual_pairs"]:
        t = t0 + elapsed
        j = min(max(bisect.bisect_right(times, t) - 1, 0), len(rows) - 2)
        a, b = rows[j], rows[j + 1]
        f = 0.0 if b[0] == a[0] else (t - a[0]) / (b[0] - a[0])
        placed.append(((a[1] + f * (b[1] - a[1])) / 1e3, p))
        elapsed += (p["dual_ns"] + p["single_ns"]) / 1e9
    bands = []
    for lo, hi in zip((0.0,) + tuple(edges), tuple(edges) + (float("inf"),)):
        sel = [p for temp, p in placed if lo <= temp < hi]
        bands.append({
            "lo_c": lo, "hi_c": hi, "pairs": len(sel),
            "single_med_ns": statistics.median([p["single_ns"] for p in sel])
                             if sel else None,
            "dual_med_ns": statistics.median([p["dual_ns"] for p in sel])
                           if sel else None})
    return bands


def sample_summary(path):
    """Peak temperature and the busy fraction each engine held over the run."""
    rows = read_samples(path)
    if len(rows) < 2:
        raise ValueError(f"need at least two samples in {path}")
    elapsed_ns = (rows[-1][0] - rows[0][0]) * 1e9
    if elapsed_ns <= 0:
        raise ValueError(f"samples in {path} span no time")
    # the sampler records the raw sysfs value, millidegrees Celsius
    return {"first_temp_c": rows[0][1] / 1e3,
            "peak_temp_c": max(r[1] for r in rows) / 1e3,
            "eng0_busy_frac": (rows[-1][2] - rows[0][2]) / elapsed_ns,
            "eng1_busy_frac": (rows[-1][3] - rows[0][3]) / elapsed_ns}


def report(result, samples, bins):
    s = summarize(result, bins)
    lines = ["bin pairs dual_med_us single_med_us ratio dual_p90_us"]
    for r in s["bins"]:
        lines.append(
            f"{r['bin']} {r['pairs']} {r['dual_med_ns'] / 1e3:.1f} "
            f"{r['single_med_ns'] / 1e3:.1f} {r['ratio']:.3f} "
            f"{r['dual_p90_ns'] / 1e3:.1f}")
    o = s["overall"]
    lines.append(
        f"pairs={s['pairs']} dual_drift={s['dual_drift']:+.4f} "
        f"single_drift={s['single_drift']:+.4f} "
        f"dual_spread={s['dual_spread']:.4f} "
        f"ratio_span={s['ratio_span']:.4f}")
    lines.append(
        f"overall dual_med_us={o['dual_med_ns'] / 1e3:.1f} "
        f"single_med_us={o['single_med_ns'] / 1e3:.1f} "
        f"ratio={o['single_med_ns'] / o['dual_med_ns']:.3f}")
    if samples:
        t = sample_summary(samples)
        lines.append(
            f"temp_first_c={t['first_temp_c']:.0f} "
            f"temp_peak_c={t['peak_temp_c']:.0f} "
            f"eng0_busy_frac={t['eng0_busy_frac']:.3f} "
            f"eng1_busy_frac={t['eng1_busy_frac']:.3f}")
        lines.append("temp_lo_c temp_hi_c pairs single_med_us dual_med_us")
        for b in temp_bands(result, samples):
            if not b["pairs"]:
                continue
            hi = b["hi_c"] if b["hi_c"] != float("inf") else -1
            lines.append(
                f"{b['lo_c']:.0f} {hi:.0f} {b['pairs']} "
                f"{b['single_med_ns'] / 1e3:.1f} {b['dual_med_ns'] / 1e3:.1f}")
    return "\n".join(lines), s


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Time-resolved view of one long ane_wavefront_bench run.")
    ap.add_argument("result", help="the bench's --json output")
    ap.add_argument("--samples", help="the probe's samples.tsv")
    ap.add_argument("--bins", type=int, default=10)
    ap.add_argument("--max-drift", type=float,
                    help="exit 1 when |dual_drift| exceeds this fraction")
    a = ap.parse_args(argv)
    text, s = report(json.loads(Path(a.result).read_text()),
                     a.samples, a.bins)
    print(text)
    if a.max_drift is not None and abs(s["dual_drift"]) > a.max_drift:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
