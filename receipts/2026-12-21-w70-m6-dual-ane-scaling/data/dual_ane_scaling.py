#!/usr/bin/env python3
"""Dual-ANE concurrent scaling probe for m6 (T8152, H18), boot-pinned.

Resident retain/call/free ASCII protocol on /sys/kernel/debug/ane/resident
(ane0) and /sys/kernel/debug/ane1/resident (ane1), whole-encoder fw.
Replies are one line; retain returns a 16-hex handle, call returns
"ns=<int> digest=<val>" (protocol per wAX's run-m6c-ladder-res.py).

Legs:
  A: ane0 alone          CALLS sequential calls
  B: ane1 alone          CALLS sequential calls
  C: ane0+ane1 together  CALLS calls per engine on two threads

Usage: sudo python3 dual_ane_scaling.py [--calls N] [--fw NAME]
"""
import argparse
import json
import os
import statistics
import threading
import time

RES = {"ane0": "/sys/kernel/debug/ane/resident",
       "ane1": "/sys/kernel/debug/ane1/resident"}
FW = "ane_h18_prog-parakeet-whole.bin"
RETAIN_ARGS = "0 0 0 0 0"  # driver-default layout (w91 pool-bench on m6)
TMO = 300


def cmd(fd, s):
    os.write(fd, (s + "\n").encode())
    buf = b""
    t0 = time.time()
    while time.time() - t0 < TMO:
        try:
            b = os.read(fd, 1)
        except OSError as e:
            raise RuntimeError("read err %d" % e.errno)
        if not b:
            raise RuntimeError("eof")
        if b == b"\n":
            return buf.decode()
        buf += b
    raise RuntimeError("reply timeout")


def is_handle(tok):
    return (len(tok) == 16
            and all(c in "0123456789abcdefABCDEF" for c in tok)
            and int(tok, 16) != 0)


def parse_call(rep):
    ns = 0
    dg = rep.strip()
    for p in rep.split():
        if p.startswith("ns="):
            ns = int(p.split("=", 1)[1])
        elif p.startswith("digest="):
            dg = p.split("=", 1)[1]
    return ns, dg


def run_leg(engine, calls, fw, barrier=None):
    r = {"engine": engine, "calls": []}
    fd = os.open(RES[engine], os.O_RDWR)
    try:
        t0 = time.monotonic()
        rep = cmd(fd, "retain %s %s" % (fw, RETAIN_ARGS))
        handle = rep.strip()
        r["retain_s"] = round(time.monotonic() - t0, 3)
        r["retain_reply"] = handle
        if not is_handle(handle):
            r["error"] = "retain-rejected"
            if barrier:
                barrier.abort()
            return r
        r["handle"] = handle
        if barrier:
            barrier.wait(timeout=120)
        for _ in range(calls):
            ns, dg = parse_call(cmd(fd, "call %s" % handle))
            r["calls"].append({"ns": ns, "digest": dg})
        r["free_reply"] = cmd(fd, "free %s" % handle).strip()
    finally:
        os.close(fd)
    return r


def summarize(name, r, extra=None):
    ns = [c["ns"] for c in r.get("calls", []) if c["ns"]]
    digests = {c["digest"] for c in r.get("calls", [])}
    out = {"leg": name, "n": len(r.get("calls", [])),
           "digests": sorted(digests),
           "bit_exact": len(digests) == 1}
    for k in ("engine", "retain_s", "error"):
        if r.get(k) is not None:
            out[k] = r[k]
    if ns:
        out.update({"ms_median": round(statistics.median(ns) / 1e6, 3),
                    "ms_min": round(min(ns) / 1e6, 3),
                    "ms_max": round(max(ns) / 1e6, 3)})
    if extra:
        out.update(extra)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--calls", type=int, default=20)
    ap.add_argument("--fw", default=FW)
    ap.add_argument("--skip-single", action="store_true")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    boot = open("/proc/sys/kernel/random/boot_id").read().strip()
    report = {"boot_id": boot, "bootpin": "m6-" + boot[:8],
              "fw": a.fw, "calls_per_leg": a.calls,
              "ts_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "uname": os.uname().release, "legs": []}

    if not a.skip_single:
        for eng in ("ane0", "ane1"):
            print("== single leg %s ==" % eng, flush=True)
            t0 = time.monotonic()
            r = run_leg(eng, a.calls, a.fw)
            wall = time.monotonic() - t0
            s = summarize("single-" + eng, r, {"wall_s": round(wall, 3)})
            report["legs"].append(s)
            print(json.dumps(s), flush=True)

    print("== dual leg ane0+ane1 ==", flush=True)
    results = {}
    barrier = threading.Barrier(2)

    def worker(eng):
        try:
            results[eng] = run_leg(eng, a.calls, a.fw, barrier)
        except Exception as e:
            results[eng] = {"engine": eng, "exception": repr(e), "calls": []}

    t0 = time.monotonic()
    ths = [threading.Thread(target=worker, args=(e,), daemon=True)
           for e in ("ane0", "ane1")]
    for t in ths:
        t.start()
    for t in ths:
        t.join(timeout=600)
    dwall = time.monotonic() - t0

    total = 0
    for eng in ("ane0", "ane1"):
        r = results.get(eng, {"calls": []})
        total += len(r["calls"])
        s = summarize("dual-" + eng, r,
                      {"exception": r.get("exception")})
        report["legs"].append(s)
        print(json.dumps(s), flush=True)
    report["dual_wall_s"] = round(dwall, 3)
    report["dual_total_calls"] = total
    report["dual_jobs_per_s"] = round(total / dwall, 3) if dwall else 0

    print(json.dumps(report, indent=1))
    if a.out:
        with open(a.out, "w") as f:
            json.dump(report, f, indent=1)


if __name__ == "__main__":
    main()
