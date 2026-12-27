#!/usr/bin/env python3
"""Batch-K verify on H13 (M1 Max): K candidate rows through the Qwen4
shared-expert MLP as ONE envelope-block pass vs K serial strided passes.

Arms:
  serial : K x (strided {512}-tile 12-program chained block), per-candidate
           cost = median block wall (measured externally via session_mlp.py).
  batched: rows packed into S-row envelope programs (envpack_*{S};
           4th positional arg selects the envelope row count, or "auto"
           -- the default -- to pick the smallest minted rung covering
           K), 3 CALLs total -> per-candidate = wall/K. The lean
           constant-folded guN{S}/downK{S} pair is preferred and is
           parity-verified at S in {144..512} and {1024, 2048}; S=144 is the
           envelope floor (mil-hwxc's apple-parity-matvec table starts
           at 144 rows), the fat envpack_{gu,down}{64,128} rungs are
           the fallback for hosts without the lean packs.
  pipelined (5th arg): same block, but double-buffered gu/down Prog
           pairs + one submit thread each keep gu_{i+1} queued on the
           device while the host runs block i's silu*mul bridge, so the
           bridge hides under execs instead of idling the engine. On
           ABI 1 (h13) concurrent exec ioctls queue in the driver and
           serialize on the engine -- SUBMIT_SYNC returns with its
           out-fence already signaled, so worker threads are the only
           async submit mechanism. Wall per block approaches the
           device-sum floor.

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

Host bridge (w7s): silu*mul runs as TWO passes instead of six. fp16
has only 65536 bit patterns, so silu is precomputed once into a 256 KB
f32 LUT indexed by the raw f16 bits -- per block the bridge is one
np.take gather plus the f32 x f16 multiply that stores straight into
down's input map. LUT[v] is built with the same ufunc chain
(v / (1 + exp(-v)) in fp32) the inline version ran per element, so the
values are bit-identical (NaN/inf inputs included); parity vs the fp64
oracle is unchanged.
"""
import ctypes, fcntl, json, os, subprocess, sys, time
from pathlib import Path
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ane_direct import Prog, SubmitWorker


def _load_lut_bridge(symbol):
    """Fused single-pass C bridge (lut_bridge.c), bit-identical to the
    numpy LUT chain it replaces. QWEN4_BRIDGE=numpy forces the numpy
    path for A/B."""
    src, so = HERE / "lut_bridge.c", HERE / "lut_bridge.so"
    if os.environ.get("QWEN4_BRIDGE") == "numpy":
        return None
    if not so.exists() or so.stat().st_mtime < src.stat().st_mtime:
        try:
            subprocess.run(
                [os.environ.get("CC", "cc"), "-O3", "-mcpu=native",
                 "-shared", "-fPIC", "-o", str(so), str(src)],
                check=True, capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        lib = ctypes.CDLL(str(so))
        getattr(lib, symbol).argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_long, ctypes.c_long]
        return lib
    except (OSError, AttributeError):
        return None

def parse_rounds(raw):
    """QWEN4_ROUNDS as a positive integer: 0 divides dev*1000/ROUNDS by
    itself, and a non-positive count runs the loop zero times so
    sorted(stamps)[len//2] indexes an empty list — a crash the receipt
    never names."""
    try:
        n = int(raw)
    except (TypeError, ValueError):
        sys.exit(f"QWEN4_ROUNDS={raw!r} is not an integer")
    if n < 1:
        sys.exit(f"QWEN4_ROUNDS={n} is not a positive round count")
    return n


QA = Path.home() / "qwen4-ane"
LOCK = "/var/tmp/ane-run.lock"
S = 16
ROUNDS = parse_rounds(os.environ.get("QWEN4_ROUNDS", "24"))


def silu(v):
    return v / (1.0 + np.exp(-v))


def check_k_positive(k):
    """A candidate count of 0 divides by itself in us_per_candidate,
    and a negative one slices y[:K] / orc[:K] into a different (and
    still parity-passing) row set - a valid-looking receipt on the
    wrong candidates."""
    if k < 1:
        sys.exit(f"K={k} is not a positive candidate count")


def pick_envelope_s(k, base):
    """Smallest minted envelope rung that covers k rows, or None.
    The lean constant-folded guN/downK pairs are probed first: at
    every coverage they beat the fat envpack_gu/envpack_down family
    (S=144 lean ~1.12 ms/block vs S=128 fat ~1.48 ms on jw16), so a
    covering lean rung is the fastest batched choice regardless of
    padding. Fat rungs remain for hosts that never minted guN/downK,
    and stop at 128: the fat S >= 256 packs produced wrong outputs on
    T6001 ABI-1 (K=1 already diverges at maxdiff ~0.92).
    """
    for s in (144, 160, 176, 192, 224, 256, 512, 1024, 2048):
        if s >= k and (base / f"envpack_guN{s}/out/program-0.anec").exists() \
                and (base / f"envpack_downK{s}/out/program-0.anec").exists():
            return s
    for s in (64, 128):
        if s >= k and (base / f"envpack_gu{s}/out/program-0.anec").exists() \
                and (base / f"envpack_down{s}/out/program-0.anec").exists():
            return s
    return None


def gu_pack_path(base, s):
    """The fused gate|up envelope program for an S=s row batch: the
    lean guN family first, as pick_envelope_s and the downK-first down
    loader assume, else the fat envpack_gu{s}. The guN family is the
    same fused gate|up projection built with the leaner multi-TD
    envelope table (envpack_guN256 runs S=256 at ~half the exec wall
    of two envpack_gu128 runs; its first-128-row output is
    bit-identical to envpack_gu128)."""
    lean = base / f"envpack_guN{s}/out/program-0.anec"
    return lean if lean.exists() else base / f"envpack_gu{s}/out/program-0.anec"


def main():
    global S
    try:
        K = int(sys.argv[1]) if len(sys.argv) > 1 else 8
    except ValueError:
        sys.exit(f"K must be an integer candidate count, got {sys.argv[1]!r}")
    base = Path(sys.argv[2]) if len(sys.argv) > 2 else QA
    wdir = Path(sys.argv[3]) if len(sys.argv) > 3 else QA
    if len(sys.argv) > 4 and sys.argv[4] != "auto":
        try:
            S = int(sys.argv[4])
        except ValueError:
            sys.exit(f"S must be an integer envelope row count, got {sys.argv[4]!r}")
    else:
        S = pick_envelope_s(K, base)
        if S is None:
            sys.exit(f"no minted envelope pack pair covers K={K} under {base}")
    if K > S:
        sys.exit(f"K={K} exceeds envelope rows S={S}; pass a larger S or auto")
    check_k_positive(K)
    mode = sys.argv[5] if len(sys.argv) > 5 else "batched"
    if mode not in ("batched", "pipelined"):
        sys.exit(f"arm must be 'batched' or 'pipelined', got {mode}")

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
    gu_path = gu_pack_path(base, S)

    dn_path = base / f"envpack_down{S}/out/program-0.anec"
    dnk_path = base / f"envpack_downK{S}/out/program-0.anec"
    dn_override = os.environ.get("QWEN4_DOWN_PACK")
    if dn_override:
        p = base / dn_override / "out/program-0.anec"
        if not p.exists():
            sys.exit(f"QWEN4_DOWN_PACK={dn_override}: missing {p}")
        dn_specs = [(0, S, p)]
    elif dnk_path.exists():
        # Compact-input down envelope: [S,512] -> [S,2048], no padded
        # input surface -- ~2.1 MB krn vs ~8.4 MB.
        dn_specs = [(0, S, dnk_path)]
    elif dn_path.exists():
        dn_specs = [(0, S, dn_path)]
    elif S % 128 == 0:
        # No single-exec down envelope at this S: tile the projection
        # with the 128-row pack (row-independent matmul, so 128-row
        # chunks of the same product give bit-identical rows).
        dn_specs = [(r, 128, base / "envpack_down128/out/program-0.anec")
                    for r in range(0, S, 128)]
    else:
        sys.exit(f"no envpack_down{S} pack; S={S} not tileable by 128")

    # silu as a gather: the f16 input has only 2**16 bit patterns, so
    # v / (1 + exp(-v)) is tabled once in fp32 over every pattern.
    # Bit-identical to the inline ufunc chain (same ops, same inputs --
    # including NaN and inf patterns), and replaces five strided ufunc
    # passes plus an astype with one gather.
    _bits = np.arange(65536, dtype=np.uint16)
    _g = _bits.view("<f2").astype(np.float32)
    sig_lut = _g.copy()
    # NaN/inf/denormal patterns produce NaN/inf entries -- wanted: the
    # LUT mirrors the ufunc chain on every possible input, including
    # the non-finite ones.
    with np.errstate(all="ignore"):
        np.negative(_g, out=sig_lut)
        np.exp(sig_lut, out=sig_lut)
        np.add(sig_lut, 1.0, out=sig_lut)
        np.divide(_g, sig_lut, out=sig_lut)
    del _bits, _g
    sig = np.empty((S, 512), np.float32)
    bridge = _load_lut_bridge("lut_swiglu_bridge_f32")
    stamps, dev, y = [], 0.0, None
    gu, dn_tiles, guW, dnW = None, [], [], []
    try:
        if mode == "pipelined":
            # Double-buffered dispatch: gu_{i+1} is submitted (on the
            # other gu Prog's surfaces) while the device still holds
            # dn_{i-1} + the queued gu_{i+1}; the host bridge for block
            # i then overlaps device work instead of idling the engine.
            # Submit order gu0,gu1,dn0,gu2,dn1,... serializes on-device
            # the same way -- dn_{i-2} precedes gu_i in that order, so
            # its dn buffer is free to re-bridge once gu_i completes
            # (waited on explicitly as well). Requires one full-S down
            # tile; multi-tile fallbacks stay on the batched arm.
            #
            # SCOPE: the overlap exists only because consecutive blocks
            # here are independent -- every round re-runs the same block
            # on the same resident input, so gu_{i+1} never needs
            # dn_i's output. In a dependent chain (block i+1's input is
            # block i's output, e.g. the next layer or the next verify
            # step of one sequence) gu_{i+1} cannot be submitted before
            # dn_i completes and the bridge, and this arm hides nothing.
            # The measured gain applies where independent next blocks
            # exist: concurrent sequences/batches/sessions sharing the
            # resident weights, or pipelined verify candidates.
            if len(dn_specs) != 1 or dn_specs[0][0] != 0 \
                    or dn_specs[0][1] != S:
                sys.exit("pipelined arm needs a single full-S down tile")
            guW = [SubmitWorker(gu_path), SubmitWorker(gu_path)]
            dnW = [SubmitWorker(dn_specs[0][2]),
                   SubmitWorker(dn_specs[0][2])]
            gu_outs, dn_ins, dn_outs = [], [], []
            for w in guW:
                iv = w.prog.src_view(0, (S, 2048))
                iv[:] = np.ascontiguousarray(x_pad.astype("<f2"))
                for wdt in (2048, 1024):
                    try:
                        ov = w.prog.dst_view(0, (S, wdt))
                        break
                    except ValueError:
                        continue
                gu_outs.append(ov)
            for w in dnW:
                for wdt in (512, 2048):
                    try:
                        iv = w.prog.src_view(0, (S, wdt))
                        break
                    except ValueError:
                        continue
                iv[:] = 0
                dn_ins.append(iv)
                dn_outs.append(w.prog.dst_view(0, (S, 2048)))
            if gu_outs[0].shape[1] != 1024:
                bridge = None
            for w in guW + dnW:  # warm all four surfaces
                w.prog.exec_only()
            guW[0].submit()
            guW[1].submit()
            t0 = time.time()
            for i in range(ROUNDS):
                s = i % 2
                dev += guW[s].wait()
                if i >= 2:
                    dev += dnW[s].wait()
                if bridge is not None:
                    bridge.lut_swiglu_bridge_f32(
                        ctypes.c_void_p(gu_outs[s].ctypes.data),
                        sig_lut.ctypes.data,
                        ctypes.c_void_p(dn_ins[s].ctypes.data),
                        S, dn_ins[s].strides[0] // 2)
                else:
                    np.take(sig_lut,
                            gu_outs[s][:, :512].view(np.uint16), out=sig)
                    np.multiply(sig, gu_outs[s][:, 512:1024],
                                out=dn_ins[s][:, :512])
                dnW[s].submit()
                guW[s].submit()
            dev += dnW[0].wait() + dnW[1].wait()
            stamps = [(time.time() - t0) * 1000 / ROUNDS] * ROUNDS
            y = np.array(dn_outs[(ROUNDS - 1) % 2][:, :512])
            n_down = 1
        else:
            # Mapped surfaces: gu input is written once and re-read by
            # every exec (the device does not clobber its input); each
            # down tile's input gets its rows of the silu*mul product
            # stored straight into its map each block.
            gu = Prog(gu_path)
            gu_in = gu.src_view(0, (S, 2048))
            for w in (2048, 1024):
                try:
                    gu_out = gu.dst_view(0, (S, w))
                    break
                except ValueError:
                    continue
            dn_tiles = []
            for r0, rows, path in dn_specs:
                p = Prog(path)
                for w in (512, 2048):
                    try:
                        iv = p.src_view(0, (rows, w))
                        break
                    except ValueError:
                        continue
                iv[:] = 0
                dn_tiles.append(
                    (r0, rows, p, iv, p.dst_view(0, (rows, 2048))))
            gu_in[:] = np.ascontiguousarray(x_pad.astype("<f2"))
            if gu_out.shape[1] != 1024:
                bridge = None
            for _ in range(3):  # warm
                gu.exec_only()
                for _, _, p, _, _ in dn_tiles:
                    p.exec_only()
            for _ in range(ROUNDS):
                t0 = time.time()
                dev += gu.exec_only()
                if bridge is None:
                    np.take(sig_lut,
                            gu_out[:, :512].view(np.uint16), out=sig)
                for r0, rows, p, iv, _ in dn_tiles:
                    if bridge is not None:
                        bridge.lut_swiglu_bridge_f32(
                            ctypes.c_void_p(gu_out.ctypes.data + r0 * 2048),
                            sig_lut.ctypes.data,
                            ctypes.c_void_p(iv.ctypes.data),
                            rows, iv.strides[0] // 2)
                    else:
                        np.multiply(sig[r0:r0 + rows],
                                    gu_out[r0:r0 + rows, 512:1024],
                                    out=iv[:, :512])
                    dev += p.exec_only()
                stamps.append((time.time() - t0) * 1000)
            y = np.concatenate([np.array(ov[:, :512])
                                for _, _, _, _, ov in dn_tiles])
            n_down = len(dn_tiles)
    finally:
        for w in guW + dnW:
            w.free()
        if gu is not None:
            gu.free()
        for _, _, p, _, _ in dn_tiles:
            p.free()
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()

    orc = (silu(x_pad @ wg.T) * (x_pad @ wu.T)) @ wd.T
    d = np.abs(y.astype(np.float64) - orc[:, :512]).max()
    dK = np.abs(y[:K].astype(np.float64)
                - orc[:K, :512]).max()
    med = sorted(stamps)[len(stamps) // 2]
    out = {
        "arm": mode, "K": K, "S": S, "rounds": ROUNDS,
        "gu_pack": gu_path.parent.parent.name,
        "down_tiles": n_down,
        "device_sum_ms_per_block": dev * 1000 / ROUNDS,
        "us_per_candidate": med / K * 1000,
        "maxdiff_fp64_all": float(d), "maxdiff_fp64_realrows": float(dK),
        "parity": "PARITY-OK" if dK < 0.05 else "PARITY-FAIL",
    }
    if mode == "pipelined":
        # stamps are total wall / rounds -- a round mean that includes
        # pipeline fill + drain, not a per-block median.
        out["mean_block_ms_over_rounds"] = med
        out["block_ms_stat"] = "mean over rounds (total wall / rounds; " \
            "includes pipeline fill + drain)"
    else:
        out["median_block_ms"] = med
        out["min_block_ms"] = min(stamps)
        out["block_ms_stat"] = "median of per-block wall stamps"
    print(json.dumps(out, indent=2))
    out_path = Path(f"/tmp/rsi1-batched-S{S}-K{K}.json")
    out_path.write_text(json.dumps(out) + "\n")
    if out["parity"] != "PARITY-OK":
        sys.exit(1)


if __name__ == "__main__":
    main()
