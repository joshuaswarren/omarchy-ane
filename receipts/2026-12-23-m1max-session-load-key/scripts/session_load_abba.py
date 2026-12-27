#!/usr/bin/env python3
"""ane-session program load: two binaries, one consumer plan, ABBA.

session_load_abba.py TREE BASE_BIN NEW_BIN PACK_BASE X_NPY OUT.json
                     [--blocks 1,2,8] [--cycles 6] [--rounds 20]

TREE supplies tools/qwen4/session_mlp.py, whose load plan, links and CHAIN
payload both arms use unchanged. Only the session binary differs. A leg is one
fresh session: LOCK, every LOADIDX, every LINK, one CHAIN, then CHAINR rounds.
The legs run A B B A, repeated. One untimed leg per arm goes first so that both
arms read the packs from a warm page cache.

Every round's reply is hashed. The run aborts if any digest differs from the
first leg's, or if the output is all zero. The count of non-finite lanes is
recorded: eight chained blocks have no norm between them and overflow fp16.
"""
import hashlib
import json
import os
import statistics
import sys
import time

import numpy as np

STATS = "/sys/devices/platform/soc/285c04000.ane/ane_stats"


def stats():
    d = dict(line.split() for line in open(STATS))
    return int(d["jobs"]), int(d["busy_ns"])


def leg(sm, binary, base, x, blocks, rounds):
    loads, links, calls = sm.build_plan(sm.load_manifests(base), True, blocks)
    names = [c[0] for c in calls]
    n_out = sum(b for _n, _w, wo in calls for _p, b in wo)
    parts = []
    for _name, wire_ins, _wo in calls:
        for _k, src, _sp, inp in wire_ins:
            assert src is None
            sl = inp.get("slice") or {}
            off = sl.get("elementOffset", 0)
            parts.append(sm.pack(x[off:off + sl.get("elementCount", 512)]))
    payload = b"".join(parts)

    t_spawn = time.perf_counter()
    sess = sm.Session(binary)
    try:
        sess.lock()
        t0 = time.perf_counter()
        for name, f, ins, outs in loads:
            r = sess.cmd(f"LOADIDX {name} {f} {ins} {outs}")
            assert r.startswith("OK LOADIDX"), r
        t1 = time.perf_counter()
        for cons, k, src, dirn, spos in links:
            r = sess.cmd(f"LINK {cons} {k} {src} {dirn} {spos}")
            assert r.startswith("OK LINK"), r
        t2 = time.perf_counter()
        eu, out = sess.chain(names, payload, n_out)
        t3 = time.perf_counter()
        digests = {hashlib.sha256(out).hexdigest()}
        a = np.frombuffer(out, dtype="<f2")
        assert a.any(), "output is all zero"
        walls, execs = [], []
        j0, b0 = stats()
        for _ in range(rounds):
            t = time.perf_counter()
            eu, out = sess.chainr(names, n_out)
            walls.append((time.perf_counter() - t) * 1e3)
            execs.append(eu / 1e3)
            digests.add(hashlib.sha256(out).hexdigest())
        j1, b1 = stats()
    finally:
        sess.quit()
    assert len(digests) == 1, "a round changed the output"
    return {"open_ms": (t1 - t0) * 1e3, "link_ms": (t2 - t1) * 1e3,
            "first_chain_ms": (t3 - t2) * 1e3,
            "first_output_ms": (t3 - t0) * 1e3,
            "spawn_to_lock_ms": (t0 - t_spawn) * 1e3,
            "round_wall_ms": statistics.median(walls),
            "round_exec_ms": statistics.median(execs),
            "jobs_per_round": (j1 - j0) / rounds,
            "busy_us_per_job": (b1 - b0) / 1e3 / max(j1 - j0, 1),
            "loads": len(loads), "links": len(links), "calls": len(names),
            "nonfinite": int((~np.isfinite(a)).sum()), "nonzero": int((a != 0).sum()),
            "digest": digests.pop(), "load1": os.getloadavg()[0]}


def main():
    tree, bin_a, bin_b, base, x_npy, out = sys.argv[1:7]
    opt = dict(zip(sys.argv[7::2], sys.argv[8::2]))
    blocks = [int(b) for b in opt.get("--blocks", "1,2,8").split(",")]
    cycles, rounds = int(opt.get("--cycles", 6)), int(opt.get("--rounds", 20))
    sys.path.insert(0, os.path.join(tree, "tools", "qwen4"))
    import session_mlp as sm
    x = np.load(x_npy).astype(np.float16)
    bins = {"A": bin_a, "B": bin_b}
    res = {"boot_id": open("/proc/sys/kernel/random/boot_id").read().strip(),
           "kernel": os.uname().release, "cycles": cycles, "rounds": rounds,
           "sha256": {k: hashlib.sha256(open(v, "rb").read()).hexdigest()
                      for k, v in bins.items()}, "legs": []}
    for n in blocks:
        want = None
        for arm in "AB":
            leg(sm, bins[arm], base, x, n, 1)
        for i, arm in enumerate("ABBA" * cycles):
            r = leg(sm, bins[arm], base, x, n, rounds)
            want = want or r["digest"]
            assert r["digest"] == want, f"leg {i} arm {arm}: output differs"
            res["legs"].append({"blocks": n, "i": i, "arm": arm, **r})
    json.dump(res, open(out, "w"), indent=1)
    for n in blocks:
        for key in ("open_ms", "first_output_ms", "round_wall_ms",
                    "round_exec_ms", "busy_us_per_job"):
            line = [f"blocks={n} {key:16s}"]
            med = {}
            for arm in "AB":
                v = [r[key] for r in res["legs"]
                     if r["arm"] == arm and r["blocks"] == n]
                med[arm] = statistics.median(v)
                line.append(f"{arm} {med[arm]:.3f} [{min(v):.3f}, {max(v):.3f}]")
            line.append(f"change {100 * (med['B'] / med['A'] - 1):+.1f}%")
            print("  ".join(line))
        print(f"blocks={n}", sorted({(r["loads"], r["digest"][:16], r["nonfinite"], r["nonzero"],
                                      r["jobs_per_round"]) for r in res["legs"] if r["blocks"] == n}),
              "(loads, digest, non-finite, non-zero, jobs per round), one entry = every leg equal")


if __name__ == "__main__":
    main()
