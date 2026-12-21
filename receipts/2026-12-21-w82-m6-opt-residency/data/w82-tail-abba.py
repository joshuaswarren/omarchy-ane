#!/usr/bin/env python3
"""Tail-reuse ABBA: 18 distinct-class programs, round1 = p0..p17,
round2 = p0..p15. LRU's resident set after round1 is p2..p17 - the
second round misses p0,p1 and evicts p16,p17 to reload them.
OPT prefrees p16,p17 after their last uses and keeps p0..p15."""
import json, statistics, sys, time
sys.path.insert(0, "/home/joshuawarren/w82-dual-cg/tools")
import ane_chain

def make_spec(policy):
    progs = json.load(open("/home/joshuawarren/w82-dual-cg/spec32.json"))["programs"][:18]
    programs = {}
    for i, p in enumerate(progs):
        rp = p["runProg"]
        programs["p%d" % i] = {
            "file": p["file"],
            # 16 legal windows: give p16,p17 the same classes as p0,p1
            # (twin-style) - the runner evicts the class sibling, and
            # a >16-window spec is itself illegal on this ABI
            "bufs": hex(0x30000000 + (i % 16) * 0x80000),
            "text": hex(rp["text"]), "text_const": hex(rp["text_const"]),
            "kern": hex(rp["kern"]), "kern_slot": rp["kern_slot"]}
    order = list(range(18)) + list(range(16))
    return {"engines": ["/dev/accel/accel0"], "programs": programs,
            "data": {}, "eviction": policy,
            "steps": [{"program": "p%d" % i, "outputs": {}} for i in order]}

def run_once(policy):
    runner = ane_chain.ChainRunner(make_spec(policy), ane_chain.open_resident)
    t0 = time.perf_counter()
    report = runner.run()
    return time.perf_counter() - t0, dict(runner.stats.get(0, {})), [r["digest"] for r in report]

out, digs = {}, {}
for policy in ("lru", "opt", "opt", "lru"):
    wall, stats, dig = run_once(policy)
    out.setdefault(policy, []).append(wall); digs[policy] = dig
    print("%s wall=%.2fs stats=%s" % (policy, wall, stats)); sys.stdout.flush()
print("digests match:", digs["lru"] == digs["opt"])
for k, v in out.items():
    print("%s: med %.3fs n=%d" % (k, statistics.median(v), len(v)))
