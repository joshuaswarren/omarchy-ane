#!/usr/bin/env python3
"""Self-test for tools/qwen_m2_conform.py — the M1-vs-device
conformance harness's pure side.

parse_list/fmt_map/parse_map, compare's metrics (rel_l2, max_abs,
exact, nonfinite), match_outputs' permutation pick, evaluate,
summarize's worst-ratio leader, decide's status strings, and
resolved_table's name mapping. Host-run.
"""
import importlib.util
import sys
import tempfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
spec = importlib.util.spec_from_file_location(
    "qc", HERE / "qwen_m2_conform.py")
qc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qc)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    # parse_list
    check("list", qc.parse_list("0-2,11") == [0, 1, 2, 11])
    check("list single", qc.parse_list("5") == [5])

    # fmt_map/parse_map round-trip
    m = {"a": "a", "b": "x", "c": "y"}
    text = qc.fmt_map(m)
    check("fmt", text == "b=x;c=y")
    check("fmt identity", qc.fmt_map({"a": "a"}) == "identity")
    check("parse", qc.parse_map(text) == {"b": "x", "c": "y"})
    check("parse identity", qc.parse_map("identity") == {})

    # compare
    dev = np.array([1.0, 2.0, 3.0], np.float16)
    ref = np.array([1.0, 2.0, 3.1], np.float16)
    m = qc.compare(dev, ref)
    ref64, dev64 = ref.astype(np.float64), dev.astype(np.float64)
    want = np.linalg.norm(dev64 - ref64) / np.linalg.norm(ref64)
    check("rel", abs(m["rel_l2"] - want) < 1e-12)
    check("max_abs", abs(m["max_abs"] - 0.1) < 1e-2)
    check("exact", abs(m["exact"] - 2 / 3) < 1e-6)
    check("nonfinite zero", m["nonfinite"] == 0)
    bad = np.array([np.inf, 1.0], np.float16)
    mb = qc.compare(bad, np.ones(2, np.float16))
    check("nonfinite", mb["nonfinite"] == 1 and mb["rel_l2"] == np.inf)
    mz = qc.compare(np.zeros(2, np.float16), np.zeros(2, np.float16))
    check("zero-norm", mz["rel_l2"] == 0.0)

    # passes
    check("passes", qc.passes({"nonfinite": 0, "rel_l2": 0.5}, 1.0))
    check("passes fail", not qc.passes(
        {"nonfinite": 0, "rel_l2": 2.0}, 1.0))
    check("passes nan", not qc.passes(
        {"nonfinite": 1, "rel_l2": 0.0}, 1.0))

    # match_outputs: group permutation picks smallest worst rel_l2
    d = {"m1": np.array([1.0], np.float16),
         "m2": np.array([9.0], np.float16),
         "o3": np.array([1.0], np.float16)}
    r = {"m1": np.array([1.0], np.float16),
         "m2": np.array([9.0], np.float16)}
    meta = {"m1": {"threshold": 1.0}, "m2": {"threshold": 1.0}}
    read, passing = qc.match_outputs(d, r, meta, [["m1", "m2"]])
    check("match picks best", read["m1"] == "m1" and
          read["m2"] == "m2")
    check("match outside", read["o3"] == "o3")
    check("passing count", passing == [1])
    # swapped refs -> the swap permutation wins
    rs = {"m1": np.array([9.0], np.float16),
          "m2": np.array([1.0], np.float16)}
    rd2, _ = qc.match_outputs(d, rs, meta, [["m1", "m2"]])
    check("match swap", rd2["m1"] == "m2" and rd2["m2"] == "m1")
    # ambiguous outputs (identical values both sides): both perms
    d2 = {"m1": np.ones(2, np.float16), "m2": np.ones(2, np.float16)}
    _, p2 = qc.match_outputs(d2, d2, meta, [["m1", "m2"]])
    check("ambiguous count", p2 == [2])
    # neither perm passes -> 0
    r2 = {"m1": np.array([5.0, 5.0], np.float16),
          "m2": np.array([7.0, 7.0], np.float16)}
    meta2 = {"m1": {"threshold": 0.01}, "m2": {"threshold": 0.01}}
    _, p3 = qc.match_outputs(d2, r2, meta2, [["m1", "m2"]])
    check("no-pass count", p3 == [0])

    # evaluate
    meta_e = {"m1": {"kind": "k", "lane": 0, "band": 1e-3,
                     "threshold": 1.0}}
    recs = qc.evaluate({"o1": np.ones(2, np.float16)}, r, meta_e,
                       {"o1": "m1"})
    check("eval one", len(recs) == 1)
    check("eval fields", recs[0]["m1_port"] == "m1" and
          recs[0]["pass"] and len(recs[0]["sha256"]) == 64)

    # summarize: worst_ratio leader
    recs2 = [
        {"port": "a", "m1_port": "a", "rel_l2": 0.1,
         "threshold": 1.0, "nonfinite": 0, "pass": True,
         "sha256": "0" * 64},
        {"port": "b", "m1_port": "b", "rel_l2": 0.4,
         "threshold": 0.5, "nonfinite": 0, "pass": True,
         "sha256": "1" * 64},
    ]
    s = qc.summarize(recs2)
    check("sum pass", s["pass"])
    check("sum worst", s["worst_port"] == "b" and
          abs(s["worst_ratio"] - 0.8) < 1e-9)
    check("sum sha", len(s["outputs_sha256"]) == 64)

    # decide
    trials = [
        ({"i1": "a", "i2": "b"},
         {"worst_ratio": 0.9, "pass": False, "read": "identity",
          "out_group_passing": "1"}),
        ({"i1": "b", "i2": "a"},
         {"worst_ratio": 0.2, "pass": True, "read": "x=y",
          "out_group_passing": "1"}),
    ]
    feed, rd, ins, outs = qc.decide([["i1", "i2"]], [True],
                                    [["m1"]], trials)
    check("decide feed", feed == {"i1": "b", "i2": "a"})
    check("decide read", rd == {"x": "y"})
    check("decide in", ins == ["decided"])
    check("decide out", outs == ["decided"])
    # identical inputs -> identical-inputs
    _, _, ins2, _ = qc.decide([["i1", "i2"]], [False], [["m1"]],
                              trials)
    check("identical-in", ins2 == ["identical-inputs"])
    # undecided out group
    trials_u = [({"i1": "a"}, {"worst_ratio": 0.1, "pass": True,
                              "read": "identity",
                              "out_group_passing": "2"})]
    _, _, _, outs3 = qc.decide([["i1"]], [True], [["m1"]], trials_u)
    check("out undecided", outs3 == ["undecided"])
    # no passing -> fail
    trials_f = [({"i1": "a"}, {"worst_ratio": 9.0, "pass": False,
                              "read": "identity",
                              "out_group_passing": "0"})]
    _, _, ins4, outs4 = qc.decide([["i1"]], [True], [["m1"]],
                                  trials_f)
    check("in fail", ins4 == ["fail"])
    check("out fail", outs4 == ["fail"])

    # resolved_table
    table = {"ports": [{"name": "p1"}, {"name": "p2"}],
             "dma_coverage": [{"port": "p1"}],
             "ambiguities": [{"x": 1}]}
    t = qc.resolved_table(table, {"p1": "real"}, ["note"])
    check("rt ports", t["ports"][0]["name"] == "real" and
          t["ports"][1]["name"] == "p2")
    check("rt dma", t["dma_coverage"][0]["port"] == "real")
    check("rt note", t["ambiguities"][0]["conform"] == "note")
    check("rt copies", table["ports"][0]["name"] == "p1")

    # zero reference with a nonzero device side reports inf, not 0
    mz2 = qc.compare(np.array([1.0]), np.array([0.0]))
    check("zero ref inf", mz2["rel_l2"] == np.inf)

    # fmt_map/parse_map round-trip
    mp = {"b": "x", "d": "y"}
    check("map round-trip", qc.parse_map(qc.fmt_map(mp)) == mp)

    # m1_io stages a dump file under its port name
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        np.array([1, 2], np.float16).tofile(d / "a.f16")
        io = qc.m1_io(d, {"inputs": [{"port": "x", "file": "a.f16"}]},
                      "inputs")
        check("m1_io", np.array_equal(io["x"][0], np.array([1, 2]))
              and io["x"][1]["port"] == "x")

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
