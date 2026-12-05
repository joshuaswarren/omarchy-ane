#!/usr/bin/env python3
"""S-token Qwen4 MLP block in TWO envelope-matvec evals + a host
elementwise bridge.

Structure per block (S <= 128):
    CALL gu<S>   x[S,2048] dense -> gu[S,2048] (cols :512 gate,
                 512:1024 up)
    host         h = silu(g) * u -> xp[S,2048] (cols :512, rest zero)
    CALL down<S> xp dense -> y[S,2048]

Dense [S,2048] surfaces cannot meet the strided elementwise programs
on-device (no decoded dense elementwise op, no repack program), so the
silu*mul and the column slicing run on the host between the two CALLs;
that is the entire bridge cost.

--matvec S instead uses dense {64,1024,512} K-half tiles for gate/up
and {64,512,1024} N-half tiles for down (6 evals per 64-row group,
partials folded on the host) -- the only dense path that scales past
S=128.

Verified on jw16 vs a real-weight fp64 oracle (maxdiff <= 0.009):

    S=64   gu+down: 1.70 ms/block (26.5 us/token)
    S=128  gu+down: 1.68-1.98 ms/block (13-15 us/token, ~70k tok/s)
    S=64   matvec6: 1.36 ms/block (21.2 us/token)
    S=128  matvec12: 2.73 ms/block (21.3 us/token)

Baselines on the same host/block (fp32): GPU-MLX batched 7-15
us/token (clock-dependent), CPU numpy 35-44 us/token, strided-PLAN
(#654) ~1400 us/token.

Usage:
    session_wide_block.py SESSION_BIN PACK_BASE S [ROUNDS]
        [--weights DIR] [--matvec]

PACK_BASE holds gu<S>/out/ and down<S>/out/ from build_wide_packs.py
(or mvpack_{gate,up,down}64{a,b} for --matvec).
"""
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import session_mlp


def silu(v):
    return v / (1.0 + np.exp(-v))


def dense(v):
    return np.ascontiguousarray(v.astype("<f2")).tobytes()


def main():
    session_bin, base, s_arg = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
    S = int(s_arg)
    rounds = int(sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4].isdigit() else 20
    wdir = Path(sys.argv[sys.argv.index("--weights") + 1]) \
        if "--weights" in sys.argv else Path(".")
    matvec = "--matvec" in sys.argv

    wg = np.load(wdir / "gate.npy").astype(np.float64)
    wu = np.load(wdir / "up.npy").astype(np.float64)
    wd = np.load(wdir / "down.npy").astype(np.float64)

    rng = np.random.default_rng(3)
    x = rng.standard_normal((S, 2048))
    x16 = dense(x)
    OUT = S * 2048 * 2

    sess = session_mlp.Session.__new__(session_mlp.Session)
    sess.proc = subprocess.Popen([session_bin, "--lock",
                                  "/var/tmp/ane-run.lock"],
                                 stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE)
    sess.lock()
    stamps, dev = [], 0.0
    try:
        if matvec:
            if S % 64:
                raise SystemExit("--matvec needs S a multiple of 64")
            names = ["gate64a", "gate64b", "up64a", "up64b",
                     "down64a", "down64b"]
            for nm in names:
                r = sess.cmd(f"LOADIDX {nm} "
                             f"{base}/mvpack_{nm}/out/program-0.anec 0 0")
                if not r.startswith("OK LOADIDX"):
                    raise RuntimeError(r)
            out_k, out_n = 64 * 512 * 2, 64 * 1024 * 2
            for _ in range(3):
                sess.call("gate64a", dense(x[:64, :1024]), out_k)
            for _ in range(rounds):
                t0 = time.time()
                y = np.empty((S, 2048), np.float64)
                for grp in range(S // 64):
                    xa = dense(x[grp * 64:(grp + 1) * 64, :1024])
                    xb = dense(x[grp * 64:(grp + 1) * 64, 1024:])
                    e1, ga = sess.call("gate64a", xa, out_k)
                    e2, gb = sess.call("gate64b", xb, out_k)
                    e3, ua = sess.call("up64a", xa, out_k)
                    e4, ub = sess.call("up64b", xb, out_k)
                    g = (np.frombuffer(ga, "<f2")
                         + np.frombuffer(gb, "<f2")).reshape(64, 512)
                    u = (np.frombuffer(ua, "<f2")
                         + np.frombuffer(ub, "<f2")).reshape(64, 512)
                    h = silu(g.astype(np.float64)) * u.astype(np.float64)
                    e5, ya = sess.call("down64a", dense(h), out_n)
                    e6, yb = sess.call("down64b", dense(h), out_n)
                    y[grp * 64:(grp + 1) * 64, :1024] = \
                        np.frombuffer(ya, "<f2").reshape(64, 1024)
                    y[grp * 64:(grp + 1) * 64, 1024:] = \
                        np.frombuffer(yb, "<f2").reshape(64, 1024)
                    dev += e1 + e2 + e3 + e4 + e5 + e6
                stamps.append((time.time() - t0) * 1000)
        else:
            for nm, d in (("gu", base / f"gu{S}"),
                          ("down", base / f"down{S}")):
                r = sess.cmd(f"LOADIDX {nm}{S} "
                             f"{d}/out/program-0.anec 0 0")
                if not r.startswith("OK LOADIDX"):
                    raise RuntimeError(r)
            for _ in range(3):
                sess.call(f"gu{S}", x16, OUT)
            for _ in range(rounds):
                t0 = time.time()
                e1, gu = sess.call(f"gu{S}", x16, OUT)
                gu = np.frombuffer(gu, "<f2").reshape(S, 2048)
                xp = np.zeros((S, 2048), "<f2")
                xp[:, :512] = (silu(gu[:, :512].astype(np.float64))
                               * gu[:, 512:1024].astype(np.float64))
                e2, yb = sess.call(f"down{S}",
                                   np.ascontiguousarray(xp).tobytes(),
                                   OUT)
                y = np.frombuffer(yb, "<f2").reshape(S, 2048)
                stamps.append((time.time() - t0) * 1000)
                dev += e1 + e2
    finally:
        sess.quit()

    orc = (silu(x @ wg.T) * (x @ wu.T)) @ wd.T
    d = np.abs(y.astype(np.float64) - orc).max()
    med = sorted(stamps)[len(stamps) // 2]
    print(f"S={S}: median block {med:.2f} ms ({med / S * 1000:.1f} "
          f"us/token, {S * 1000 / med:.0f} tok/s) device-sum "
          f"{dev / 1000 / rounds:.3f} ms/block")
    ok = d < 0.05
    print(f"block vs fp64 oracle maxdiff: {d:.4g} "
          + ("PARITY-OK" if ok else "PARITY-FAIL"))
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
