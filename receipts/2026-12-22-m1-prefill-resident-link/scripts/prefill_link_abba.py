#!/usr/bin/env python3
"""ABBA of tools/qwen4/session_prefill.py: origin/main (A) against the
linked programs (B), same host, same boot, same packs. K is B with
QWEN4_ANE_RESIDENT=0. A leg fails the run when its exit code, its output
digest or its driver job count is not the expected one.

    prefill_link_abba.py BASE_TREE NEW_TREE PACK_DIR OUT_DIR
        [--rows 128,300,1024] [--reps 4] [--rounds 60] [--layers 4]
"""
import argparse
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
from pathlib import Path

import numpy as np

STATS = Path("/sys/bus/platform/devices/26bc04000.ane/ane_stats")


def stats():
    return {k: int(v) for k, v in
            (ln.split() for ln in STATS.read_text().splitlines())}


def leg(tree, arm, rows, args, out, idx):
    env = dict(os.environ)
    env.pop("QWEN4_ANE_RESIDENT", None)
    if arm == "K":
        env["QWEN4_ANE_RESIDENT"] = "0"
    stamps, prod = out / f"s-{rows}-{idx}.json", out / f"y-{rows}-{idx}.npy"
    s0 = stats()
    r = subprocess.run(
        [sys.executable, str(tree / "tools/qwen4/session_prefill.py"),
         "unused", str(args.packs), str(out / f"x{rows}.npy"),
         "--rows", str(rows), "--rounds", str(args.rounds),
         "--layers", str(args.layers), "--stamps", str(stamps),
         "--save-out", str(prod)],
        env=env, capture_output=True, text=True, timeout=240)
    s1 = stats()
    if r.returncode:
        sys.exit(f"leg {idx} {arm} rc={r.returncode}\n{r.stdout[-800:]}"
                 f"\n{r.stderr[-1500:]}")
    m = re.search(r"envelope fast path: rows \d+ as (\S+)", r.stdout)
    if not m:
        sys.exit(f"leg {idx} {arm}: not on the envelope path\n{r.stdout[:800]}")
    blocks = len(m[1].split("+"))
    jobs = s1["jobs"] - s0["jobs"]
    want = 2 * blocks * (1 + args.rounds * args.layers)
    # Stamps are rounded to 10 us, so the statistic is the median round
    # (all layers summed), not the median single layer. Round 0 is dropped.
    st = json.loads(stamps.read_text())["stamps"]
    n = args.layers
    rds = [st[i:i + n] for i in range(n, len(st), n)]
    y = np.load(prod)
    rec = {"idx": idx, "arm": arm, "rows": rows, "plan": m[1],
           "wall_ms": statistics.median(sum(w for w, _ in r) / n for r in rds),
           "exec_ms": statistics.median(sum(d for _, d in r) / n for r in rds),
           "jobs": jobs, "want_jobs": want,
           "busy_us_per_job": (s1["busy_ns"] - s0["busy_ns"]) / jobs / 1e3,
           "sha": hashlib.sha256(y.tobytes()).hexdigest(),
           "finite": bool(np.isfinite(y).all()), "nonzero": bool(y.any())}
    prod.unlink()
    print(json.dumps(rec), flush=True)
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base", type=Path)
    ap.add_argument("new", type=Path)
    ap.add_argument("packs", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--rows", default="128,300,1024")
    ap.add_argument("--reps", type=int, default=4)
    ap.add_argument("--rounds", type=int, default=60)
    ap.add_argument("--layers", type=int, default=4)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(3)
    recs, bad = [], []
    for rows in map(int, args.rows.split(",")):
        np.save(args.out / f"x{rows}.npy",
                (rng.standard_normal((rows, 2048)) * 0.5).astype(np.float16))
        mine, idx = [], 0
        for _ in range(args.reps):
            for arm in "ABBAK":
                mine.append(leg(args.base if arm == "A" else args.new,
                                arm, rows, args, args.out, idx))
                idx += 1
        recs += mine
        if len({r["sha"] for r in mine}) != 1:
            bad.append(f"rows={rows}: output digests differ")
        if not all(r["finite"] and r["nonzero"] for r in mine):
            bad.append(f"rows={rows}: output not finite or all zero")
        if any(r["jobs"] != r["want_jobs"] for r in mine):
            bad.append(f"rows={rows}: driver job count is off")
        by = {a: [r for r in mine if r["arm"] == a] for a in "ABK"}
        med = {a: statistics.median(r["wall_ms"] for r in v)
               for a, v in by.items()}
        busy = {a: statistics.median(r["busy_us_per_job"] for r in v)
                for a, v in by.items()}
        print(f"rows={rows} plan={mine[0]['plan']} "
              f"A={med['A']:.3f} B={med['B']:.3f} K={med['K']:.3f} ms/layer "
              f"B/A={100 * (med['B'] / med['A'] - 1):+.1f}% "
              f"A[{min(r['wall_ms'] for r in by['A']):.3f}.."
              f"{max(r['wall_ms'] for r in by['A']):.3f}] "
              f"B[{min(r['wall_ms'] for r in by['B']):.3f}.."
              f"{max(r['wall_ms'] for r in by['B']):.3f}] "
              f"busy/job A={busy['A']:.1f} B={busy['B']:.1f} us", flush=True)
    (args.out / "legs.json").write_text(json.dumps(recs, indent=1))
    for b in bad:
        print("INVALID", b)
    sys.exit(bool(bad))


if __name__ == "__main__":
    main()
