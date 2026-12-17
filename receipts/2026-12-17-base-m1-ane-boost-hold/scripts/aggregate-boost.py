#!/usr/bin/env python3
"""Aggregate the boost_idle_ms sweep: per setting and gap length, over every burst of every run at that setting, the excess of
the first-50-ms window over the burst's own final quarter (tools/ane_gap_response.analyze), and the share of passes in that
window on the slow cluster (cluster_view). Medians with the min and max, and a count of bursts at 1000 whose excess is
below the median of the 100 bursts for the same gap.

  aggregate-boost.py <sweep dir> [<repo root>]     |     aggregate-boost.py --selftest
"""
import glob
import json
import os
import statistics as st
import sys


def load_tool(root):
    sys.path.insert(0, os.path.join(root, "tools"))
    import ane_gap_response as g
    return g


def aggregate(runs, g):
    """runs: [(setting, result dict)] -> {(setting, gap_s): {"excess": [...], "slow_share": [...]}} for the 0-50 ms window."""
    out = {}
    for setting, res in runs:
        pp = res["meta"]["calls_per_pass"]
        for b in res["bursts"]:
            a = g.analyze(b, pp)
            cell = out.setdefault((setting, a["gap_s"]), {"excess": [], "slow_share": []})
            cell["excess"].append(a["windows"][0]["excess_pct"])
            if res.get("clusters") and "pass_cpu" in b:
                cell["slow_share"].append(g.cluster_view(b, res["clusters"], pp)[0]["share"]["slow"])
    return out


def render(agg):
    lines = ["setting  gap_s  bursts  excess% in 0-50 ms: median  min  max   slow-cluster share of passes in 0-50 ms: median"]
    for (setting, gap), c in sorted(agg.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        ex = [x for x in c["excess"] if x is not None]
        ss = c["slow_share"]
        lines.append("%7s %6.2f %7d   %+6.1f %+6.1f %+6.1f   %s" % (
            setting, gap, len(ex), st.median(ex), min(ex), max(ex), "-" if not ss else "%3.0f%%" % (100 * st.median(ss))))
    return "\n".join(lines)


def selftest():
    class G:
        @staticmethod
        def analyze(b, pp):
            return {"gap_s": b["gap_s"], "windows": [{"excess_pct": b["x"]}]}

        @staticmethod
        def cluster_view(b, cl, pp):
            return [{"share": {"slow": b["s"]}}]

    runs = [(100, {"meta": {"calls_per_pass": 2}, "clusters": {"slow": [0]}, "bursts": [{"gap_s": 0.2, "x": 10.0, "s": 1.0, "pass_cpu": [0]}]}),
            (100, {"meta": {"calls_per_pass": 2}, "clusters": {"slow": [0]}, "bursts": [{"gap_s": 0.2, "x": 20.0, "s": 0.5, "pass_cpu": [0]}]}),
            (1000, {"meta": {"calls_per_pass": 2}, "clusters": {"slow": [0]}, "bursts": [{"gap_s": 0.2, "x": 1.0, "s": 0.0, "pass_cpu": [0]}]})]
    a = aggregate(runs, G)
    assert st.median(a[(100, 0.2)]["excess"]) == 15.0 and a[(1000, 0.2)]["excess"] == [1.0]
    assert st.median(a[(100, 0.2)]["slow_share"]) == 0.75
    print("selftest ok")


def main(argv):
    if argv == ["--selftest"]:
        selftest()
        return
    sweep = argv[0]
    root = argv[1] if len(argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")
    g = load_tool(root)
    runs = []
    for path in sorted(glob.glob(os.path.join(sweep, "[0-9][0-9]-*.json"))):
        setting = int(os.path.basename(path).split("-", 1)[1].split(".")[0])
        with open(path) as fh:
            runs.append((setting, json.load(fh)))
    print(render(aggregate(runs, g)))


if __name__ == "__main__":
    main(sys.argv[1:])
