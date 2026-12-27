#!/usr/bin/env python3
"""S-token Qwen4 MLP block in two envelope evals through the direct
ctypes binding -- no ane-session subprocess, no stdio pipe.

    CALL guN<S>   x[S,2048] -> gu[:, :512]=gate, [:512:1024]=up
    host          h = silu(g)*u -> xp[S,512] fp16
    CALL downK<S> xp        -> y[S,2048]

guN<S> is the {S,2048,1024} column-subset pack (4 MB constants) and
downK<S> the {S,512,2048} reduction-subset pack (2 MB) emitted by
mil-hwx-compiler's envelope-subset synthesis (#79/#80) -- 6 MB total
per block instead of the 16 MB padded floor.

Verified on jw16 vs a real-weight fp64 oracle:

    S=256  1.31 ms/block (5.1 us/token, ~195k tok/s) maxdiff 0.009
    S=512  2.87 ms/block (5.6 us/token, ~178k tok/s) maxdiff 0.016

vs 6.6/7.4 us/token for the same two evals through ane-session CALLs
and 7-15 us/token GPU-MLX batched -- the binding removes the whole
~0.8-1.9 ms/block pipe overhead; the residual non-device cost is the
host fp32 silu*mul (~0.3-0.7 ms).

Usage:

    block_direct.py S [ROUNDS] [--weights DIR] [--pack-base DIR]

expects PACK_BASE/envpack_guN<S>/out/program-0.anec and
PACK_BASE/envpack_downK<S>/out/program-0.anec (default
PACK_BASE=/tmp), exits nonzero on PARITY-FAIL.
"""
import sys
import time
import fcntl
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from ane_direct import Prog, link_resident

LOCK = "/var/tmp/ane-run.lock"


def silu(v):
    return v / (1.0 + np.exp(-v))


def main():
    S = int(sys.argv[1])
    rounds = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 30
    wdir = Path(sys.argv[sys.argv.index("--weights") + 1]) \
        if "--weights" in sys.argv else Path(".")
    base = Path(sys.argv[sys.argv.index("--pack-base") + 1]) \
        if "--pack-base" in sys.argv else Path("/tmp")

    wg = np.load(wdir / "gate.npy").astype(np.float64)
    wu = np.load(wdir / "up.npy").astype(np.float64)
    wd = np.load(wdir / "down.npy").astype(np.float64)

    rng = np.random.default_rng(3)
    x = rng.standard_normal((S, 2048))
    xin16 = np.ascontiguousarray(x.astype("<f2"))
    gu_out = np.zeros((S, 1024), "<f2")
    xp16 = np.zeros((S, 512), "<f2")
    y16 = np.zeros((S, 2048), "<f2")

    lock = open(LOCK, "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    # gu and dn alternate every round: link them so dn rides gu's fd and
    # names gu's buffers — the ABI-1 driver otherwise remaps the DART on
    # every switch. QWEN4_ANE_RESIDENT=0 keeps the unlinked arm.
    gu = Prog(base / f"envpack_guN{S}/out/program-0.anec")
    dn = Prog(base / f"envpack_downK{S}/out/program-0.anec", share=gu)
    link_resident([gu, dn])
    dev, stamps = 0.0, []
    try:
        for _ in range(2):
            gu.exec([xin16], [gu_out])
        for _ in range(rounds):
            t0 = time.time()
            t = time.time()
            gu.exec([xin16], [gu_out])
            dev += time.time() - t
            g = gu_out[:, :512].astype(np.float32)
            u = gu_out[:, 512:1024].astype(np.float32)
            np.copyto(xp16,
                      (g / (1.0 + np.exp(-g)) * u).astype("<f2"))
            t = time.time()
            dn.exec([xp16], [y16])
            dev += time.time() - t
            stamps.append((time.time() - t0) * 1000)
    finally:
        dn.free()
        gu.free()                    # the shared fd's owner last
        fcntl.flock(lock, fcntl.LOCK_UN)

    oracle = (silu(x @ wg.T) * (x @ wu.T)) @ wd.T
    d = np.abs(y16.astype(np.float64) - oracle).max()
    med = sorted(stamps)[len(stamps) // 2]
    print(f"S={S}: median block {med:.2f} ms ({med / S * 1000:.1f} "
          f"us/token, {S * 1000 / med:.0f} tok/s) device-sum "
          f"{dev * 1000 / rounds:.3f} ms/block")
    ok = d < 0.05
    print(f"block vs fp64 oracle maxdiff: {d:.4g} "
          + ("PARITY-OK" if ok else "PARITY-FAIL"))
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
