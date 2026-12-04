"""Thin hybrid GPU+ANE hook: the Qwen4 MTP draft step on the ANE.

The trunk (mlx-lm / the Qwen4 trunk) keeps the main model on the GPU
(mlx) and calls into this hook for the MTP draft step; the hook runs
the verified 116-program draft head on the ANE through the persistent
binding and hands the result back as an mlx array.

Integration (the trunk side):

    from tools.qwen4_mtp.hybrid_draft_hook import AneDraftHead
    draft = AneDraftHead(base=MTP_BASE)          # loads 116 programs once
    ...
    # inside the decode loop, per generated token:
    draft_hidden = draft.step(hidden_states_np)  # numpy in, numpy out
    mx_draft = mx.array(draft_hidden)            # hand back to the trunk

The ANE is a dedicated engine: while it drafts, the GPU stays free for
the main model's forward, so the draft and the verify overlap instead
of serializing on one device.

Measured on a t6021-class H13 host (receipts in persistent_mtp_results
and mtp2_results.json): the spawned walk 4+ s/pass, the persistent
Python 14.9 ms/pass, the ANE device compute 4.49 ms, the same-box M1
integrated GPU fp32 forward 13.47 ms - and the GPU stays free.
"""
import json
import os
import sys
import time

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)                                   # the vendored ane shim
sys.path.insert(0, os.path.join(_HERE, "..", "qwen4"))      # binding_patched
from binding_patched import SparseChannelModel

STRIDE = 32


def _pack_sparse(v):
    v = np.asarray(v, dtype="<f2")
    out = np.zeros((v.shape[0] * STRIDE,), dtype="<f2")
    out[:v.shape[0] * STRIDE:STRIDE] = v
    return out


def _unpack_sparse(raw, n):
    return np.frombuffer(raw, dtype="<f2")[:n * STRIDE:STRIDE].astype(np.float32)


class AneDraftHead:
    """Resident 116-program Qwen4 MTP draft head on one ANE device."""

    SPECS = {"fch": (2048, 2048), "fce": (2048, 2048), "mg": (512, 2048),
             "mu": (512, 2048), "mdown": (2048, 512), "mq": (8192, 2048),
             "mk": (512, 2048), "mv": (512, 2048)}

    def __init__(self, base, dev_id=0):
        self.base = base
        self.man = json.load(open(os.path.join(base, "mtp2_manifest.json")))
        self.models = {}
        n = 0
        for nm, entries in self.man.items():
            for d, count, lo in entries:
                chunk = os.path.basename(d.rstrip("/"))
                for pi in range(count):
                    key = (nm, lo, pi)
                    self.models[key] = SparseChannelModel(
                        os.path.join(base, chunk, "out", f"program-{pi}.anec"),
                        dev_id=dev_id,
                        lib_path=os.path.join(base, "libane_python.so"))
                    n += 1
        self.n_programs = n

    def step(self, hidden_np):
        """One draft-head forward over the [2048] fp16 hidden vector."""
        x = np.asarray(hidden_np, dtype=np.float16)[:2048]
        x64 = x.astype(np.float64)
        out = {}
        for nm, (N, K) in self.SPECS.items():
            acc = np.zeros(N)
            for d, count, lo in self.man[nm]:
                sl = x[lo:lo + 512]
                for pi in range(count):
                    got = self.models[(nm, lo, pi)].predict([sl])[0]
                    rows = min(512, N - pi * 512)
                    acc[pi * 512:pi * 512 + rows] += np.asarray(got, dtype=np.float64)[:rows]
            out[nm] = acc
        return out

    def timed_step(self, hidden_np, rounds=20):
        x = np.asarray(hidden_np, dtype=np.float16)[:2048]
        t0 = time.time()
        for _ in range(rounds):
            self.step(x)
        return (time.time() - t0) / rounds * 1000


if __name__ == "__main__":
    base = os.environ.get("MTP_BASE", ".")
    d = AneDraftHead(base)
    x = np.load(os.path.join(base, "x_canonical.npy")).astype(np.float16)[:2048]
    for _ in range(3):
        y = d.step(x)
    wall = d.timed_step(x)
    print(f"programs: {d.n_programs}, persistent wall: {wall:.3f} ms/pass")
    print("HYBRID-HOOK-OK")
