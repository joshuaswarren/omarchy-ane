"""Marginal cost of the gate pack's three fp16 add programs, on the device.

A = the full 7-program mm_gate pack (4 K-chunk matmuls + 3 add-tree adds).
B = the same pack with only the 4 matmul programs (manifest truncated, add anecs not loaded).
Strict interleaved legs A B B A x REPS, ROUNDS passes per leg, pass 0 dropped, leg value = median pass,
arm value = median of leg medians. Cost probe only: B does not compute the gate output, so no parity claim.
Runs on the ANE host; ane-session takes /var/tmp/ane-run.lock itself (no outer flock)."""
import json
import os
import shutil
import statistics
import subprocess
import sys

SESSION_BIN = sys.argv[1]
SESSION_BLOCK = sys.argv[2]
PACK = os.path.expanduser(sys.argv[3])
X_NPY = os.path.expanduser(sys.argv[4])
WORK = sys.argv[5]
REPS = int(sys.argv[6]) if len(sys.argv) > 6 else 3
ROUNDS = int(sys.argv[7]) if len(sys.argv) > 7 else 40


def make_truncated(src, dst, keep=4):
    out = os.path.join(dst, "out")
    os.makedirs(out, exist_ok=True)
    m = json.load(open(os.path.join(src, "out", "manifest.json")))
    m["programs"] = m["programs"][:keep]
    if "dispatchPlan" in m:
        m["dispatchPlan"] = [i for i in m["dispatchPlan"] if i < keep]
    json.dump(m, open(os.path.join(out, "manifest.json"), "w"))
    for i in range(keep):
        shutil.copy(os.path.join(src, "out", "program-%d.anec" % i), os.path.join(out, "program-%d.anec" % i))
    return dst


def leg(pack, tag):
    stamps = os.path.join(WORK, "stamps-%s.json" % tag)
    r = subprocess.run([sys.executable, SESSION_BLOCK, SESSION_BIN, pack, X_NPY, "--rounds", str(ROUNDS),
                        "--stamps", stamps], capture_output=True, text=True, check=False)
    if r.returncode or "ANE-BLOCK-DONE" not in r.stdout:
        sys.exit("leg %s failed rc=%d: %s" % (tag, r.returncode, (r.stdout + r.stderr)[-400:]))
    s = json.load(open(stamps))["stamps"][1:]
    return statistics.median(w for w, _d in s), statistics.median(d for _w, d in s)


os.makedirs(WORK, exist_ok=True)
packs = {"A": PACK, "B": make_truncated(PACK, os.path.join(WORK, "gate4"))}
legs = {"A": [], "B": []}
for rep in range(REPS):
    for arm in "ABBA":
        w, d = leg(packs[arm], "%s%d-%d" % (arm, rep, len(legs[arm])))
        legs[arm].append((w, d))
        print("rep %d arm %s wall %.3f device %.3f" % (rep, arm, w, d), flush=True)
res = {}
for arm in "AB":
    res[arm] = {"wall": statistics.median(w for w, _ in legs[arm]), "device": statistics.median(d for _, d in legs[arm])}
print(json.dumps({"A_full7": res["A"], "B_matmul4": res["B"],
                  "marginal_3adds_wall_ms": round(res["A"]["wall"] - res["B"]["wall"], 3),
                  "marginal_3adds_device_ms": round(res["A"]["device"] - res["B"]["device"], 3),
                  "legs_per_arm": len(legs["A"]), "rounds": ROUNDS}))
