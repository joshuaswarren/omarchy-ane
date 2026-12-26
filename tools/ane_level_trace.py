#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Does the per-call level of an ANE stream track any slow sensor?

On the M6 the per-call time of a plain-call stream sits near 355 us for seconds and near 285 us at other times (idle-gap
and companion receipts). This tool records every pass of one engine's stream for a few minutes, and a second process
reads every slow sensor once a second: all temperature inputs of the SMC hwmon device, its fan, both cpufreq policies,
the ANE runtime power-management state and ane_stats. The analysis splits the per-second median call time into two
levels, says whether the gap between them is device time or host time (the reply ns of each call is device time), and
asks whether any sensor tracks the level better than a circularly shifted copy of the level would.

Everything is read-only: sysfs reads and plain debugfs calls of the stream, no module parameter is written.

    ane_level_trace.py record  --spec spec32.json --n 8 --seconds 100 --out trace.json
    ane_level_trace.py sample  --out samples.jsonl --period 1 --stop-after 130
    ane_level_trace.py analyze --trace trace.json --samples samples.jsonl
    ane_level_trace.py --summarize result.json
"""

import argparse
import json
import math
import os
import signal
import sys
import time
from pathlib import Path


class LevelError(Exception):
    pass


def record(call_pass, seconds, max_calls, clock=time.time_ns):
    """Run back-to-back passes for `seconds`. Each pass is call_pass() -> [(wall_ns, device_ns, digest)] per call. Returns
    {"origin_ns", "calls_per_pass", "passes": [(start_ns, wall_ns, device_ns)], "truncated"}; the pass wall is the sum of its
    call walls. Raises LevelError if any pass returns different digests from the first."""
    passes, first, calls, truncated = [], None, 0, False
    origin = clock()
    k = None
    while clock() - origin < seconds * 1_000_000_000:
        if k is not None and calls + k > max_calls:
            truncated = True
            break
        t0 = clock()
        res = call_pass()
        k = len(res)
        dgs = tuple(d for _, _, d in res)
        if first is None:
            first = dgs
        elif dgs != first:
            raise LevelError("digest changed at pass %d: %s != %s" % (len(passes), dgs, first))
        calls += k
        passes.append((t0, sum(w for w, _, _ in res), sum(n for _, n, _ in res)))
    return {"origin_ns": origin, "calls_per_pass": k or 0, "passes": passes, "truncated": truncated}


def median(v):
    s = sorted(v)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def pass_windows(trace, win_s):
    """Per-window median call time (wall and device, us). The first window (warm-up) and the last (partial) are dropped."""
    if not math.isfinite(win_s) or win_s <= 0:
        raise LevelError("window must be positive finite seconds, got %r" % (win_s,))
    k, origin, win_ns = trace["calls_per_pass"], trace["origin_ns"], int(win_s * 1e9)
    if k <= 0:
        # record() with --seconds 0 writes a trace whose calls_per_pass is 0; dividing
        # by it would zero-crash analyze instead of naming the empty trace
        raise LevelError("trace has calls_per_pass %r: the stream recorded no calls" % (trace["calls_per_pass"],))
    if win_ns <= 0:
        raise LevelError("window must be positive seconds, got %r" % (win_s,))
    buckets = {}
    for i, (t0, wall, dev) in enumerate(trace["passes"]):
        for name, v in (("wall", wall), ("dev", dev)):
            # json.loads admits NaN/Infinity and a non-positive wall sends the
            # dev-share ratio to 0/0 or NaN: refuse the sample by name, like
            # the calls_per_pass guard above, instead of crashing analyze
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) \
                    or (name == "wall" and v <= 0) or v < 0:
                raise LevelError("trace pass %d: %s=%r is not a %s nanosecond count"
                                 % (i, name, v,
                                    "positive finite" if name == "wall" else "finite non-negative"))
        buckets.setdefault((t0 - origin) // win_ns, []).append((wall / k / 1000, dev / k / 1000))
    keys = sorted(buckets)
    out = []
    for i in keys[1:-1]:
        b = buckets[i]
        out.append({"i": i, "t0": origin / 1e9 + i * win_s, "n": len(b),
                    "wall_us": median([w for w, _ in b]), "dev_us": median([d for _, d in b])})
    return out


def two_levels(vals, min_gap=0.10):
    """1-D two-means split. split is None when the level gap is under min_gap of the median (one level)."""
    s = sorted(vals)
    best = None
    for j in range(1, len(s)):
        lo, hi = s[:j], s[j:]
        ml, mh = sum(lo) / len(lo), sum(hi) / len(hi)
        ss = sum((x - ml) ** 2 for x in lo) + sum((x - mh) ** 2 for x in hi)
        if best is None or ss < best[0]:
            best = (ss, j, ml, mh)
    if best is None:
        return {"split": None, "lo": None, "hi": None, "n_lo": 0, "n_hi": 0, "gap": 0.0}
    _, j, ml, mh = best
    med = median(vals)
    # a zero median (all-zero walls, or values symmetric about 0) makes the relative
    # gap undefined; with no measurable level there is nothing to split: one level
    gap = (mh - ml) / med if med else 0.0
    return {"split": (ml + mh) / 2 if gap >= min_gap else None, "lo": ml, "hi": mh, "n_lo": j, "n_hi": len(s) - j, "gap": gap}


def sensor_by_window(samples, edges):
    """Per sensor, the mean of its samples inside each window [edges[i], edges[i+1]); an empty window holds the sensor's latest
    earlier reading (the first reading if there is none)."""
    keys = sorted({k for s in samples for k in s if k != "t"})
    out = {}
    for key in keys:
        pts = sorted((s["t"], s[key]) for s in samples if key in s)
        col = []
        for i in range(len(edges) - 1):
            inside = [v for t, v in pts if edges[i] <= t < edges[i + 1]]
            before = [v for t, v in pts if t < edges[i]]
            col.append(sum(inside) / len(inside) if inside else (before[-1] if before else pts[0][1]))
        out[key] = col
    return out


def ranks(v):
    order = sorted(range(len(v)), key=lambda i: v[i])
    r = [0.0] * len(v)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
            j += 1
        for x in order[i:j + 1]:
            r[x] = (i + j) / 2
        i = j + 1
    return r


def centered(v):
    r = ranks(v)
    m = sum(r) / len(r)
    c = [x - m for x in r]
    return c, sum(x * x for x in c) ** 0.5


def circular_p(series, sensors, min_shift=5):
    """Spearman rho of each sensor with the series, and the permutation p of max |rho| over sensors against circular shifts of the
    series (shifts of min_shift or more windows either way). A circular shift keeps the series' autocorrelation, which an iid
    permutation would destroy. One step against one trend cannot be told from drift; the p cannot go below about 2/(shifts+1)."""
    n = len(series)
    cs, ns = centered(series)
    cols = {}
    for name, v in sensors.items():
        c, norm = centered(v)
        cols[name] = (c, norm)

    def rhos(shift):
        sh = cs[shift:] + cs[:shift]
        return {name: (sum(a * b for a, b in zip(sh, c)) / (ns * norm) if ns and norm else 0.0) for name, (c, norm) in cols.items()}

    obs = rhos(0)
    best = max(obs, key=lambda k: abs(obs[k])) if obs else None
    stat = abs(obs[best]) if best else 0.0
    shifts = list(range(min_shift, n - min_shift + 1))
    ge = sum(1 for s in shifts if max((abs(x) for x in rhos(s).values()), default=0.0) >= stat - 1e-12)
    return {"stat": stat, "best": best, "p": (1 + ge) / (1 + len(shifts)), "rho": obs, "n_shifts": len(shifts)}


def sample_once(hw, policies, engines, now=time.time):
    """One reading of every slow sensor, keyed by name, as floats (temperatures in degrees C)."""
    hw = Path(hw)
    s = {"t": now()}
    for f in sorted(hw.glob("temp*_input")):
        s[f.name[:-6]] = int(f.read_text()) / 1000.0
    fan = hw / "fan1_input"
    if fan.exists():
        s["fan"] = float(fan.read_text())
    for p in policies:
        s["freq_" + Path(p).name] = float((Path(p) / "scaling_cur_freq").read_text())
    for i, e in enumerate(engines):
        e = Path(e)
        s["pm%d_active" % i] = 1.0 if (e / "power" / "runtime_status").read_text().strip() == "active" else 0.0
        s["pm%d_suspended_ms" % i] = float((e / "power" / "runtime_suspended_time").read_text())
        for line in (e / "ane_stats").read_text().splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] in ("busy_ns", "jobs"):
                s["%s%d" % (parts[0], i)] = float(parts[1])
    return s


def sensor_labels(hw):
    return {f.name[:-6]: f.read_text().strip() for f in sorted(Path(hw).glob("temp*_label"))}


def analyze(trace, samples, win_s=1.0, min_shift=5):
    w = pass_windows(trace, win_s)
    wall = [x["wall_us"] for x in w]
    lv = two_levels(wall)
    if lv["split"] is not None:
        lo = [x for x in w if x["wall_us"] <= lv["split"]]
        hi = [x for x in w if x["wall_us"] > lv["split"]]
        lv["dev_gap_us"] = sum(x["dev_us"] for x in hi) / len(hi) - sum(x["dev_us"] for x in lo) / len(lo)
        lv["dev_share_lo"] = sum(x["dev_us"] / x["wall_us"] for x in lo) / len(lo)
        lv["dev_share_hi"] = sum(x["dev_us"] / x["wall_us"] for x in hi) / len(hi)
    res = {"win_s": win_s, "windows": len(w), "wall_us": {"p10": sorted(wall)[len(wall) // 10], "p50": median(wall),
           "p90": sorted(wall)[min(len(wall) - 1, len(wall) * 9 // 10)]} if wall else {}, "levels": lv,
           "calls": len(trace["passes"]) * trace["calls_per_pass"], "truncated": trace["truncated"], "series": wall}
    cand = {}
    if w and samples:
        edges = [x["t0"] for x in w] + [w[-1]["t0"] + win_s]
        cols = sensor_by_window(samples, edges)
        names = [k for k in cols if k.startswith(("temp", "fan", "freq_")) and None not in cols[k]]
        res["constant"] = sorted(k for k in names if len(set(cols[k])) == 1)
        cand = {k: cols[k] for k in names}
        pmk = [k for k in cols if k.startswith("pm") and None not in cols[k]]
        res["pm"] = {k: {"min": min(cols[k]), "max": max(cols[k])} for k in pmk}
    if cand and len(w) >= 4 * min_shift:
        t = circular_p(wall, cand, min_shift)
        top = sorted(t["rho"], key=lambda k: -abs(t["rho"][k]))[:5]
        res["sensors"] = {"best": t["best"], "stat": t["stat"], "p": t["p"], "n_shifts": t["n_shifts"], "n": len(cand),
                          "top": [(k, t["rho"][k]) for k in top]}
    return res


def summarize(r, labels=None):
    labels = labels or {}
    lv = r["levels"]
    out = ["windows %d of %g s, %d calls%s; per-call wall us p10 %.1f p50 %.1f p90 %.1f"
           % (r["windows"], r["win_s"], r["calls"], " (call cap hit)" if r["truncated"] else "",
              r["wall_us"].get("p10", 0), r["wall_us"].get("p50", 0), r["wall_us"].get("p90", 0))]
    if lv.get("split") is None:
        out.append("one level: the two-means gap is %.1f%% of the median (under 10%%)" % (100 * lv["gap"]))
    else:
        out.append("two levels: lo %.1f us in %d windows, hi %.1f us in %d windows, gap %.1f%%; device share lo %.3f hi %.3f; "
                   "device-time gap %.1f us of a %.1f us wall gap"
                   % (lv["lo"], lv["n_lo"], lv["hi"], lv["n_hi"], 100 * lv["gap"], lv["dev_share_lo"], lv["dev_share_hi"],
                      lv["dev_gap_us"], lv["hi"] - lv["lo"]))
    s = r.get("sensors")
    if s:
        out.append("sensor test: %d sensors, max |rho| %.3f at %s%s, circular-shift p %.3f over %d shifts"
                   % (s["n"], s["stat"], s["best"], " (%s)" % labels[s["best"]] if s["best"] in labels else "", s["p"], s["n_shifts"]))
        out.append("top: " + ", ".join("%s %+.3f" % (k, v) for k, v in s["top"]))
    if r.get("constant"):
        out.append("constant over the run: " + " ".join(r["constant"]))
    for k, v in sorted(r.get("pm", {}).items()):
        out.append("%s min %g max %g" % (k, v["min"], v["max"]))
    return "\n".join(out)


def sample_loop(out, period, stop_after, hw, policies, engines):
    stop = {"flag": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(flag=True))
    t_end = time.time() + stop_after
    with open(out, "w") as f:
        while not stop["flag"] and time.time() < t_end:
            t0 = time.time()
            f.write(json.dumps(sample_once(hw, policies, engines)) + "\n")
            f.flush()
            time.sleep(max(0.0, period - (time.time() - t0)))


def find_hwmon():
    for h in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
        if (h / "name").read_text().strip() == "macsmc_hwmon":
            return h
    raise LevelError("no macsmc_hwmon device")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", nargs="?", choices=("record", "sample", "analyze"))
    ap.add_argument("--spec")
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--seconds", type=float, default=100)
    ap.add_argument("--max-calls", type=int, default=300000)
    ap.add_argument("--main-cpu", type=int)
    ap.add_argument("--cpu", type=int, help="sample: pin the sampler to this CPU")
    ap.add_argument("--period", type=float, default=1.0)
    ap.add_argument("--stop-after", type=float, default=900)
    ap.add_argument("--win", type=float, default=1.0)
    ap.add_argument("--no-lock", action="store_true")
    ap.add_argument("--trace")
    ap.add_argument("--samples")
    ap.add_argument("--out")
    ap.add_argument("--summarize")
    args = ap.parse_args()
    if args.summarize:
        d = json.loads(Path(args.summarize).read_text())
        print(summarize(d, d.get("labels")))
        return
    if args.mode == "sample":
        if args.cpu is not None:
            os.sched_setaffinity(0, {args.cpu})
        hw = find_hwmon()
        policies = sorted(Path("/sys/devices/system/cpu/cpufreq").glob("policy*"))
        engines = [Path("/sys/devices/platform/soc/419600000.ane"), Path("/sys/devices/platform/soc/481600000.ane")]
        sample_loop(args.out, args.period, args.stop_after, hw, policies, engines)
        return
    if args.mode == "analyze":
        trace = json.loads(Path(args.trace).read_text())
        samples = [json.loads(x) for x in Path(args.samples).read_text().splitlines() if x] if args.samples else []
        try:
            r = analyze(trace, samples, args.win)
        except LevelError as exc:
            print(f"ane_level_trace: {exc}", file=sys.stderr)
            return 2
        try:
            r["labels"] = sensor_labels(find_hwmon())
        except (LevelError, OSError):
            r["labels"] = {}
        if args.out:
            Path(args.out).write_text(json.dumps(r))
        print(summarize(r, r["labels"]))
        return
    if args.mode != "record":
        ap.error("a mode is required")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ane_companion_ab as ca
    import ane_gap_response as gap
    lock = gap.take_lock(args.no_lock)
    stream, _, _, close, _ = ca.resident_two(args.spec, args.n, Path(__file__).resolve().parent)
    try:
        with gap.pinned(args.main_cpu):
            trace = record(stream, args.seconds, args.max_calls)
    finally:
        close()
        if lock is not None:
            lock.close()
    trace["meta"] = {"n": args.n, "main_cpu": args.main_cpu, "seconds": args.seconds, "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    if args.out:
        Path(args.out).write_text(json.dumps(trace))
    try:
        r = analyze(trace, [], args.win)
    except LevelError as exc:
        print(f"ane_level_trace: {exc}", file=sys.stderr)
        return 2
    print(summarize(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
