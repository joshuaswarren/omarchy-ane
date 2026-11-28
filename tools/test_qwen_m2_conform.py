#!/usr/bin/env python3
"""Self-test for tools/qwen_m2_conform.py pure functions.

parse_list, fmt_map/parse_map round-trip, m1_io staging, compare metrics
(rel_l2/max_abs/exact/nonfinite), passes, match_outputs permutation
assignment, evaluate records, summarize worst-ratio, decide binding
statuses, resolved_table rename. Host-run (numpy).
"""
import importlib.util
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("qwen_m2_conform", REPO / "tools/qwen_m2_conform.py")
cf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cf)

f16 = np.float16


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)
            print("FAIL", name)
        else:
            print("ok  ", name)

    check("parse_list ranges", cf.parse_list("0-2,11") == [0, 1, 2, 11])
    check("parse_list single", cf.parse_list("5") == [5])
    check("parse_list dup", cf.parse_list("1,1-2") == [1, 1, 2])

    m = {"a": "a", "b": "c", "d": "e"}
    check("fmt_map non-identity", cf.fmt_map(m) == "b=c;d=e")
    check("fmt_map identity", cf.fmt_map({"a": "a", "b": "b"}) == "identity")
    check("parse_map identity", cf.parse_map("identity") == {})
    check("map round-trip", cf.parse_map(cf.fmt_map(m)) == {"b": "c", "d": "e"})

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        np.array([1, 2], f16).tofile(d / "a.f16")
        io = cf.m1_io(d, {"inputs": [{"port": "x", "file": "a.f16"}]}, "inputs")
        check("m1_io", np.array_equal(io["x"][0], np.array([1, 2])) and io["x"][1]["port"] == "x")

    c = cf.compare(np.array([1.0, 2.0]), np.array([1.0, 2.0]))
    check("compare exact", c["rel_l2"] == 0.0 and c["exact"] == 1.0 and c["nonfinite"] == 0)
    c = cf.compare(np.array([1.0, 2.0]), np.array([1.0, 3.0]))
    check("compare rel", abs(c["rel_l2"] - 1.0 / np.linalg.norm([1, 3])) < 1e-12
          and c["max_abs"] == 1.0 and c["exact"] == 0.5)
    c = cf.compare(np.array([1.0, np.inf]), np.array([1.0, 2.0]))
    check("compare nonfinite", c["nonfinite"] == 1 and c["rel_l2"] == float("inf"))
    c = cf.compare(np.array([1.0]), np.array([0.0, 0.0]))
    check("compare zero ref", c["rel_l2"] == float("inf"))
    check("passes", cf.passes({"nonfinite": 0, "rel_l2": 0.01}, 0.02)
          and not cf.passes({"nonfinite": 0, "rel_l2": 0.03}, 0.02)
          and not cf.passes({"nonfinite": 1, "rel_l2": 0.0}, 0.02))

    # two outputs swapped: the permutation picks the best worst-case assignment
    dev = {"o1": np.array([1.0, 0.0]), "o2": np.array([0.0, 1.0])}
    ref = {"o1": np.array([0.0, 1.0]), "o2": np.array([1.0, 0.0])}
    meta = {"o1": {"threshold": 0.5}, "o2": {"threshold": 0.5}}
    read, passing = cf.match_outputs(dev, ref, meta, [["o1", "o2"]])
    check("match_outputs swap", read == {"o1": "o2", "o2": "o1"})
    check("match_outputs count", passing == [1])
    read2, passing2 = cf.match_outputs(dev, ref, meta, [])
    check("match_outputs identity", read2 == {"o1": "o1", "o2": "o2"} and passing2 == [])

    dev3 = {"p": np.array([1.0, 2.0], f16)}
    ref3 = {"q": np.array([1.0, 2.0], f16)}
    meta3 = {"q": {"kind": "data", "lane": "l0", "threshold": 0.5}}
    recs = cf.evaluate(dev3, ref3, meta3, {"p": "q"})
    check("evaluate record", recs[0]["port"] == "p" and recs[0]["m1_port"] == "q"
          and recs[0]["pass"] is True and len(recs[0]["sha256"]) == 64
          and recs[0]["kind"] == "data")

    s = cf.summarize(recs)
    check("summarize pass", s["pass"] is True and s["worst_port"] == "p"
          and s["worst_ratio"] == 0.0 and len(s["outputs_sha256"]) == 64)
    bad = [{"port": "a", "rel_l2": 0.1, "threshold": 0.2, "pass": True, "nonfinite": 0, "sha256": "x"},
           {"port": "b", "rel_l2": 0.9, "threshold": 0.3, "pass": False, "nonfinite": 1, "sha256": "y"}]
    s2 = cf.summarize(bad)
    check("summarize worst", s2["pass"] is False and s2["worst_port"] == "b"
          and s2["nonfinite"] == 1)

    # decide: feed chosen by lowest worst_ratio; group statuses
    feed0 = {"i1": 1, "i2": 2}
    feed1 = {"i1": 1, "i2": 9}
    trials = [(feed0, {"worst_ratio": 0.5, "pass": True, "read": "i1=i1;i2=i2", "out_group_passing": "1"}),
              (feed1, {"worst_ratio": 0.9, "pass": True, "read": "i1=i1;i2=j2", "out_group_passing": "1"})]
    feed, read, ins, outs = cf.decide([["i1", "i2"]], [True], [["o1"]], trials)
    check("decide best feed", feed is feed0)
    check("decide read map", read == {"i1": "i1", "i2": "i2"})
    check("decide statuses", ins == ["undecided"] and outs == ["decided"])
    # all passing feeds share the group values -> decided
    trials2 = [(feed0, {"worst_ratio": 0.5, "pass": True, "read": "a=a", "out_group_passing": "0"})]
    feed, _, ins2, outs2 = cf.decide([["i1", "i2"]], [True], [["o1"]], trials2)
    check("decide decided", ins2 == ["decided"] and outs2 == ["fail"])
    feed, _, ins3, outs3 = cf.decide([["i1", "i2"]], [False], [], trials2)
    check("decide identical-inputs", ins3 == ["identical-inputs"])
    feed, _, ins4, _ = cf.decide([["i1"]], [True], [],
                               [(feed0, {"worst_ratio": 1.0, "pass": False, "read": "a=a"})])
    check("decide fail", ins4 == ["fail"])

    table = {"ports": [{"name": "p0", "x": 1}, {"name": "p1", "x": 2}]}
    rt = cf.resolved_table(table, {"p0": "tensor_a"}, {})
    check("resolved_table", rt["ports"][0]["name"] == "tensor_a"
          and rt["ports"][1]["name"] == "p1" and table["ports"][0]["name"] == "p0")

    if fails:
        print(f"{len(fails)} FAILURES")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
