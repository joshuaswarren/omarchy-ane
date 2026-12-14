#!/usr/bin/env python3
"""Batch-K verify on H13 (M1 Max): K candidate rows through the Qwen4
shared-expert MLP as ONE envelope-block pass vs K serial strided passes.

Arms:
  serial : K x (strided {512}-tile 12-program chained block), per-candidate
           cost = median block wall (measured externally via session_mlp.py).
  batched: rows packed into S-row envelope programs (envpack_*{S},
           default S=16, 4th positional arg selects the envelope row
           count), 3 CALLs total -> per-candidate = wall/K.
           Verified envelope ceiling on T6001 ABI-1: S <= 128; the
           S >= 256 packs produce wrong outputs (falsified packs, not a
           batching error — K=1 already diverges at maxdiff ~0.92).

Parity: both arms vs the same fp64 oracle (gate.npy/up.npy/down.npy).
"""
import subprocess, sys, time, json
from pathlib import Path
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import session_mlp

QA = Path.home() / "qwen4-ane"
SESS = Path.home() / "scratch/w70-rsi1/src/tools/ane-session"
S = 16
ROUNDS = 24


def silu(v):
    return v / (1.0 + np.exp(-v))


def dense(v):
    return np.ascontiguousarray(v.astype("<f2")).tobytes()


def main():
    global S
    K = int(sys.argv[1]) if len(sys.argv) > 1 else 8
    base = Path(sys.argv[2]) if len(sys.argv) > 2 else QA
    wdir = Path(sys.argv[3]) if len(sys.argv) > 3 else QA
    S = int(sys.argv[4]) if len(sys.argv) > 4 else 16

    wg = np.load(wdir / "gate.npy").astype(np.float64)
    wu = np.load(wdir / "up.npy").astype(np.float64)
    wd = np.load(wdir / "down.npy").astype(np.float64)

    rng = np.random.default_rng(7)
    x = rng.standard_normal((S, 2048))
    # Only the first K rows are real candidates; the rest are payload
    # padding (the envelope program computes all S rows regardless).
    x_pad = np.zeros((S, 2048))
    x_pad[:K] = x[:K]
    x16 = dense(x_pad)

    sess = session_mlp.Session.__new__(session_mlp.Session)
    sess.proc = subprocess.Popen([str(SESS), "--lock",
                                  "/var/tmp/ane-run.lock"],
                                 stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE)
    sess.lock()
    packs = {"gate": base / f"envpack_gate{S}",
             "up": base / f"envpack_up{S}",
             "down": base / f"envpack_down{S}"}
    for nm, d in packs.items():
        r = sess.cmd(f"LOADIDX {nm} {d}/out/program-0.anec 0 0")
        if not r.startswith("OK LOADIDX"):
            raise RuntimeError(f"LOADIDX {nm}: {r}")

    OUT = S * 2048 * 2
    stamps, dev = [], 0.0
    y = None
    try:
        for _ in range(3):  # warm
            sess.call("gate", x16, OUT)
            sess.call("up", x16, OUT)
            sess.call("down", x16, OUT)
        for _ in range(ROUNDS):
            t0 = time.time()
            e1, g = sess.call("gate", x16, OUT)
            e2, u = sess.call("up", x16, OUT)
            g16 = np.frombuffer(g, "<f2").reshape(S, 2048)[:, :512]
            u16 = np.frombuffer(u, "<f2").reshape(S, 2048)[:, :512]
            h = silu(g16.astype(np.float64)) * u16.astype(np.float64)
            xp = np.zeros((S, 2048), "<f2")
            xp[:, :512] = h
            e3, yb = sess.call("down", dense(xp), OUT)
            y = np.frombuffer(yb, "<f2").reshape(S, 2048)[:, :512]
            stamps.append((time.time() - t0) * 1000)
            dev += (e1 + e2 + e3) / 1000.0
    finally:
        sess.quit()

    orc = (silu(x_pad @ wg.T) * (x_pad @ wu.T)) @ wd.T
    d = np.abs(y.astype(np.float64) - orc[:, :512]).max()
    dK = np.abs(y[:K].astype(np.float64)
                - orc[:K, :512]).max()
    med = sorted(stamps)[len(stamps) // 2]
    out = {
        "arm": "batched", "K": K, "S": S, "rounds": ROUNDS,
        "median_block_ms": med, "min_block_ms": min(stamps),
        "device_sum_ms_per_block": dev / ROUNDS,
        "us_per_candidate": med / K * 1000,
        "maxdiff_fp64_all": float(d), "maxdiff_fp64_realrows": float(dK),
        "parity": "PARITY-OK" if dK < 0.05 else "PARITY-FAIL",
    }
    print(json.dumps(out, indent=2))
    out_path = Path(f"/tmp/rsi1-batched-S{S}-K{K}.json")
    out_path.write_text(json.dumps(out) + "\n")
    if out["parity"] != "PARITY-OK":
        sys.exit(1)


if __name__ == "__main__":
    main()
