#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""ABBA benchmark: the persistent pack ring in SparseChannelModel.predict
vs the retired per-call pack/tobytes/bytes loop.

Arm A (base): the origin/main predict body verbatim -- _sparse_pack's
32x-inflated zeros + tobytes() per input, bytes(buf) whole-surface copy
plus the dense copy per output, every predict.
Arm B (new): the worktree predict -- values written into a persistent
per-slot surface (pad stays at its zero fill, wire bytes identical),
pyane_send handed the buffers' addresses, and outputs materialized
with one dense copy instead of two.

The fake pyane_* layer records every input pointer's bytes and fills
the output surfaces with a deterministic pattern; a lap is one
persistent_mtp-style pass (the real mix: 512-word vectors in, one or
two 512-word surfaces out per program). A run is refused when any
sent payload or returned array differs -- a win that moves different
bytes is not a win. ABBA-interleaved laps; median wall per lap.

Usage: sparse_channel_ab.py [--laps N] [--programs N]
"""
import argparse
import ctypes
import statistics
import sys
import time
import types
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.modules.setdefault("ane", types.SimpleNamespace(model=object))
import binding_patched as bp

STRIDE = 32
IN_LOGICAL, OUT_LOGICALS = 512, (512, 128)


class _FakeLib:
    """pyane_send/exec/read stand-in: send records wire bytes, exec is
    free, read fills the ctypes out surfaces with a fixed pattern."""
    def __init__(self):
        self.sent = []
        self.pattern = {}

    def pyane_send(self, handle, *ptrs):
        self.sent.append(tuple(ptrs))

    def pyane_exec(self, handle):
        return 0

    def pyane_read(self, handle, *outs):
        for i, buf in enumerate(outs):
            pat = self.pattern.get(i)
            if pat is not None:
                ctypes.memmove(buf, pat, len(pat))


def _sent_bytes(ptr, nbytes):
    if isinstance(ptr, int):
        return ctypes.string_at(ptr, nbytes)
    return bytes(ptr)  # the arm-A path sent bytes objects


def make_model(lib, n_src=1, out_logicals=OUT_LOGICALS, in_logical=IN_LOGICAL):
    m = object.__new__(bp.SparseChannelModel)
    m.driver = types.SimpleNamespace(lib=lib)
    m.handle = 0
    m.src_nchw = [(1, in_logical, 1, 1, 64, 64)] * n_src
    m.dst_nchw = [(1, lo, 1, 1, 64, 64) for lo in out_logicals]
    m._in_meta = [(int(t[1]), int(t[1]) * 64) for t in m.src_nchw]
    m._out_meta = [(int(t[1]), int(t[1]) * 64) for t in m.dst_nchw]
    m.outputs = [ctypes.create_string_buffer(nb) for _l, nb in m._out_meta]
    m._in_bufs = [np.zeros(nb // 2, dtype="<f2") for _l, nb in m._in_meta]
    m._in_ptrs = [b.ctypes.data for b in m._in_bufs]
    m.inputs_pad = [b""] * (0x20 - n_src)
    m.outputs_pad = [b""] * (0x20 - len(out_logicals))
    return m


def ref_predict(m, inarrs):
    """The origin/main predict body, verbatim."""
    packed = []
    for arr, (logical, nbytes) in zip(inarrs, m._in_meta):
        vals = np.asarray(arr, dtype="<f2").reshape(-1)
        assert vals.shape[0] == logical
        packed.append(bp._sparse_pack(vals))
    m.driver.lib.pyane_send(m.handle, *packed, *m.inputs_pad)
    m.driver.lib.pyane_exec(m.handle)
    m.driver.lib.pyane_read(m.handle, *m.outputs, *m.outputs_pad)
    return [bp._dense_unpack(bytes(buf), logical)
            for (logical, _b), buf in zip(m._out_meta, m.outputs)]


def wire_bytes(sent_args, in_meta):
    return tuple(_sent_bytes(p, nb) for p, (_l, nb) in
                 zip(sent_args, in_meta))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--laps", type=int, default=12)
    ap.add_argument("--programs", type=int, default=116)
    args = ap.parse_args()
    rng = np.random.default_rng(7)
    inarrs = [rng.uniform(-1, 1, IN_LOGICAL).astype(np.float16)]
    pat = rng.uniform(-1, 1, sum(OUT_LOGICALS) * STRIDE).astype("<f2")
    lib_a, lib_b = _FakeLib(), _FakeLib()
    pat_off = 0
    for i, lo in enumerate(OUT_LOGICALS):
        lib_a.pattern[i] = pat[pat_off:pat_off + lo * STRIDE].tobytes()
        pat_off += lo * STRIDE
    lib_b.pattern = dict(lib_a.pattern)
    ma, mb = make_model(lib_a), make_model(lib_b)

    # Parity gate: identical wire bytes, identical returned arrays.
    a_out = ref_predict(ma, inarrs)
    b_out = mb.predict(inarrs)
    assert wire_bytes(lib_a.sent[-1], ma._in_meta) == \
        wire_bytes(lib_b.sent[-1], mb._in_meta), "sent bytes differ"
    for a, b in zip(a_out, b_out):
        np.testing.assert_array_equal(a, b)

    times = {"A": [], "B": []}
    seq = list(("ABBA" + "BAAB" + "ABBA")[:args.laps])
    for who in seq:
        lib = lib_a if who == "A" else lib_b
        m = ma if who == "A" else mb
        t0 = time.perf_counter()
        for _ in range(args.programs):
            got = ref_predict(m, inarrs) if who == "A" else m.predict(inarrs)
        times[who].append(time.perf_counter() - t0)
        assert wire_bytes(lib.sent[-1], m._in_meta) == \
            wire_bytes(lib_a.sent[0], ma._in_meta), f"{who} wire diverged"
        for a, b in zip(a_out, got):
            np.testing.assert_array_equal(a, b)
    ta, tb = statistics.median(times["A"]), statistics.median(times["B"])
    per = args.programs
    print(f"programs/lap={per} ins={IN_LOGICAL} outs={OUT_LOGICALS}")
    print(f"A per-call pack/tobytes/bytes: {ta / per * 1e6:8.2f} us/predict")
    print(f"B persistent ring + 1-copy : {tb / per * 1e6:8.2f} us/predict")
    print(f"speedup {ta / tb:.2f}x")
    return 0 if ta / tb >= 1.25 else 1


if __name__ == "__main__":
    sys.exit(main())
