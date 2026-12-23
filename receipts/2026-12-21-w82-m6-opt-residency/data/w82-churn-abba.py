#!/usr/bin/env python3
"""Churn ABBA: 32 distinct-class programs on ONE engine - over the
16-resident cap. eviction=lru vs opt, interleaved A-B-B-A."""
import json, statistics, sys, time
sys.path.insert(0, "/home/joshuawarren/w82-dual-cg/tools")
import ane_chain

def make_spec(policy):
    progs = json.load(open("/home/joshuawarren/w82-dual-cg/spec32.json"))["programs"]
    programs = {}
    for i, p in enumerate(progs):
        rp = p["runProg"]
        programs["p%d" % i] = {
            "file": p["file"],
            # distinct bufs per program -> 32 distinct IOVA classes,
            # so only the slot cap (not class collision) drives evict
            "bufs": hex(0x30000000 + i * 0x80000),
            "text": hex(rp["text"]), "text_const": hex(rp["text_const"]),
            "kern": hex(rp["kern"]), "kern_slot": rp["kern_slot"]}
    return {"engines": ["/dev/accel/accel0"], "programs": programs,
            "data": {}, "eviction": policy,
            "steps": [{"program": "p%d" % i, "outputs": {}}
                      for i in range(len(progs))]}

def run_once(policy):
    spec = make_spec(policy)
    runner = ane_chain.ChainRunner(spec, ane_chain.open_resident)
    t0 = time.perf_counter()
    report = runner.run()
    wall = time.perf_counter() - t0
    return wall, dict(runner.stats.get(0, {})), [r["digest"] for r in report]

out = {}
digests = {}
for policy in ("lru", "opt", "opt", "lru"):
    wall, stats, dig = run_once(policy)
    out.setdefault(policy, []).append(wall)
    digests[policy] = dig
    print("%s wall=%.2fs stats=%s" % (policy, wall, stats))
    sys.stdout.flush()
print("digests match:", digests["lru"] == digests["opt"])
for k, v in out.items():
    print("%s: med %.3fs n=%d" % (k, statistics.median(v), len(v)))
