#!/usr/bin/env python3
"""Split the LOADIDX wall of tools/ane-session into libane init and the rest.

load_profile.py SESSION_BIN PACK_DIR [PACK_DIR ...]

Starts one session with ANE_TRACE_TIMING=1, LOADIDXes every program of the
packs, then LOADIDXes the same files again under new names (cache hits), and
prints one JSON object. The round trip is timed around the command; libane's
own `init_total` line gives the device-side load. The remainder is what
ane-session itself does before it calls libane.
"""
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time


def programs(pack):
    out = os.path.join(pack, "out")
    man = json.load(open(os.path.join(out, "manifest.json")))
    for i, p in enumerate(man["programs"]):
        f = os.path.join(out, f"program-{i}.anec")
        yield (f, ",".join(str(k) for k in range(len(p["inputs"]))),
               ",".join(str(k) for k in range(len(p["outputs"]))))


def main():
    binary, packs = sys.argv[1], sys.argv[2:]
    files = [t for p in packs for t in programs(p)]
    err = tempfile.TemporaryFile()
    p = subprocess.Popen([binary, "--lock", "/var/tmp/ane-run.lock"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=err, env=dict(os.environ, ANE_TRACE_TIMING="1"))

    def cmd(s):
        t = time.perf_counter()
        p.stdin.write(s.encode() + b"\n")
        p.stdin.flush()
        r = p.stdout.readline().decode().strip()
        return (time.perf_counter() - t) * 1e3, r

    _, r = cmd("LOCK")
    assert r == "OK LOCK", r
    rows = []
    for phase in ("first", "again"):
        for i, (f, ins, outs) in enumerate(files):
            ms, r = cmd(f"LOADIDX {phase}{i} {f} {ins} {outs}")
            assert r.startswith("OK LOADIDX"), r
            rows.append({"phase": phase, "bytes": os.path.getsize(f), "ms": ms})
    cmd("QUIT")
    p.wait(timeout=30)
    err.seek(0)
    stages = {}
    inits = []
    for line in err.read().decode().splitlines():
        m = re.match(r"LIBANE: TIMING stage=(\S+) ms=(\S+) bytes=(\d+)", line)
        if m:
            stages.setdefault(m.group(1), []).append(float(m.group(2)))
            if m.group(1) == "init_total":
                inits.append(float(m.group(2)))
    first = [r for r in rows if r["phase"] == "first"]
    again = [r for r in rows if r["phase"] == "again"]
    print(json.dumps({
        "files": len(files),
        "bytes": sum(r["bytes"] for r in first),
        "first_ms": round(sum(r["ms"] for r in first), 3),
        "again_ms": round(sum(r["ms"] for r in again), 3),
        "libane_init_ms": round(sum(inits), 3),
        "libane_inits": len(inits),
        "session_side_ms": round(sum(r["ms"] for r in first) - sum(inits), 3),
        "again_median_ms": round(statistics.median(r["ms"] for r in again), 4),
        "stages_ms": {k: [len(v), round(sum(v), 3)] for k, v in stages.items()},
    }))


if __name__ == "__main__":
    main()
