#!/usr/bin/env python3
"""S-token Qwen4 MLP block in TWO envelope-matvec evals + a host
elementwise bridge.

Structure per block (S <= 128):
    gu<S>     x[S,2048] dense -> gu[S,2048] (cols :512 gate,
              512:1024 up)
    host      h = silu(g) * u -> xp[S,2048] (cols :512, rest zero)
    down<S>   xp dense -> y[S,2048]

Direct arm (w7s): both evals run in-process through the
tools/qwen4/ane_direct.py ctypes binding over the driver-mapped
surfaces -- no ane-session subprocess, no pipe serialization of the
~3.5 MB/block surface traffic (one 512 KB input + two 1 MB payloads
plus two 1 MB replies the session arm moved per block). x16 is written
into gu<S>\47s input map once; the bridge reads gu\47s output map in
place and stores the product straight into down<S>\47s input map; y
is read off down\47s output map.

Bridge is bit-identical to the session arm: the fp64 silu*mul values
are produced by an fp64 LUT indexed on the raw f16 bits of the gate
plane (silu over all 65536 fp16 patterns tabled once with the same
v / (1 + exp(-v)) fp64 chain; NaN/inf patterns included), so the
rounded fp16 product that reaches down<S> is exactly what the
per-element computation produced. The fused C bridge (lut_bridge.c)
runs one pass over the gu output; packs whose output surface is padded
wider than the logical 1024-lane row (envpack_gu128's 2048-wide dst)
use the strided variant lut_swiglu_bridge_f64s, which reads gate/up
at the surface row stride -- same per-lane op, bit-identical, and
~2x faster than the numpy LUT chain on those packs (0.070 vs 0.131 ms
per S=128 block on jw16). The default aarch64 NEON kernel unrolls 16
lanes per row (eight independent LUT-gather pairs for gather ILP;
QWEN4_BRIDGE=x8 compiles the 8-lane loop and QWEN4_BRIDGE=pair the
2-lane loop as ABBA arms), and only
the S live rows are bridged: on a covering lean rung the pad rows are
zero end to end and the down matvec is row-independent, so skipping
them leaves every observed lane bit-identical (QWEN4_BRIDGE_ROWS=all
restores the full-rung bridge as the ABBA arm).

--matvec S instead uses dense {64,1024,512} K-half tiles for gate/up
and {64,512,1024} N-half tiles for down (6 evals per 64-row group,
partials folded on the host) -- the only dense path that scales past
S=128. The direct arm maps the same six mvpack programs in-process;
the host fold keeps its exact fp16/fp64 chain.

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
        [--weights DIR] [--matvec] [--pipeline | --no-pipeline]
        [--exact-pack]

Pack selection is the DEFAULT covering-lean-rung dispatch: when the
exact-S lean pair (envpack_guN{S} + envpack_downK{S}) is minted it runs
exact-S; otherwise the smallest lean rung covering S (zero-padded rows --
the envelope matvec is row-independent, so the first S output rows are
bit-identical to the exact-S pack's) bounded by max(144, 2*S) pad rows.
With the exact S=128/S=64/S=32 pairs minted (mil-hwx-compiler's r2rb
small-subset, k/n/m rescale) they run envpack_guN128/envpack_downK128,
envpack_guN64/envpack_downK64 and envpack_guN32/envpack_downK32;
otherwise S=128 covers onto
envpack_guN144/envpack_downK144 (~6 MB constants)
instead of the fat 16 MB envpack_gu128/envpack_down128 -- the padded-
weight DMA stream, not compute, is ~0.6 ms of each fat eval, so the
lean rung is the wall-clock win. --exact-pack forces the exact-S packs
(the ABBA arm).

Pipelined dispatch is the DEFAULT on the envelope arm: it double-buffers
the gu/down programs (two Prog instances each, one submit thread each)
and issues gu_{i+1} while the host runs block i's silu*mul bridge: on
ABI 1 concurrent exec ioctls queue in the driver and serialize on the
engine, so the bridge hides under device work and block wall approaches
the device-sum floor. Same execs, same surfaces, same bridge --
bit-identical to the serial arm selected by --no-pipeline (the ABBA
arm). --pipeline is accepted explicitly but errors together with
--matvec (pipelined covers the envelope arm only); --matvec alone
stays serial.

Scope: the overlap needs an INDEPENDENT next block -- this arm re-runs
the same block on the same resident input every round, so gu_{i+1}
never depends on dn_i. A dependent chain (next layer, next verify step
of one sequence) cannot pre-submit gu_{i+1} and gains nothing; the win
applies where independent blocks exist (concurrent sequences/batches
sharing the resident weights).

SESSION_BIN is retained for CLI compatibility and ignored: the block
runs in-process now. PACK_BASE holds gu<S>/out/ and down<S>/out/ from
build_wide_packs.py (or mvpack_{gate,up,down}64{a,b} for --matvec).
"""
import ctypes
import fcntl
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from ane_direct import Prog, SubmitWorker, colocate_fast_cpu, link_resident, resident_enabled

LOCK = "/var/tmp/ane-run.lock"


def silu(v):
    return v / (1.0 + np.exp(-v))


def silu_lut_f64():
    """fp64 silu over every fp16 bit pattern, indexed by raw bits.
    Built with the same v / (1 + exp(-v)) fp64 chain the elementwise
    path runs, so the table is bit-identical per input -- including
    NaN/inf/denormal patterns."""
    bits = np.arange(65536, dtype=np.uint16)
    g = bits.view("<f2").astype(np.float64)
    lut = np.empty(65536, np.float64)
    with np.errstate(all="ignore"):
        np.negative(g, out=lut)
        np.exp(lut, out=lut)
        np.add(lut, 1.0, out=lut)
        np.divide(g, lut, out=lut)
    return lut


def _load_lut_bridge(symbol):
    """Fused single-pass C bridge (lut_bridge.c), bit-identical to the
    numpy LUT chain it replaces. QWEN4_BRIDGE=numpy forces the numpy
    path for A/B; QWEN4_BRIDGE=scalar compiles the scalar-only C path
    (a separate .so, -DQWEN4_BRIDGE_SCALAR), QWEN4_BRIDGE=pair the
    2-lane-pair NEON path (lut_bridge_pair.so, -DQWEN4_BRIDGE_PAIR), and
    QWEN4_BRIDGE=x8 the 8-lane NEON path (lut_bridge_x8.so,
    -DQWEN4_BRIDGE_X8) as ABBA arms against the default aarch64 NEON
    path (16-lane unroll). All known bridge symbols get their argtypes
    set, so callers can pick the kernel for their surface layout (see
    select_bridge)."""
    mode = os.environ.get("QWEN4_BRIDGE", "")
    if mode == "numpy":
        return None
    src = HERE / "lut_bridge.c"
    so = HERE / {"scalar": "lut_bridge_scalar.so",
                 "pair": "lut_bridge_pair.so",
                 "x8": "lut_bridge_x8.so"}.get(mode, "lut_bridge.so")
    if not so.exists() or so.stat().st_mtime < src.stat().st_mtime:
        cmd = [os.environ.get("CC", "cc"), "-O3", "-mcpu=native",
               "-shared", "-fPIC", "-o", str(so), str(src)]
        if mode == "scalar":
            cmd.insert(1, "-DQWEN4_BRIDGE_SCALAR")
        elif mode == "pair":
            cmd.insert(1, "-DQWEN4_BRIDGE_PAIR")
        elif mode == "x8":
            cmd.insert(1, "-DQWEN4_BRIDGE_X8")
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        lib = ctypes.CDLL(str(so))
        for nm, extra in (("lut_swiglu_bridge_f64", 0),
                          ("lut_swiglu_bridge_f64s", 1),
                          ("lut_swiglu_bridge_f32", 0)):
            fn = getattr(lib, nm, None)
            if fn is not None:
                fn.argtypes = [
                    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                    ctypes.c_long, ctypes.c_long] + [ctypes.c_long] * extra
        if getattr(lib, symbol, None) is None:
            return None
        return lib
    except OSError:
        return None


def select_bridge(lib, gu_width):
    """Pick the C bridge kernel for a gu output view `gu_width` lanes
    wide. Returns (symbol, strided) or (None, False) to fall back to the
    numpy LUT chain. The fused kernel reads gate/up from the first 1024
    lanes of each row; a 1024-wide surface uses lut_swiglu_bridge_f64
    directly, a padded wider surface (e.g. envpack_gu128's 2048-wide dst)
    uses the strided variant lut_swiglu_bridge_f64s, which walks rows at
    the surface stride -- same per-lane op, bit-identical either way.
    Both kernels always read 1024 lanes per row (512 gate + 512 up), so
    only surfaces wider than 1024 may use the strided kernel; anything
    narrower falls back to numpy rather than read past the row."""
    if lib is None:
        return None, False
    if gu_width == 1024 and hasattr(lib, "lut_swiglu_bridge_f64"):
        return "lut_swiglu_bridge_f64", False
    if gu_width > 1024 and hasattr(lib, "lut_swiglu_bridge_f64s"):
        return "lut_swiglu_bridge_f64s", True
    return None, False


def run_bridge(lib, symbol, strided, gu_out, lut, dn_in, S):
    """One silu*mul bridge pass over gu_out into dn_in."""
    if strided:
        getattr(lib, symbol)(
            gu_out.ctypes.data, lut.ctypes.data, dn_in.ctypes.data, S,
            gu_out.strides[0] // 2, dn_in.strides[0] // 2)
    else:
        getattr(lib, symbol)(
            gu_out.ctypes.data, lut.ctypes.data, dn_in.ctypes.data, S,
            dn_in.strides[0] // 2)


def bridge_rows(rows, S):
    """Live rows the bridge must write: S by default. On a covering lean
    rung (rows > S) the pad rows are zero end to end -- x_pad's pad rows
    are zero, so the envelope matvec's pad output rows carry no live
    signal, and dn_in's pad rows keep their initial zero -- and the
    down matvec is row-independent, so the first S output rows are
    bit-identical whether or not the pad rows are re-bridged. Skipping
    them is therefore bit-exact on every observed lane. QWEN4_BRIDGE_
    ROWS=all restores the full-rung bridge (the ABBA arm)."""
    if os.environ.get("QWEN4_BRIDGE_ROWS") == "all":
        return rows
    return min(S, rows)


LEAN_RUNGS = (32, 64, 96, 128, 144, 160, 176, 192, 224, 256, 512, 1024, 2048)


def _anec(base, name):
    p = base / name / "out/program-0.anec"
    return p if p.exists() else None


def pick_pack_rung(base, S, exact_pack=False):
    """(rows, gu_path, dn_path, covering) for the envelope arm.

    Default (exact_pack=False): the exact-S lean pair
    envpack_guN{S}/envpack_downK{S} when minted; else the smallest lean
    rung r >= S with r <= max(144, 2*S) whose pair exists -- the block
    runs on r rows with zero-padded tail rows and the first S output
    rows are bit-identical (the envelope matvec is row-independent per
    row; verified arm-to-arm on jw16). --exact-pack forces exact-S
    packs: the lean pair when minted, else the fat
    envpack_gu{S}/envpack_down{S} family (the ABBA arm).
    """
    dn_override = os.environ.get("QWEN4_DOWN_PACK")
    dn_over = _anec(base, dn_override) if dn_override else None
    if dn_override and not dn_over:
        raise SystemExit(f"QWEN4_DOWN_PACK={dn_override}: missing pack")
    gu_lean = _anec(base, f"envpack_guN{S}")
    dn_lean = _anec(base, f"envpack_downK{S}")
    if not exact_pack:
        if gu_lean and dn_lean:
            return S, gu_lean, dn_lean, False
        for r in LEAN_RUNGS:
            if S <= r <= max(144, 2 * S):
                gu = _anec(base, f"envpack_guN{r}")
                dn = _anec(base, f"envpack_downK{r}")
                if gu and dn:
                    return r, gu, dn, True
    gu = gu_lean or _anec(base, f"gu{S}") or _anec(base, f"envpack_gu{S}")
    dn = dn_over or dn_lean or _anec(base, f"down{S}") \
        or _anec(base, f"envpack_down{S}")
    if not gu or not dn:
        raise SystemExit(f"no pack for S={S} in {base}")
    return S, gu, dn, False


def parse_dispatch_flags(argv):
    """Resolve the dispatch flags. Pipelined double-buffered dispatch
    is the DEFAULT on the envelope arm (#803); --no-pipeline selects
    the serial ABBA arm. --matvec stays serial, but an explicit
    --pipeline together with --matvec is an error, not a silent serial
    run. --exact-pack forces the exact-S packs on the envelope arm (the
    ABBA arm against the default covering-lean-rung selection) and is
    likewise an error with --matvec."""
    matvec = "--matvec" in argv
    pipeline = "--pipeline" in argv
    no_pipeline = "--no-pipeline" in argv
    exact_pack = "--exact-pack" in argv
    if pipeline and no_pipeline:
        raise SystemExit("--pipeline and --no-pipeline are mutually exclusive")
    if pipeline and matvec:
        raise SystemExit("--pipeline covers the envelope arm only")
    if exact_pack and matvec:
        raise SystemExit("--exact-pack covers the envelope arm only")
    if not pipeline and not no_pipeline:
        pipeline = not matvec
    return matvec, pipeline, exact_pack


def main():
    if len(sys.argv) < 4:
        raise SystemExit(
            "usage: session_wide_block.py SESSION_BIN PACKS_DIR S "
            "[ROUNDS] [--matvec] [--pipeline] [--no-pipeline] "
            "[--exact-pack] [--weights DIR]")
    _session_bin = sys.argv[1]  # CLI compat: the block runs in-process
    base, s_arg = Path(sys.argv[2]), sys.argv[3]
    try:
        S = int(s_arg)
    except ValueError:
        raise SystemExit(f"S needs an integer, got {s_arg!r}") from None
    if S < 1:
        raise SystemExit(f"S must be >= 1, got {S}")
    # ROUNDS defaults only when it is absent or the next flag; "-1", "abc"
    # and "1.5" all used to pass isdigit()'s else-branch into rounds=20.
    if len(sys.argv) > 4 and not sys.argv[4].startswith("--"):
        try:
            rounds = int(sys.argv[4])
        except ValueError:
            raise SystemExit(f"ROUNDS needs an integer, got {sys.argv[4]!r}") from None
    else:
        rounds = 20
    if rounds < 1:
        raise SystemExit(f"rounds must be >= 1, got {rounds}")
    if "--weights" in sys.argv:
        wi = sys.argv.index("--weights") + 1
        if wi >= len(sys.argv):
            raise SystemExit("--weights needs a value")
        wdir = Path(sys.argv[wi])
    else:
        wdir = Path(".")
    matvec, pipeline, exact_pack = parse_dispatch_flags(sys.argv)
    rows, covering = S, False  # envelope arm sets these in pick_pack_rung
    # The submit workers and this thread hand work to each other; on one core the hand-offs are cheaper (host gap 49 to 21 us per
    # block on the base M1). Before any worker exists, so they inherit the mask. ANE_BLOCK_COLOCATE=0 turns it off.
    colocate_fast_cpu()

    wg = np.load(wdir / "gate.npy").astype(np.float64)
    wu = np.load(wdir / "up.npy").astype(np.float64)
    wd = np.load(wdir / "down.npy").astype(np.float64)

    rng = np.random.default_rng(3)
    x = rng.standard_normal((S, 2048))
    lut = silu_lut_f64()

    lock = open(LOCK, "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    stamps, dev = [], 0.0
    try:
        if matvec:
            if S % 64:
                raise SystemExit("--matvec needs S a multiple of 64")
            progs = {}
            for nm in ("gate64a", "gate64b", "up64a", "up64b",
                       "down64a", "down64b"):
                progs[nm] = Prog(base / f"mvpack_{nm}/out/program-0.anec")
            ins = {nm: progs[nm].src_view(0, (64, 1024))
                   for nm in ("gate64a", "gate64b", "up64a", "up64b")}
            outs = {nm: progs[nm].dst_view(0, (64, 512))
                    for nm in ("gate64a", "gate64b", "up64a", "up64b")}
            dins = {nm: progs[nm].src_view(0, (64, 512))
                    for nm in ("down64a", "down64b")}
            douts = {nm: progs[nm].dst_view(0, (64, 1024))
                     for nm in ("down64a", "down64b")}
            # x is fixed for the whole run: stage each group's two
            # f16 halves once and only the surface writes stay per
            # block.
            ngrp = S // 64
            xg = [(np.ascontiguousarray(x[g * 64:(g + 1) * 64, :1024]
                                        .astype("<f2")),
                   np.ascontiguousarray(x[g * 64:(g + 1) * 64, 1024:]
                                        .astype("<f2")))
                  for g in range(ngrp)]
            for _ in range(3):
                ins["gate64a"][:] = xg[0][0]
                progs["gate64a"].exec_only()
            t_start = time.time()
            for _ in range(rounds):
                t0 = time.time()
                y = np.empty((S, 2048), np.float64)
                for grp in range(ngrp):
                    rows = slice(grp * 64, (grp + 1) * 64)
                    ins["gate64a"][:] = xg[grp][0]
                    ins["up64a"][:] = xg[grp][0]
                    ins["gate64b"][:] = xg[grp][1]
                    ins["up64b"][:] = xg[grp][1]
                    dev += progs["gate64a"].exec_only()
                    dev += progs["gate64b"].exec_only()
                    dev += progs["up64a"].exec_only()
                    dev += progs["up64b"].exec_only()
                    # fp16 partial fold, then the bit-identical fp64
                    # silu*mul via the LUT (see silu_lut_f64) and the
                    # f16 store straight into the down input maps.
                    g = outs["gate64a"] + outs["gate64b"]
                    u = outs["up64a"] + outs["up64b"]
                    h = (np.take(lut, g.view(np.uint16))
                         * u.astype(np.float64))
                    dins["down64a"][:] = h
                    dins["down64b"][:] = h
                    dev += progs["down64a"].exec_only()
                    dev += progs["down64b"].exec_only()
                    y[rows, :1024] = douts["down64a"]
                    y[rows, 1024:] = douts["down64b"]
                stamps.append((time.time() - t0) * 1000)
            wall_ms = (time.time() - t_start) * 1000
        else:
            # Covering-lean-rung dispatch (default): S rows on the
            # smallest covering lean rung when the exact-S lean pair is
            # not minted -- zero-padded tail rows, first S output rows
            # bit-identical (row-independent envelope matvec). The
            # lean guN/downK pair carries ~6 MB of constants vs the fat
            # envpack_gu{S}/envpack_down{S} 16 MB padded floor, and the
            # padded-weight DMA stream -- not compute -- is ~0.6 ms of
            # each fat eval. --exact-pack selects the exact-S packs (the
            # ABBA arm).
            rows, gu_path, dn_path, covering = pick_pack_rung(
                base, S, exact_pack)
            sig = np.empty((rows, 512), np.float64)
            u64 = np.empty((rows, 512), np.float64)
            # Built before the pipeline split so the serial arm can fill
            # its gu input from the same padded buffer (pad rows zero).
            x_pad = np.zeros((rows, 2048), "<f2")
            x_pad[:S] = x.astype("<f2")
            if pipeline:
                # Double-buffered dispatch: gu_{i+1} is submitted on the
                # second gu Prog's surfaces while the device still holds
                # dn_{i-1} + the queued gu_{i+1}, so block i's host
                # bridge overlaps device work. Submit order
                # gu0,gu1,dn0,gu2,dn1,... serializes on-device the same
                # way -- dn_{i-2} precedes gu_i there, so its buffer is
                # free to re-bridge once gu_i completes (still waited on
                # explicitly). BIT-identical: same execs, same surfaces,
                # same bridge -- only the submit timing changes.
                # The four programs ride one fd and name each other's
                # buffers (ane_resident_link): the driver would otherwise
                # take every buffer a job does not name out of the DART and
                # put the next job's back, on every switch.
                # QWEN4_ANE_RESIDENT=0 is the old arm.
                guW = [SubmitWorker(gu_path)]
                root = guW[0].prog if resident_enabled() else None
                guW.append(SubmitWorker(gu_path, share=root))
                dnW = [SubmitWorker(dn_path, share=root),
                       SubmitWorker(dn_path, share=root)]
                link_resident([w.prog for w in guW + dnW])
                gu_outs, dn_ins, dn_outs = [], [], []
                for w in guW:
                    iv = w.prog.src_view(0, (rows, 2048))
                    iv[:] = x_pad
                    for wdt in (2048, 1024):
                        try:
                            ov = w.prog.dst_view(0, (rows, wdt))
                            break
                        except ValueError:
                            continue
                    gu_outs.append(ov)
                for w in dnW:
                    for wdt in (512, 2048):
                        try:
                            iv = w.prog.src_view(0, (rows, wdt))
                            break
                        except ValueError:
                            continue
                    iv[:] = 0  # pad cols and pad rows stay zero
                    dn_ins.append(iv)
                    dn_outs.append(w.prog.dst_view(0, (rows, 2048)))
                bridge = _load_lut_bridge("lut_swiglu_bridge_f64")
                bsym, bstrided = select_bridge(bridge, gu_outs[0].shape[1])
                if bsym is None:
                    bridge = None
                br = bridge_rows(rows, S)
                for w in guW + dnW:  # warm all four surfaces
                    w.prog.exec_only()
                guW[0].submit()
                guW[1].submit()
                t0 = time.time()
                prev = t0
                for i in range(rounds):
                    s = i % 2
                    dev += guW[s].wait()
                    if i >= 2:
                        dev += dnW[s].wait()
                    if bridge is not None:
                        run_bridge(bridge, bsym, bstrided, gu_outs[s], lut,
                                   dn_ins[s], br)
                    else:
                        np.take(lut, gu_outs[s][:br, :512].view(np.uint16),
                                out=sig[:br])
                        np.copyto(u64[:br], gu_outs[s][:br, 512:1024])
                        np.multiply(sig[:br], u64[:br],
                                    out=dn_ins[s][:br, :512])
                    dnW[s].submit()
                    guW[s].submit()
                    now = time.time()
                    stamps.append((now - prev) * 1000)
                    prev = now
                dev += dnW[0].wait() + dnW[1].wait()
                wall_ms = (time.time() - t0) * 1000
                y = np.array(dn_outs[(rounds - 1) % 2][:S])
                for w in reversed(guW + dnW):  # the shared fd's owner last
                    w.free()
            else:
                gu = Prog(gu_path)
                dn = Prog(dn_path, share=gu)
                link_resident([gu, dn])
                gu_in = gu.src_view(0, (rows, 2048))
                for w in (2048, 1024):
                    try:
                        gu_out = gu.dst_view(0, (rows, w))
                        break
                    except ValueError:
                        continue
                for w in (512, 2048):
                    try:
                        dn_in = dn.src_view(0, (rows, w))
                        break
                    except ValueError:
                        continue
                dn_out = dn.dst_view(0, (rows, 2048))
                gu_in[:] = x_pad  # pad rows stay zero for every block
                dn_in[:] = 0  # pad cols and pad rows stay zero
                bridge = _load_lut_bridge("lut_swiglu_bridge_f64")
                bsym, bstrided = select_bridge(bridge, gu_out.shape[1])
                if bsym is None:
                    bridge = None
                br = bridge_rows(rows, S)
                for _ in range(3):
                    gu.exec_only()
                    dn.exec_only()
                t_start = time.time()
                for _ in range(rounds):
                    t0 = time.time()
                    dev += gu.exec_only()
                    if bridge is not None:
                        run_bridge(bridge, bsym, bstrided, gu_out, lut,
                                   dn_in, br)
                    else:
                        np.take(lut, gu_out[:br, :512].view(np.uint16),
                                out=sig[:br])
                        np.copyto(u64[:br], gu_out[:br, 512:1024])
                        np.multiply(sig[:br], u64[:br], out=dn_in[:br, :512])
                    dev += dn.exec_only()
                    stamps.append((time.time() - t0) * 1000)
                wall_ms = (time.time() - t_start) * 1000
                y = np.array(dn_out[:S])
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()

    dump = os.environ.get("QWEN4_DUMP_Y")
    if dump:
        np.save(dump, y)
    orc = (silu(x @ wg.T) * (x @ wu.T)) @ wd.T
    d = np.abs(y.astype(np.float64) - orc).max() \
        if y.ndim == 2 else np.abs(y - orc).max()
    med = sorted(stamps)[len(stamps) // 2]
    # Same statistic on every arm: total wall / rounds (round mean),
    # plus the per-round median. ABBA compares these across arms.
    mean_ms = wall_ms / rounds
    rung = ""
    if not matvec:
        rung = (f" [lean rung {rows}, {rows - S} pad rows]" if covering
                else f" [pack rung {rows}]")
    print(f"S={S}{rung}: total wall {wall_ms:.2f} ms / {rounds} rounds = "
          f"{mean_ms:.2f} ms mean ({mean_ms / S * 1000:.1f} us/token, "
          f"{S * 1000 / mean_ms:.0f} tok/s); median block {med:.2f} ms; "
          f"device-sum {dev * 1000 / rounds:.3f} ms/block")
    ok = d < 0.05
    print(f"block vs fp64 oracle maxdiff: {d:.4g} "
          + ("PARITY-OK" if ok else "PARITY-FAIL"))
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
