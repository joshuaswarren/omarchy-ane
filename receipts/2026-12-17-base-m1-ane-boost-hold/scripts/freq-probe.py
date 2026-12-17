#!/usr/bin/env python3
"""Sample every cpufreq policy's scaling_min_freq and scaling_cur_freq on a fixed interval, and say from the samples whether the
ANE module's boost (a minimum-frequency request at the cluster's top) was held.

  freq-probe.py sample <out.tsv> <stopfile> [interval_s] [tail_s]   run until <stopfile> exists, then tail_s more
  freq-probe.py analyze <out.tsv>                                   held share, holes inside the held span, hold tail
  freq-probe.py --selftest

A policy counts as held in a sample when scaling_min_freq equals cpuinfo_max_freq (the module's request raises the minimum to
the maximum; a governor at rest keeps it at the lowest). The hold tail is the time from the sample where the stop file was first
seen (the caller touches it the moment the last ANE call has returned) to the last held sample.
"""
import glob
import os
import sys
import time


def policies():
    return sorted(glob.glob("/sys/devices/system/cpu/cpufreq/policy*"))


def read(path):
    with open(path) as fh:
        return int(fh.read())


def sample(out, stopfile, interval=0.01, tail=2.5, pols=None):
    pols = pols or policies()
    stop_seen = None
    with open(out, "w") as fh:
        fh.write("t_ns\tstop\t" + "\t".join("%s_min\t%s_cur\t%s_max" % ((os.path.basename(p),) * 3) for p in pols) + "\n")
        while True:
            now = time.perf_counter_ns()
            if stop_seen is None and os.path.exists(stopfile):
                stop_seen = now
            row = [str(now), "1" if stop_seen is not None and now == stop_seen else "0"]
            for p in pols:
                row += [str(read(p + "/scaling_min_freq")), str(read(p + "/scaling_cur_freq")), str(read(p + "/cpuinfo_max_freq"))]
            fh.write("\t".join(row) + "\n")
            if stop_seen is not None and now - stop_seen > tail * 1e9:
                return
            time.sleep(interval)


def parse(path):
    with open(path) as fh:
        head = fh.readline().rstrip("\n").split("\t")
        rows = [dict(zip(head, line.rstrip("\n").split("\t"))) for line in fh]
    names = sorted({h.rsplit("_", 1)[0] for h in head if h.endswith("_min")})
    return names, rows


def analyze(names, rows):
    """Per policy: share of samples held before the stop, number of not-held samples between the first and last held sample
    (holes), and the hold tail in ms."""
    stop_i = next((i for i, r in enumerate(rows) if r["stop"] == "1"), len(rows))
    out = {}
    for n in names:
        held = [r[n + "_min"] == r[n + "_max"] for r in rows]
        idx = [i for i, h in enumerate(held) if h]
        if not idx:
            out[n] = {"held_share": 0.0, "holes": 0, "tail_ms": None, "samples": len(rows)}
            continue
        first, last = idx[0], idx[-1]
        holes = sum(1 for i in range(first, last + 1) if not held[i])
        t_stop = int(rows[stop_i]["t_ns"]) if stop_i < len(rows) else int(rows[-1]["t_ns"])
        out[n] = {"held_share": sum(held[:stop_i]) / max(stop_i, 1), "holes": holes,
                  "tail_ms": (int(rows[last]["t_ns"]) - t_stop) / 1e6, "samples": len(rows)}
    return out


def selftest():
    names = ["policy0"]
    head = ["t_ns", "stop", "policy0_min", "policy0_cur", "policy0_max"]
    mk = lambda t, stop, mn: dict(zip(head, [str(t * 10_000_000), stop, str(mn), "1", "9"]))  # noqa: E731
    rows = [mk(0, "0", 9), mk(1, "0", 9), mk(2, "0", 1), mk(3, "0", 9), mk(4, "1", 9), mk(5, "0", 9), mk(6, "0", 1), mk(7, "0", 1)]
    a = analyze(names, rows)["policy0"]
    assert a["holes"] == 1, a                       # the one low sample at t=2 inside the held span
    assert a["tail_ms"] == 10.0, a                  # last held sample is t=5, the stop was seen at t=4
    assert a["held_share"] == 3 / 4, a              # four samples before the stop, one low
    assert analyze(names, [mk(0, "0", 1), mk(1, "1", 1)])["policy0"]["tail_ms"] is None
    print("selftest ok")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "--selftest":
        selftest()
    elif cmd == "sample":
        sample(sys.argv[2], sys.argv[3], float(sys.argv[4]) if len(sys.argv) > 4 else 0.01, float(sys.argv[5]) if len(sys.argv) > 5 else 2.5)
    elif cmd == "analyze":
        names_, rows_ = parse(sys.argv[2])
        for n, a in analyze(names_, rows_).items():
            print("%s samples %d held-before-stop %.0f%% holes %d tail %s ms" % (
                n, a["samples"], 100 * a["held_share"], a["holes"], "-" if a["tail_ms"] is None else "%.0f" % a["tail_ms"]))
    else:
        sys.exit("usage: freq-probe.py sample|analyze|--selftest")
