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

Host-loop cost (w7s): the batched arm drives libane over the ctypes
binding (tools/qwen4/ane_direct.py) instead of the ane-session stdio
pipe, so no surface bytes cross a process boundary: x16 is written
into gu's mapped input once, each block's silu*mul reads gu's
mapped output in place and stores straight into down's mapped input,
and the reply is read off down's mapped output. The earlier
ane-session arm's per-block pipe traffic was ~1.5 MB (two 512 KB
replies + a 512 KB down payload) plus request/reply framing; this arm
moves none of it. The gu pack fuses gate|up in one matmul (envpack_gu
{S}: gate at product[:512], up at [512:1024]).
"""
import fcntl, sys, time, json
from pathlib import Path
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ane_direct import Prog

QA = Path.home() / "qwen4-ane"
LOCK = "/var/tmp/ane-run.lock"
S = 16
ROUNDS = 24


def silu(v):
    return v / (1.0 + np.exp(-v))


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

    lock = open(LOCK, "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    gu = Prog(base / f"envpack_gu{S}/out/program-0.anec")
    dn = Prog(base / f"envpack_down{S}/out/program-0.anec")

    # Mapped surfaces: gu input is written once and re-read by every
    # exec (the device does not clobber its input); down's input gets
    # the silu*mul product stored straight into its map each block.
    gu_in = gu.src_view(0, (S, 2048))
    gu_out = gu.dst_view(0, (S, 2048))
    dn_in = dn.src_view(0, (S, 2048))
    dn_out = dn.dst_view(0, (S, 2048))
    gu_in[:] = np.ascontiguousarray(x_pad.astype("<f2"))

    # fp32 sigmoid scratch; the multiply writes the fp16 product
    # straight into down's mapped input tile.
    sig = np.empty((S, 512), np.float32)
    stamps, dev = [], 0.0
    y = None
    try:
        for _ in range(3):  # warm
            gu.exec_only()
            dn.exec_only()
        for _ in range(ROUNDS):
            t0 = time.time()
            dev += gu.exec_only()
            gu32 = gu_out[:, :1024].astype(np.float32)
            g32 = gu32[:, :512]
            np.exp(np.negative(g32, out=sig), out=sig)
            np.add(sig, 1.0, out=sig)
            np.divide(g32, sig, out=sig)
            np.multiply(sig, gu32[:, 512:1024], out=dn_in[:, :512])
            dev += dn.exec_only()
            y = np.array(dn_out[:, :512])
            stamps.append((time.time() - t0) * 1000)
    finally:
        gu.free()
        dn.free()
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()

    orc = (silu(x_pad @ wg.T) * (x_pad @ wu.T)) @ wd.T
    d = np.abs(y.astype(np.float64) - orc[:, :512]).max()
    dK = np.abs(y[:K].astype(np.float64)
                - orc[:K, :512]).max()
    med = sorted(stamps)[len(stamps) // 2]
    out = {
        "arm": "batched", "K": K, "S": S, "rounds": ROUNDS,
        "median_block_ms": med, "min_block_ms": min(stamps),
        "device_sum_ms_per_block": dev * 1000 / ROUNDS,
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
