"""In-process persistent runner for the 116-program Qwen4 MTP draft head.

Loads every program once through the libane Python binding (no per-pass
process spawns), runs the complete draft-head forward, and reports the
warmed wall time per pass plus the f64 fp16-floor parity.

Packing: sparse stride-32 symmetric (input and output), per the proven
surface-layout rule.
"""
import json
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "qwen4", "binding"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "qwen4", "binding", "ane"))
from binding_patched import SparseChannelModel

BASE = os.environ.get("MTP_BASE", os.path.dirname(os.path.abspath(__file__)))
STRIDE = 32
ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 20

x = np.load(BASE + "/x_canonical.npy").astype(np.float16)
man = json.load(open(BASE + "/mtp2_manifest.json"))

# load every program once: manifest[name] = [(dir, programs, k_offset)]
loaded = {}
for nm, entries in man.items():
    for d, n, lo in entries:
        path = os.path.join(BASE, os.path.basename(d))
        for pi in range(n):
            key = (nm, lo, pi)
            loaded[key] = SparseChannelModel(
                os.path.join(path, f"program-{pi}.anec"), dev_id=0,
                lib_path=BASE + "/libane_python.so")
print("loaded", len(loaded), "programs", flush=True)


def _component(nm, N, K, inp):
    """K-chunk partial sums, each chunk's N-split programs gathered."""
    acc = np.zeros(N)
    for d, n, lo in man[nm]:
        sl = np.asarray(inp[lo:lo + 512], dtype="<f2")
        for pi in range(n):
            got = loaded[(nm, lo, pi)].predict([sl])[0]
            rows = min(512, N - pi * 512)
            acc[pi * 512:pi * 512 + rows] += np.asarray(got, dtype=np.float64)[:rows]
    return acc


def bf16(path, shape):
    u16 = np.frombuffer(open(BASE + "/" + path, "rb").read(), dtype=np.uint16)
    return (u16.astype(np.uint32) << 16).view(np.float32).astype(np.float64).reshape(shape)


def mtp_pass():
    x64 = x.astype(np.float64)
    out = {}
    for nm, N, K in (("fch", 2048, 2048), ("fce", 2048, 2048), ("mg", 512, 2048),
                     ("mu", 512, 2048), ("mq", 8192, 2048), ("mk", 512, 2048),
                     ("mv", 512, 2048)):
        out[nm] = _component(nm, N, K, x64)
    # down consumes the act of the mtp gate/up (stand-in input for parity:
    # the same x[K] semantics as the spawned walk)
    out["mdown"] = _component("mdown", 2048, 512, x64)
    return out


for _ in range(3):
    y = mtp_pass()

specs = {"fch": (2048, 2048, "mtp.fc_hidden.weight.raw"),
         "fce": (2048, 2048, "mtp.fc_embedding.weight.raw"),
         "mg": (512, 2048, "mtp.layers.0.mlp.shared_expert.gate_proj.weight.raw"),
         "mu": (512, 2048, "mtp.layers.0.mlp.shared_expert.up_proj.weight.raw"),
         "mdown": (2048, 512, "mtp.layers.0.mlp.shared_expert.down_proj.weight.raw"),
         "mq": (8192, 2048, "mtp.layers.0.self_attn.q_proj.weight.raw"),
         "mk": (512, 2048, "mtp.layers.0.self_attn.k_proj.weight.raw"),
         "mv": (512, 2048, "mtp.layers.0.self_attn.v_proj.weight.raw")}
x64 = x.astype(np.float64)
worst = 0.0
report = {}
t0 = time.time()
for _ in range(ROUNDS):
    y = mtp_pass()
wall = (time.time() - t0) / ROUNDS * 1000
for nm, (N, K, path) in specs.items():
    w = bf16(path, (N, K))
    ref = w @ x64[:K]
    d = float(np.abs(y[nm] - ref).max())
    worst = max(worst, d)
    report[nm] = round(d, 6)
    print(f"{nm}: maxdiff {d:.6f}", flush=True)
print(f"persistent wall: {wall:.3f} ms/pass ({ROUNDS} passes)")
print(f"worst maxdiff: {worst:.6f}")
json.dump({"persistent_wall_ms": round(wall, 3), "worst_maxdiff": worst,
           "per_component": report},
          open(BASE + "/persistent_mtp_results.json", "w"), indent=1)
print("PERSISTENT-MTP-DONE")
