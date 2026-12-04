import mlx.core as mx
import os

import numpy as np
import time

BASE = os.environ.get("MTP_BASE", ".")

def bf16(path, shape):
    u16 = np.frombuffer(open(BASE + "/" + path, "rb").read(), dtype=np.uint16)
    return (u16.astype(np.uint32) << 16).view(np.float32).astype(np.float16).reshape(shape)

x = np.load(BASE + "/x_canonical.npy").astype(np.float16)
specs = [("fch", (2048, 2048), "mtp.fc_hidden.weight.raw"),
         ("fce", (2048, 2048), "mtp.fc_embedding.weight.raw"),
         ("mg", (512, 2048), "mtp.layers.0.mlp.shared_expert.gate_proj.weight.raw"),
         ("mu", (512, 2048), "mtp.layers.0.mlp.shared_expert.up_proj.weight.raw"),
         ("mdown", (2048, 512), "mtp.layers.0.mlp.shared_expert.down_proj.weight.raw"),
         ("mq", (8192, 2048), "mtp.layers.0.self_attn.q_proj.weight.raw"),
         ("mk", (512, 2048), "mtp.layers.0.self_attn.k_proj.weight.raw"),
         ("mv", (512, 2048), "mtp.layers.0.self_attn.v_proj.weight.raw")]
xg = mx.array(x.astype(np.float32))
wgs = {}
total = 0.0
for nm, shape, path in specs:
    w = mx.array(bf16(path, shape).astype(np.float32))
    wgs[nm] = w
    t0 = time.time()
    for _ in range(30):
        y = w @ xg[:w.shape[1]]
        mx.eval(y)
    mx.synchronize()
    dt = (time.time() - t0) / 30 * 1000
    total += dt
    print(f"{nm}: {dt:.3f} ms/matmul (gpu)")
print(f"MTP GPU total: {total:.3f} ms")
