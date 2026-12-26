#!/usr/bin/env python3
"""PLAN-wired batched prefill for the Qwen4 MLP block: S tokens run
through S independent copies of the 20-program MLP block, every
intra-block edge wired as a LINK borrow by one ANCP plan image per row
(same wiring session_mlp_plan.py emits for its blocks).

Why per-row chains and not the S-token batched packs mil-hwxc can
emit for [S,2048] inputs: a batched pack's add programs consume whole
[S,512] partial planes (tile 262144 B) while each (row,chunk) matvec
produces a [1,512] row (tile 32768 B) -- a LINK borrow requires equal
tile_bytes, and the ANCP binding model has no sub-surface offsets, so
the batched adds cannot be plan-wired today. The per-row form reuses
the dimension-true packs and the proven borrow path exactly: each row
is one 20-program graph, kernel-side byte-identical anec loads dedup
to one device program set, and all 20*S intermediates stay on-device.

Row independence also removes the multi-block driver's block seams:
every row carries its own eight 32768-byte x tiles on the wire (gate
slices then up slices) and answers its four 32768-byte product tiles.

Session-name cap: one session holds <=250 names (--max-progs), so a
batch of more than 12 rows gets one resident session per 12-row span
(spans are independent -- no boundary tiles cross the pipe).

Envelope fast path (default on): any --rows is partitioned into the
envelope family {64,128,144,...,512,1024,2048} (64/128 come from the
r2rb small-subset, mil-hwx-compiler #115; the rest are multi-TD) by
the wall-aware
envelope_partition -- total device time plus the exposed host tail
of the trailing block -- over the sizes found on disk via
envelope_plan (a missing size degrades to smaller blocks, not to
the chain), and when the mil-hwxc subset packs
envpack_guN<S> + envpack_downK<S> for those sizes are found
(searched under --pack-base, $ANE_ENVELOPE_PACKS, BASE_DIR, then
/tmp), each block runs as two evals through the ane_direct ctypes
binding -- guN x[S,2048] -> [S,1024] (gate|up), host fp32 silu*mul
-> [S,512], downK -> [S,2048] -- at ~5-6 us/token instead of ~1.4
ms/token. --no-envelope forces the per-row chain path.

Usage:
    session_prefill.py SESSION_BIN BASE_DIR X_NPY [--rows S]
        [--rounds N] [--layers L] [--plan-dir DIR] [--max-progs N]
        [--oracle WEIGHTS_DIR] [--stamps FILE] [--save-out PATH]
        [--pack-base DIR] [--no-envelope] [--cpu] [--gpu]

BASE_DIR holds mm_gate/ mm_up/ silu_mul/ mm_down/ pack dirs (the v2
dimension-true packs). X_NPY is [S,2048] fp16/fp32 or a single [2048]
row broadcast to all S rows. --oracle computes the fp64 reference
y <- Wd @ (silu(Wg @ x) * (Wu @ x)) per row from gate/up/down.npy.
--cpu times the same S-token block in numpy fp32; --gpu times it in
MLX fp32 when mlx is importable.
"""
import atexit
import ctypes
import fcntl
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import session_mlp
import session_mlp_plan

try:
    from ane_direct import Prog, link_resident  # needs libane.so on this host
except OSError:                          # no libane -> chain path only
    Prog = link_resident = None

STRIDE = 32
TILE_BYTES = 32768
PACKS = session_mlp.PACKS
pack = session_mlp.pack
block_image = session_mlp_plan.block_image
ROWS_PER_SESSION = 12                     # 240 names <= 250-name table
# Row counts whose envelope packs are emitted by mil-hwx-compiler's
# multi-TD subsetter and verified PARITY-OK on m1max-host via block_direct.py.
ENVELOPE_ROWS = frozenset((32, 64, 96, 128, 144, 160, 176, 192, 224, 256, 512,
                            1024, 2048))
# Pack search roots after --pack-base and $ANE_ENVELOPE_PACKS; tests
# patch this to () so ambient packs cannot leak into assertions.
PACK_FALLBACK_ROOTS = ("/tmp",)


# gu+dn device time per envelope block family, in ms, measured as
# the marginal cost of one block inside a partition (median device
# time of an [f,f] two-block pass, halved) on the 2026-12-21
# m1max-host sweep with all weights restored. The earlier table's
# 512..2048 entries were captured while the megatile packs ran
# degraded (missing weights.bin skipped them into per-row chains)
# and overstated their cost ~2x, so the planner preferred 256-chains
# that measure 15-68% slower; the lean entries are also re-based to
# marginal cost (they previously carried solo device incl. the host
# tail, which the tail terms below then double-counted).
_DEV_MS = {32: 0.57, 64: 0.57, 96: 0.585, 128: 0.615, 144: 0.715,
           160: 0.72, 176: 0.735, 192: 0.695, 224: 0.745, 256: 0.645,
           512: 1.07, 1024: 1.64, 2048: 1.9}
# Host bridge + renorm cost per row, in ms. For a lone block it is
# exposed on the FULL block including padding (a padded exec still
# drains through the host path); for a trailing block it is exposed
# on the real rows it serves. The 2026-12-21 re-sweep measured the
# pipelined tail at ~0.0007-0.0008/row -- barely below the solo
# tail, so the discount over _TAIL_SOLO is small: prefix blocks do
# NOT hide most of a large trailer's host work.
_TAIL_SOLO_MS_PER_ROW = 0.0008
_TAIL_PIPE_MS_PER_ROW = 0.0006


def _dev_ms(fam):
    return _DEV_MS.get(fam, _DEV_MS[512] * fam / 512)


def envelope_partition(rows, fams):
    """Partition rows over fams minimizing estimated wall time:
    total device time of the cover plus the host tail of the last
    block (its bridge+renorm cannot hide behind a following exec).
    Pipelining hides the rest, so with more than one block only the
    trailing block's real rows pay the tail; a lone block pays it on
    every row. The trailing fam may itself reach past rows -- a
    cheap prefix block then still beats the lone block whenever the
    pipelined tail it buys is smaller than the solo one. Returns the
    block sizes in run order, [] if no cover exists."""
    fams = sorted(fams)
    if not fams:
        return []
    INF = float("inf")
    exact = [INF] * (rows + 1)   # s -> min device ms summing to s
    pick = [None] * (rows + 1)
    exact[0] = 0.0
    for s in range(1, rows + 1):
        for f in fams:
            if f <= s and exact[s - f] < INF and \
                    exact[s - f] + _dev_ms(f) < exact[s]:
                exact[s] = exact[s - f] + _dev_ms(f)
                pick[s] = f

    def cover(s):
        out = []
        while s > 0:
            f = pick[s]
            out.append(f)
            s -= f
        return out

    best_cost, best = INF, None
    for last in fams:
        d = _dev_ms(last)
        if last >= rows:                       # lone padded block
            cand = d + _TAIL_SOLO_MS_PER_ROW * last
            if cand < best_cost:
                best_cost, best = cand, [last]
        # Multi-block: prefix blocks sum s < rows (all real), the
        # trailing block serves the remaining rows - s <= last.
        for s in range(max(1, rows - last), rows):
            if exact[s] >= INF:
                continue
            cand = exact[s] + d + _TAIL_PIPE_MS_PER_ROW * (rows - s)
            if cand < best_cost:
                best_cost, best = cand, cover(s) + [last]
    return best or []


def _pack_rows(prog):
    try:
        return prog["inputs"][0]["shape"][0]
    except (KeyError, IndexError, TypeError):
        return -1


def _pack_weights_ok(pack_dir, want):
    try:
        with open(os.path.join(pack_dir, "model", "weights.bin"),
                  "rb") as f:
            return f.read()[88:] == want.tobytes()
    except OSError:
        return False


def weights_dir(*cands):
    for c in cands:
        if c and all(os.path.exists(os.path.join(c, n))
                     for n in ("gate.npy", "up.npy", "down.npy")):
            return c
    return None


def expected_payloads(wdir):
    """The fp16 bytes each envelope pack's model/weights.bin must
    carry, rebuilt from the reference npy weights: guN is gate rows
    then up rows ([1024,2048] row-major), downK is down ([2048,512]
    row-major) -- byte-exact, verified against the emitted packs."""
    g16 = np.load(os.path.join(wdir, "gate.npy")).astype("<f2")
    u16 = np.load(os.path.join(wdir, "up.npy")).astype("<f2")
    d16 = np.load(os.path.join(wdir, "down.npy")).astype("<f2")
    return {"envpack_guN": np.concatenate((g16, u16), axis=0),
            "envpack_downK": d16}


def envelope_packs(rows, pack_base, base, expect=None):
    """(gu, down) .anec paths for rows, or None: the subset packs
    emitted by mil-hwx-compiler's envelope-subset synthesis. A pack
    dir whose manifest lists more than one program is a slicer
    fallback, not an envelope subset, and a pack whose declared input
    rows do not match --rows cannot serve this batch -- both are
    skipped. expect maps a pack-dir prefix to the fp16 payload its
    model/weights.bin must carry (expected_payloads); a pack whose
    constants do not match the reference weights is skipped too, so
    stale packs in fallback roots cannot silently run."""
    roots = ([pack_base] if pack_base else []) + \
        [os.environ.get("ANE_ENVELOPE_PACKS"), base] + \
        list(PACK_FALLBACK_ROOTS)
    for root in roots:
        if not root:
            continue
        pair = []
        for name in (f"envpack_guN{rows}", f"envpack_downK{rows}"):
            od = os.path.join(root, name, "out")
            try:
                with open(os.path.join(od, "manifest.json")) as mf:
                    progs = json.load(mf)["programs"]
            except (OSError, KeyError, ValueError):
                break
            anec = os.path.join(od, "program-0.anec")
            if (len(progs) != 1 or not os.path.exists(anec)
                    or _pack_rows(progs[0]) != rows):
                break
            prefix = name[:-len(str(rows))]
            if (expect is not None
                    and not _pack_weights_ok(
                        os.path.join(root, name), expect[prefix])):
                break
            pair.append(anec)
        if len(pair) == 2:
            return tuple(pair)
    return None


def envelope_plan(rows, pack_base, base, expect=None):
    """(env, blocks) for rows using only pack sizes on disk, or
    (None, None): probe every ENVELOPE_ROWS size for a usable pack,
    then partition rows over the sizes found. A missing pack
    degrades to smaller available blocks (a host with only
    envpack_*512 packs runs rows 1024 as [512, 512]), never to the
    per-row chain while any usable size remains."""
    avail = {}
    for s in sorted(ENVELOPE_ROWS):
        pair = envelope_packs(s, pack_base, base, expect)
        if pair is not None:
            avail[s] = pair
    blocks = envelope_partition(rows, sorted(avail))
    if not blocks:
        return None, None
    return {s: avail[s] for s in set(blocks)}, blocks


def rms_norm(y):
    """Per-row unit-RMS rescale applied between chained layers --
    mirrors the RMSNorm preceding every real shared-expert block and
    keeps --layers feedback in-range (raw products contract to ~0
    within a few layers, which would make parity vacuous)."""
    y32 = y.astype(np.float32)
    y32 /= np.sqrt((y32 * y32).mean(axis=1, keepdims=True) + 1e-6)
    return y32.astype(y.dtype)


def _load_bridge(name, symbol):
    """Compile (once, to /tmp/<name>_<uid>.so) and load a NEON bridge
    library; <NAME>_SO overrides the path, "off" disables. None when
    the host cannot build or load it."""
    override = os.environ.get(f"{name.upper()}_SO")
    if override == "off":
        return None
    so = override or os.path.join(
        tempfile.gettempdir(), f"{name}_{os.getuid()}.so")
    if not os.path.exists(so):
        src = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), f"{name}.c")
        cc = shutil.which("cc")
        if cc and os.path.exists(src):
            try:
                subprocess.run(
                    [cc, "-O3", "-mcpu=native", "-shared", "-fPIC",
                     "-o", so, src],
                    check=True, capture_output=True, timeout=60)
            except (OSError, subprocess.SubprocessError):
                pass
    try:
        lib = ctypes.CDLL(so)
        getattr(lib, symbol).argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long]
        return lib
    except (OSError, AttributeError):
        return None


def _load_swiglu_bridge():
    return _load_bridge("swiglu_bridge", "swiglu_bridge_fp16")


def _load_rmsnorm_bridge():
    return _load_bridge("rmsnorm_bridge", "rmsnorm_bridge_fp16")


def envelope_run(packs, xs, rows, rounds, layers, sizes=None):
    """xs [rows,2048] runs partitioned into envelope blocks
    (envelope_partition over the loaded pack sizes, or the caller's
    chosen --sizes); each block
    is two evals through the direct
    libane binding (tools/qwen4/ane_direct.py): guN x[S,2048] ->
    [S,1024] holding gate in [:, :512] and up in [:, 512:], a
    silu*mul bridge into [S,512], then downK -> products [S,2048].
    With --layers > 1 the real-row output feeds back as the next
    layer's input (shared-expert prefill chain). Returns the same
    (products, stamps, layer1) triple the per-row chain loop
    produces."""
    lock = open("/var/tmp/ane-run.lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    # Host silu*mul bridge: the NEON .so when it builds on this host,
    # else two numpy row stripes (numpy releases the GIL in ufuncs).
    swiglu = _load_swiglu_bridge()
    rmsn = _load_rmsnorm_bridge()
    # One Prog pair per block (not shared per family): a Prog owns its
    # surfaces, so only private handles let the host stage block i+1's
    # input while block i is still on the device. All of them ride the
    # first one's fd and name each other's buffers (link_resident): the
    # ABI-1 driver otherwise remaps the DART on every gu/dn switch.
    # QWEN4_ANE_RESIDENT=0 is the unlinked arm.
    progs, blocks = [], []
    row0 = 0
    for fam in (sizes if sizes is not None
                else envelope_partition(rows, sorted(packs))):
        gu = Prog(packs[fam][0], share=progs[0] if progs else None)
        progs.append(gu)
        dn = Prog(packs[fam][1], share=progs[0])
        progs.append(dn)
        real = min(fam, rows - row0)
        # The programs' tile channels are driver mmaps, so when
        # src_view/dst_view resolve the host writes inputs and reads
        # outputs in place ("direct") and send/read staging becomes a
        # no-op. A pack whose declared surface size differs from the
        # logical tensor falls back to the staged buffers.
        xin = np.zeros((fam, 2048), "<f2")
        gu_out = np.zeros((fam, 1024), "<f2")
        xp = np.zeros((fam, 512), "<f2")
        y = np.zeros((fam, 2048), "<f2")
        direct = False
        try:
            xin = gu.src_view(0, (fam, 2048))
            gu_out = gu.dst_view(0, (fam, 1024))
            xp = dn.src_view(0, (fam, 512))
            y = dn.dst_view(0, (fam, 2048))
            direct = True
        except (ValueError, AttributeError):
            pass
        np.copyto(xin[:real], xs[row0:row0 + real])
        blocks.append({"row0": row0, "real": real, "rows": fam,
                       "gu": gu, "dn": dn, "direct": direct,
                       "xin": xin, "gu_out": gu_out, "xp": xp, "y": y})
        row0 += real
    link_resident(progs)

    def bridge(b, s0, n):
        g = b["gu_out"][s0:s0 + n, :512].astype(np.float32)
        u = b["gu_out"][s0:s0 + n, 512:1024].astype(np.float32)
        np.copyto(b["xp"][s0:s0 + n],
                  (g / (1.0 + np.exp(-g)) * u).astype("<f2"))

    def do_bridge(pool, b):
        if swiglu is not None:
            swiglu.swiglu_bridge_fp16(
                b["gu_out"].ctypes.data, b["xp"].ctypes.data, b["rows"])
        else:
            half = b["rows"] // 2
            list(pool.map(lambda sn: bridge(b, sn[0], sn[1]),
                          ((0, half), (half, b["rows"] - half))))

    def renorm(b):
        if rmsn is not None:
            rmsn.rmsnorm_bridge_fp16(
                b["y"].ctypes.data, b["xin"].ctypes.data, b["real"])
        else:
            np.copyto(b["xin"][:b["real"]],
                      rms_norm(b["y"][:b["real"]]))

    def finish(b, do_rn, snap=None):
        if not b["direct"]:
            b["dn"].read([b["y"]])
        if snap is not None:          # stream may overwrite y later;
            np.copyto(snap[:b["real"]], b["y"][:b["real"]])
        if do_rn:                     # next layer reads rescaled y
            renorm(b)

    def assemble():
        out = np.zeros((rows, 2048), "<f2")
        for b in blocks:
            np.copyto(out[b["row0"]:b["row0"] + b["real"]],
                      b["y"][:b["real"]])
        return out

    def assemble_snap(snaps):
        out = np.zeros((rows, 2048), "<f2")
        for b, s in zip(blocks, snaps):
            np.copyto(out[b["row0"]:b["row0"] + b["real"]],
                      s[:b["real"]])
        return out

    class _DagExec:
        """One persistent (dev, host) worker pair shared by every
        pipelined_layers call of this run. A worker thread's FIRST
        ane_exec pays a ~0.1-0.2 ms dispatch penalty (measured on
        m1max), so respawning workers each round lands that penalty on
        the round's first device op every time; the pair instead lives
        for the run. Queue items are (ctx, index) pairs: a worker can
        never apply one round's op table to another's ctx."""

        def __init__(self):
            self.dev_q, self.host_q = queue.Queue(), queue.Queue()
            self._td = threading.Thread(target=self._work,
                                        args=(self.dev_q,), daemon=True)
            self._th = threading.Thread(target=self._work,
                                        args=(self.host_q,), daemon=True)
            self._td.start(), self._th.start()

        def _work(self, q):
            while (item := q.get()) is not None:
                ctx, i = item
                try:
                    v = ctx["fns"][i]()
                    e = None
                except Exception as err:  # recorded; run() re-raises
                    e, v = err, None
                with ctx["cond"]:
                    if e is not None:
                        ctx["errs"].append(e)
                    if ctx["layer_of"][i] is not None and \
                            isinstance(v, float):
                        ctx["dev_sum"][ctx["layer_of"][i]] += v
                    for s in ctx["succ"][i]:
                        ctx["npend"][s] -= 1
                        if ctx["npend"][s] == 0:
                            (self.dev_q if ctx["kinds"][s] == "d"
                             else self.host_q).put((ctx, s))
                    ctx["done"][0] += 1
                    ctx["cond"].notify_all()

        def run(self, fns, kinds, prereq, layer_of, layers):
            succ = [[] for _ in fns]
            npend = [len(p) for p in prereq]
            for i, ps in enumerate(prereq):
                for p in ps:
                    succ[p].append(i)
            ctx = {"fns": fns, "kinds": kinds, "succ": succ,
                   "npend": npend, "layer_of": layer_of,
                   "cond": threading.Condition(), "errs": [],
                   "dev_sum": [0.0] * layers, "done": [0]}
            t0 = time.perf_counter()
            # Seeds are collected BEFORE the first put: the queues are
            # empty when run() starts (the previous round drained to
            # done == len(fns)), so npend is still pristine during the
            # scan. Once the puts begin, a fast completion can zero a
            # successor's npend mid-enqueue -- that successor is put by
            # the completion that cleared it, and it was never a seed
            # (it had a prereq), so it enqueues exactly once.
            seeds = [i for i in range(len(fns)) if npend[i] == 0]
            for i in seeds:
                (self.dev_q if kinds[i] == "d"
                 else self.host_q).put((ctx, i))
            with ctx["cond"]:
                ctx["cond"].wait_for(
                    lambda: ctx["done"][0] >= len(fns))
            if ctx["errs"]:
                raise ctx["errs"][0]
            return ctx["dev_sum"], t0

        def close(self):
            self.dev_q.put(None)
            self.host_q.put(None)
            self._td.join()
            self._th.join()

    def pipelined_layers(pool, layers, snap_l1, dagx):
        """Whole multi-layer run as one op stream. Per block each
        layer is a 7-op chain sg->ge->rg->br->sd->de->rd, and block i's
        layer L+1 sg depends only on block i's layer L rd: host
        staging/bridge/read and the layer-boundary renorm of every
        block stay hidden under device execs of other blocks (and of
        the same block's next layer). One extra op per layer is a
        barrier that depends on all blocks' rd — it only stamps the
        drain time, never gates other work. Returns (wall_t, dev_sum)
        per layer: wall_t is the barrier timestamp, dev_sum the
        exec-only span total for that layer."""
        fns, kinds, prereq, layer_of = [], [], [], []
        end_t = [None] * layers
        snaps = ([np.zeros((b["rows"], 2048), "<f2") for b in blocks]
                 if snap_l1 else None)
        prev_rds = [None] * len(blocks)
        for ly in range(layers):
            rds = []
            for bi, b in enumerate(blocks):
                # Under direct views xin/xp already live in the input
                # channels and gu_out/y are the output channels, so the
                # staging ops are no-ops that only keep the DAG edges.
                sg = len(fns)
                fns.append(
                    _noop if b["direct"] else
                    (lambda b=b: b["gu"].send([b["xin"]])))
                ge = len(fns)
                fns.append(lambda b=b: b["gu"].exec_only())
                rg = len(fns)
                fns.append(
                    _noop if b["direct"] else
                    (lambda b=b: b["gu"].read([b["gu_out"]])))
                br = len(fns)
                fns.append(lambda b=b: do_bridge(pool, b))
                sd = len(fns)
                fns.append(
                    _noop if b["direct"] else
                    (lambda b=b: b["dn"].send([b["xp"]])))
                de = len(fns)
                fns.append(lambda b=b: b["dn"].exec_only())
                rd = len(fns)
                snap = snaps[bi] if snap_l1 and ly == 0 else None
                fns.append(lambda b=b, rn=ly != layers - 1, s=snap:
                           finish(b, rn, s))
                kinds += "hdhhhdh"
                pre = [] if prev_rds[bi] is None else [prev_rds[bi]]
                prereq += [pre, [sg], [ge], [rg], [br], [sd], [de]]
                layer_of += [ly] * 7
                rds.append(rd)
            fns.append(lambda ly=ly:
                       end_t.__setitem__(ly, time.perf_counter()))
            kinds += "h"
            prereq.append(rds)
            layer_of.append(None)
            prev_rds = rds
        dev_sum, t0 = dagx.run(fns, kinds, prereq, layer_of, layers)
        return end_t, dev_sum, t0, snaps

    def _noop():
        pass

    def guexec(b):
        return (b["gu"].exec_only() if b["direct"]
                else b["gu"].exec([b["xin"]], [b["gu_out"]]))

    def dnexec(b):
        return (b["dn"].exec_only() if b["direct"]
                else b["dn"].exec([b["xp"]], [b["y"]]))

    stamps = []
    layer1 = products = None
    dagx = None
    try:
        for b in blocks:                  # warm each program once
            guexec(b)
            dnexec(b)
        with ThreadPoolExecutor(2) as pool:
            for rd in range(rounds):
                for b in blocks:          # each round re-runs the
                    np.copyto(b["xin"][:b["real"]],
                              xs[b["row0"]:b["row0"] + b["real"]])
                if len(blocks) > 1:
                    if dagx is None:
                        dagx = _DagExec()
                    end_t, dev_sum, t0, snaps = pipelined_layers(
                        pool, layers, snap_l1=(rd == 0), dagx=dagx)
                    if rd == 0:
                        layer1 = assemble_snap(snaps)
                    for ly in range(layers):
                        wall_dev = end_t[ly] - (
                            end_t[ly - 1] if ly else t0)
                        stamps.append((round(wall_dev * 1000, 2),
                                       round(dev_sum[ly] * 1000, 3)))
                        print(f"pass {rd} layer {ly}: wall "
                              f"{stamps[-1][0]} ms device "
                              f"{stamps[-1][1]} ms "
                              f"({stamps[-1][0] / rows:.3f} ms/token, "
                              f"{rows * 1000.0 / stamps[-1][0]:.0f} "
                              "tok/s)", flush=True)
                else:
                    for ly in range(layers):  # same L-layer chain
                        t0 = time.perf_counter()
                        dev = 0.0
                        do_rn = ly != layers - 1
                        for b in blocks:
                            dev += guexec(b)
                            do_bridge(pool, b)
                            dev += dnexec(b)
                            if do_rn:             # next layer
                                renorm(b)         # reads rescaled y
                        wall_dev = time.perf_counter() - t0
                        if rd == 0 and ly == 0:
                            layer1 = assemble()
                        stamps.append((round(wall_dev * 1000, 2),
                                       round(dev * 1000, 3)))
                        print(f"pass {rd} layer {ly}: wall "
                              f"{stamps[-1][0]} ms device "
                              f"{stamps[-1][1]} ms "
                              f"({stamps[-1][0] / rows:.3f} ms/token, "
                              f"{rows * 1000.0 / stamps[-1][0]:.0f} "
                              "tok/s)", flush=True)
                if rd == rounds - 1:
                    products = assemble()
    finally:
        if dagx is not None:
            dagx.close()
        for p in reversed(progs):        # the shared fd's owner last
            p.free()
        fcntl.flock(lock, fcntl.LOCK_UN)
    return products, stamps, layer1


def row_spec(r):
    """(spec, step_names): the same 20-step graph as
    session_mlp_plan.block_spec, but every row emits its four down
    tiles -- prefill rows are independent, there is no 'last block'."""
    b = f"r{r}"
    steps = []

    def st(name, ins, outs):
        steps.append({"program": name,
                      "inputs": {str(k): v for k, v in ins.items()},
                      "outputs": {str(k): v for k, v in outs.items()}})

    data = {}
    for i in range(4):
        st(f"g{i}{b}", {0: f"xg{i}{b}"}, {0: f"gp{i}{b}"})
        data[f"xg{i}{b}"] = {}
    st(f"g4{b}", {0: f"gp0{b}", 1: f"gp1{b}"}, {0: f"ga1{b}"})
    st(f"g5{b}", {0: f"ga1{b}", 1: f"gp2{b}"}, {0: f"ga2{b}"})
    st(f"g6{b}", {0: f"ga2{b}", 1: f"gp3{b}"}, {0: f"gprod{b}"})
    for i in range(4):
        st(f"u{i}{b}", {0: f"xu{i}{b}"}, {0: f"up{i}{b}"})
        data[f"xu{i}{b}"] = {}
    st(f"u4{b}", {0: f"up0{b}", 1: f"up1{b}"}, {0: f"ua1{b}"})
    st(f"u5{b}", {0: f"ua1{b}", 1: f"up2{b}"}, {0: f"ua2{b}"})
    st(f"u6{b}", {0: f"ua2{b}", 1: f"up3{b}"}, {0: f"uprod{b}"})
    st(f"s0{b}", {0: f"gprod{b}"}, {0: f"sil{b}"})
    st(f"s1{b}", {0: f"sil{b}", 1: f"uprod{b}"}, {0: f"sprod{b}"})
    emit = {}
    for i in range(4):
        st(f"d{i}{b}", {0: f"sprod{b}"}, {0: f"dp{i}{b}"})
        emit[f"dp{i}{b}"] = f"dp{i}{b}.bin"
    spec = {"engines": ["eng0"], "data": data, "steps": steps,
            "emit": emit}
    return spec, [s["program"] for s in steps]


def oracle(wdir, xs, layers=1, fp16_chain=0):
    """fp64 per-row reference, composed --layers times:
    [S,2048] <- Wd @ (silu(Wg@x) * (Wu@x)). fp16_chain=1 rounds each
    layer's products to fp16 -- the precision the device carries
    across the feedback loop. fp16_chain=2 additionally rounds the
    gate/up products and the silu*mul bridge output inside each
    layer, the second fp16 flavor the device actually computes; the
    divergence between the two flavors measures how much this input's
    trajectory amplifies intra-block rounding detail."""
    wg = np.load(os.path.join(wdir, "gate.npy")).astype(np.float64)
    wu = np.load(os.path.join(wdir, "up.npy")).astype(np.float64)
    wd = np.load(os.path.join(wdir, "down.npy")).astype(np.float64)
    y = xs.astype(np.float64)
    for i in range(layers):
        if i:
            y = rms_norm(y)  # device feedback rescales between layers
        g, u = y @ wg.T, y @ wu.T
        if fp16_chain > 1:
            g = g.astype("<f2").astype(np.float64)
            u = u.astype("<f2").astype(np.float64)
        xp = g / (1 + np.exp(-g)) * u
        if fp16_chain > 1:
            xp = xp.astype("<f2").astype(np.float64)
        y = xp @ wd.T
        if fp16_chain:
            y = y.astype("<f2").astype(np.float64)
    return y


def decode_row(out):
    """4 emitted down tiles -> the row's [2048] fp16 product."""
    return np.frombuffer(out, dtype="<f2")[
        :4 * STRIDE * 512].reshape(4, STRIDE * 512)[:, ::STRIDE] \
        .reshape(-1)[:2048]


def main():
    if len(sys.argv) < 4:
        raise SystemExit(
            "usage: session_prefill.py SESSION_BIN BASE X_NPY [--rows N] "
            "[--rounds N] [--layers N] [--save-out F] [--oracle DIR] "
            "[--stamps F] [--plan-dir D] [--pack-base D] [--no-envelope] "
            "[--max-progs N] [--cpu] [--gpu]")
    session_bin, base, x_path = sys.argv[1:4]
    rows, rounds, layers = 8, 10, 1
    save_out = oracle_dir = stamps_file = plan_dir = pack_base = None
    max_progs = do_cpu = do_gpu = None
    use_envelope = True

    def int_opt(flag):
        try:
            return int(sys.argv[i + 1])
        except IndexError:
            raise SystemExit(f"{flag} needs a value")
        except ValueError:
            raise SystemExit(
                f"{flag} must be an integer, got {sys.argv[i + 1]!r}")

    def str_opt(flag):
        try:
            return sys.argv[i + 1]
        except IndexError:
            raise SystemExit(f"{flag} needs a value")

    i = 4
    while i < len(sys.argv):
        a = sys.argv[i]
        if a == "--rows":
            rows, i = int_opt(a), i + 2
        elif a == "--rounds":
            rounds, i = int_opt(a), i + 2
        elif a == "--layers":
            layers, i = int_opt(a), i + 2
        elif a == "--save-out":
            save_out, i = str_opt(a), i + 2
        elif a == "--oracle":
            oracle_dir, i = str_opt(a), i + 2
        elif a == "--stamps":
            stamps_file, i = str_opt(a), i + 2
        elif a == "--plan-dir":
            plan_dir, i = str_opt(a), i + 2
        elif a == "--pack-base":
            pack_base, i = str_opt(a), i + 2
        elif a == "--no-envelope":
            use_envelope, i = False, i + 1
        elif a == "--max-progs":
            max_progs, i = int_opt(a), i + 2
        elif a == "--cpu":
            do_cpu, i = True, i + 1
        elif a == "--gpu":
            do_gpu, i = True, i + 1
        else:
            raise SystemExit(f"bad arg {a}")
    if rows < 1:
        raise SystemExit("--rows must be >= 1")
    if layers < 1:
        raise SystemExit("--layers must be >= 1")
    if rounds < 1:
        raise SystemExit("--rounds must be >= 1")
    if max_progs is not None and max_progs < 1:
        raise SystemExit("--max-progs must be >= 1")
    if stamps_file is None:
        stamps_file = os.path.join(
            base if os.path.isdir(base) else ".",
            "session_prefill_stamps.json")

    xs = np.load(x_path).astype(np.float16)
    if xs.ndim == 1:
        xs = np.broadcast_to(xs, (rows, xs.shape[0])).copy()
    if xs.shape != (rows, 2048):
        raise SystemExit(f"x shape {xs.shape} != [{rows},2048]")

    env = None
    layer1 = None
    if use_envelope and Prog is not None:
        wdir_bind = weights_dir(oracle_dir, base, ".")
        expect = expected_payloads(wdir_bind) if wdir_bind else None
        env, blocks = envelope_plan(rows, pack_base, base, expect)
        if env and wdir_bind:
            print(f"pack weights bound to {wdir_bind} npy", flush=True)
    if env:
        plan = "+".join(str(s) for s in blocks)
        print(f"envelope fast path: rows {rows} as {plan} block(s)",
              flush=True)
        products, stamps, layer1 = envelope_run(env, xs,
                                                rows, rounds, layers,
                                                sizes=blocks)
    else:
        if use_envelope:
            print("envelope packs/libane not found; per-row chain path",
                  flush=True)

        mans = session_mlp.load_manifests(base)

        # One ANCP image per row (names differ -> distinct plan programs).
        if not plan_dir:
            plan_dir = tempfile.mkdtemp(prefix="prefill-plan-")
            atexit.register(shutil.rmtree, plan_dir, True)
        Path(plan_dir).mkdir(parents=True, exist_ok=True)
        row_plans = []
        for r in range(rows):
            spec, names = row_spec(r)
            path = os.path.join(plan_dir, f"row{r}.ancp")
            Path(path).write_bytes(block_image(spec, names))
            row_plans.append((names, path))

        # LOADIDX name -> (anec path, n_ins, n_outs): the row's spec names
        # map onto pack program indices in step order.
        loads = {}
        for r in range(rows):
            sfx = f"r{r}"
            for pre, (manifest, od) in mans.items():
                for j, p in enumerate(manifest["programs"]):
                    ins_csv = ",".join(
                        str(k) for k in range(len(p["inputs"]))) or "0"
                    outs_csv = ",".join(
                        str(k) for k in range(len(p["outputs"]))) or "0"
                    loads[f"{pre}{j}{sfx}"] = (
                        os.path.join(od, p["file"]), ins_csv, outs_csv)

        chain_names = [[f"g{k}r{r}" for k in range(7)] +
                       [f"u{k}r{r}" for k in range(7)] +
                       [f"s0r{r}", f"s1r{r}"] +
                       [f"d{k}r{r}" for k in range(4)]
                       for r in range(rows)]

        spans = [(s, min(s + ROWS_PER_SESSION, rows))
                 for s in range(0, rows, ROWS_PER_SESSION)]

        def spawn(lock):
            sess = session_mlp.Session.__new__(session_mlp.Session)
            argv = [session_bin, "--lock", "/var/tmp/ane-run.lock"]
            if max_progs:
                argv += ["--max-progs", str(max_progs)]
            sess.proc = subprocess.Popen(argv, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE)
            if lock:
                sess.lock()
            return sess

        sesses = []
        nlinks = 0
        try:
            for ci, (r0, r1) in enumerate(spans):
                sess = spawn(ci == 0)
                sesses.append(sess)
                for r in range(r0, r1):
                    for nm in chain_names[r]:
                        f, ins, outs = loads[nm]
                        reply = sess.cmd(f"LOADIDX {nm} {f} {ins} {outs}")
                        if not reply.startswith("OK LOADIDX"):
                            raise RuntimeError(f"LOADIDX {nm}: {reply}")
                for r in range(r0, r1):
                    reply = sess.cmd(f"PLAN {row_plans[r][1]}")
                    m = re.match(r"OK PLAN \S+ (\d+)", reply)
                    if not m:
                        raise RuntimeError(f"PLAN r{r}: {reply}")
                    nlinks += int(m.group(1))
            print(f"wired {nlinks} borrows via {rows} PLANs "
                  f"over {len(spans)} session(s)", flush=True)

            # Per-row wire payload: gate slices 0..3 then up slices 0..3
            # (same bytes -- gate and up both consume x[r]).
            def pack_rows(xc):
                return [b"".join(
                    pack(xc[r][512 * k:512 * k + 512]) for _g in (0, 1)
                    for k in range(4)) for r in range(rows)]

            stamps = []
            products = np.empty((rows, 2048), dtype=np.float16)
            for rd in range(rounds):
                x_cur = xs                    # each round re-runs the
                row_wire = pack_rows(x_cur)   # same L-layer chain
                for ly in range(layers):
                    if ly:
                        # --layers feedback: next layer reads the
                        # unit-RMS-rescaled products (oracle matches).
                        x_cur = rms_norm(products)
                        row_wire = pack_rows(x_cur)
                    t0 = time.time()
                    dev = 0.0
                    for ci, (r0, r1) in enumerate(spans):
                        sess = sesses[ci]
                        for r in range(r0, r1):
                            eu, out = sess.chain(chain_names[r],
                                                 row_wire[r],
                                                 4 * TILE_BYTES)
                            dev += eu / 1000.0
                            products[r] = decode_row(out)
                    if rd == 0 and ly == 0:
                        layer1 = products.copy()
                    stamps.append((round((time.time() - t0) * 1000, 2),
                                   round(dev, 3)))
                    print(f"pass {rd} layer {ly}: wall {stamps[-1][0]} ms "
                          f"device {stamps[-1][1]} ms "
                          f"({stamps[-1][0] / rows:.2f} ms/token, "
                          f"{rows * 1000.0 / stamps[-1][0]:.0f} tok/s)",
                          flush=True)
        finally:
            for sess in sesses:
                sess.quit()

    with open(stamps_file, "w") as f:
        json.dump({"rows": rows, "stamps": stamps, "plan_dir": plan_dir}, f)
    if save_out:
        np.save(save_out, products)
        print(f"saved {products.shape} -> {save_out}")

    # Baselines on the same S-row block. Weights come from --oracle,
    # else the pack base, else the cwd.
    bench = {}
    wdir = oracle_dir
    if do_cpu or do_gpu or oracle_dir:
        wdir = wdir or weights_dir(oracle_dir, base, ".")
        if not wdir:
            raise SystemExit(
                "no gate.npy found for baseline/oracle; pass --oracle")
        wg = np.load(os.path.join(wdir, "gate.npy"))
        wu = np.load(os.path.join(wdir, "up.npy"))
        wd = np.load(os.path.join(wdir, "down.npy"))
    if do_cpu:
        x32 = xs.astype(np.float32)
        def cpu_block():
            g, u = x32 @ wg.T, x32 @ wu.T
            return (g / (1 + np.exp(-g)) * u) @ wd.T
        for _ in range(3):
            y = cpu_block()
        t0 = time.time()
        n = max(rounds, 10)
        for _ in range(n):
            y = cpu_block()
        bench["cpu_ms"] = round((time.time() - t0) / n * 1000, 3)
        print(f"CPU numpy fp32 [{rows},2048] block: "
              f"{bench['cpu_ms']} ms", flush=True)
    if do_gpu:
        try:
            import mlx.core as mx
            gw = mx.array(wg.astype(np.float32))
            uw = mx.array(wu.astype(np.float32))
            dw = mx.array(wd.astype(np.float32))
            xm = mx.array(xs.astype(np.float32))
            def gpu_block():
                g, u = mx.matmul(xm, gw.T), mx.matmul(xm, uw.T)
                return mx.matmul(
                    (1.0 / (1.0 + mx.exp(-g))) * g * u, dw.T)
            for _ in range(5):
                mx.eval(gpu_block())
            t0 = time.time()
            n = max(rounds, 10)
            for _ in range(n):
                # MLX is lazy: eval inside the loop or only the last
                # graph ever runs and the timing divides air by n.
                mx.eval(gpu_block())
            bench["gpu_ms"] = round((time.time() - t0) / n * 1000, 3)
            print(f"GPU MLX fp32 [{rows},2048] block: "
                  f"{bench['gpu_ms']} ms", flush=True)
            # Decode-shape arm: the same block run per token, the
            # GPU path a token-at-a-time loop actually takes.
            xr = mx.array(xs.astype(np.float32))  # [S,2048]
            def gpu_row(i):
                t = mx.reshape(xr[i], (1, 2048))
                g, u = mx.matmul(t, gw.T), mx.matmul(t, uw.T)
                return mx.matmul(
                    (1.0 / (1.0 + mx.exp(-g))) * g * u, dw.T)
            for _ in range(3):
                mx.eval(gpu_row(0))
            t0 = time.time()
            for _ in range(n):
                for ri in range(rows):
                    mx.eval(gpu_row(ri))
            bench["gpu_seq_ms"] = round(
                (time.time() - t0) / n * 1000, 3)
            print(f"GPU MLX fp32 {rows}x[1,2048] sequential: "
                  f"{bench['gpu_seq_ms']} ms", flush=True)
        except ImportError:
            print("GPU baseline skipped: no mlx", flush=True)
    if bench:
        with open(os.path.join(os.path.dirname(stamps_file) or ".",
                               "session_prefill_bench.json"), "w") as f:
            json.dump({"rows": rows, **bench,
                       "ane_ms": stamps[-1][0],
                       "ane_dev_ms": stamps[-1][1]}, f)

    if oracle_dir:
        got = products.astype(np.float64)
        if not np.all(np.isfinite(got)):
            print("oracle: NON-FINITE output")
            print("ORACLE-FAIL")
            sys.exit(1)
        ref = oracle(oracle_dir, xs, layers)
        d = np.abs(got - ref).max(axis=1)
        print("oracle: per-row maxdiff "
              + " ".join(f"{v:.5f}" for v in d))
        tol = 0.03
        if layers > 1:
            # The renormed feedback chain amplifies rounding with
            # depth by an input-dependent, chaotic factor, so no fixed
            # bound can discriminate implementations at depth. Gate
            # instead on the fp16 family itself: compare the device
            # against the products-rounding oracle flavor and bound by
            # 3x the spread that flavor's own intra-block rounding
            # variant shows on this input (an honest fp16 chain sits
            # inside the family it belongs to), plus the strict
            # layer-1 gate below as the per-block correctness proof.
            ref16 = oracle(oracle_dir, xs, layers, fp16_chain=1)
            ref16b = oracle(oracle_dir, xs, layers, fp16_chain=2)
            spread16 = float(np.abs(ref16 - ref16b).max())
            tol = 0.03 + 3.0 * spread16
            d16 = np.abs(got - ref16).max(axis=1)
            print(f"oracle: fp16-family spread {spread16:.5f}, "
                  f"depth maxdiff vs fp16 oracle {float(d16.max()):.5f}")
            if layer1 is not None:
                d1 = np.abs(layer1.astype(np.float64)
                            - oracle(oracle_dir, xs, 1)).max()
                print(f"oracle: layer-1 maxdiff {d1:.5f} (tol 0.03)")
                if d1 > 0.03:
                    print("ORACLE-FAIL")
                    sys.exit(1)
            if float(d16.max()) > tol:
                print("ORACLE-FAIL")
                sys.exit(1)
        elif float(d.max()) > tol:
            print("ORACLE-FAIL")
            sys.exit(1)
        print(f"ORACLE-OK all {rows} rows maxdiff {float(d.max()):.5f}"
              + (f" (tol {tol:.3f}, {layers} layers)"
                 if layers > 1 else ""))
    print("ANE-PREFILL-DONE")


if __name__ == "__main__":
    main()
