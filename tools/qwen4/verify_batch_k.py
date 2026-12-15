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

Host-loop cost (w7s): the inter-CALL work runs in fp32 into persistent
staging and the shared x input crosses the stream once, then lives on
the device: gate and up get one priming CALL each, then dir-"in" LINKs
bind each program's exec to the other's input BO (both hold the same
x16 bytes), so no CALL sends the Sx2048 input again. The fp64 silu
spent ~1.5 ms/block at S=128 (wall 3.56 vs device 2.10 in the Dec-14
sweep receipt); fp32 adds <= ~1e-6 error, orders below the 0.05 parity
gate and the fp16 accumulate floor the statistic already sits at.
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
    sess.proc = subprocess.Popen([str(SESS, ), "--lock",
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
    # Prime both input BOs with x16, then cross-link: each program's
    # exec binds the other's input BO, so neither sends input bytes
    # again. Input BOs are read-only to the programs, so x16 holds.
    sess.call("gate", x16, OUT)
    sess.call("up", x16, OUT)
    for link in ("LINK up 0 gate in 0", "LINK gate 0 up in 0"):
        r = sess.cmd(link)
        if not r.startswith("OK LINK"):
            raise RuntimeError(f"{link}: {r}")

    # Persistent inter-CALL staging: xp keeps f2 zero-pad right of
    # column 512 (only [:512] is rewritten per block); sig is the fp32
    # sigmoid scratch. One fp32 multiply stores into xp directly.
    xp = np.zeros((S, 2048), "<f2")
    xp_in = memoryview(xp)
    sig = np.empty((S, 512), np.float32)
    stamps, dev = [], 0.0
    y = None
    try:
        for _ in range(3):  # warm
            sess.call("gate", b"", OUT)
            sess.call("up", b"", OUT)
            sess.call("down", x16, OUT)
        for _ in range(ROUNDS):
            t0 = time.time()
            e1, g = sess.call("gate", b"", OUT)
            e2, u = sess.call("up", b"", OUT)
            g32 = np.frombuffer(g, "<f2").reshape(S, 2048)[:, :512].astype(np.float32)
            u32 = np.frombuffer(u, "<f2").reshape(S, 2048)[:, :512].astype(np.float32)
            np.exp(np.negative(g32, out=sig), out=sig)
            np.add(sig, 1.0, out=sig)
            np.divide(g32, sig, out=sig)
            np.multiply(sig, u32, out=xp[:, :512])
            e3, yb = sess.call("down", xp_in, OUT)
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
