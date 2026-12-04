"""Rebuild the Qwen4 MTP draft head packages with the verified recipe.

Absolute blob payload offsets (the chunktest/w7d recipe), K-chunked then
N-split per the H13 matvec split rules. Each package: matvec.mil +
model/weights.bin + out/{program-N.anec,manifest.json}.
"""
import os

import numpy as np
import os
import struct
import subprocess

BASE = os.environ.get("MTP_WEIGHTS", os.environ.get("MTP_BASE", "."))
HWXC = os.environ.get("HWXC", "./mil-hwxc")


def build(base, nm, N, K, w, nsplit=512):
    """Compile [N,K] fp16 weights as K-chunk x N-split matvec programs."""
    w = np.asarray(w, dtype=np.float16)
    made = []
    kc = (K + 511) // 512
    for kc_i in range(kc):
        lo, hi = kc_i * 512, min(K, (kc_i + 1) * 512)
        kw = np.ascontiguousarray(w[:, lo:hi])
        npr = (N + nsplit - 1) // nsplit
        d = f"{base}/mtp2_{nm}_k{kc_i}"
        os.makedirs(d + "/model", exist_ok=True)
        os.makedirs(d + "/out", exist_ok=True)
        blob = kw.tobytes()
        header = bytearray(128)
        struct.pack_into("<IIQQ", header, 64, 0xDEADBEEF, 1, len(blob), 128)
        open(d + "/model/weights.bin", "wb").write(bytes(header) + blob)
        mil = f"""program(1.3)
[buildInfo = dict<string, string>({{}})]
{{
  func main<ios18>(tensor<fp16, [1, {kw.shape[1]}]> x) {{
    bool f = const()[name = string("f"), val = bool(false)];
    bool ty = const()[name = string("ty"), val = bool(true)];
    tensor<fp16, [{kw.shape[0]}, {kw.shape[1]}]> w = const()[name = string("w"), val = tensor<fp16, [{kw.shape[0]}, {kw.shape[1]}]>(BLOBFILE(path = string("@model_path/weights.bin"), offset = uint64(64)))];
    tensor<fp16, [1, {kw.shape[0]}]> product = matmul(transpose_x = f, transpose_y = ty, x = x, y = w)[name = string("product")];
  }} -> (product);
}}
"""
        open(d + "/matvec.mil", "w").write(mil)
        r = subprocess.run([HWXC, "--mil", d + "/matvec.mil", "--model-root",
                            d + "/model", "--target", "H13", "--output",
                            d + "/out"], capture_output=True, text=True)
        n = len([f for f in os.listdir(d + "/out") if f.endswith(".anec")])
        if n == 0:
            print(nm, kc_i, "FAIL:", (r.stdout + r.stderr).strip()[-80:])
        made.append((d, n, lo))
    return made


def main():
    def load(nm):
        return np.frombuffer(open(f"{BASE}/mtp.{nm}.weight.raw", "rb").read(),
                             dtype=np.uint16)

    def bf16(path, shape):
        u16 = np.frombuffer(open(path, "rb").read(), dtype=np.uint16)
        return (u16.astype(np.uint32) << 16).view(np.float32).astype(np.float16).reshape(shape)

    fch = bf16(f"{BASE}/mtp.fc_hidden.weight.raw", (2048, 2048))
    fce = bf16(f"{BASE}/mtp.fc_embedding.weight.raw", (2048, 2048))
    mg = bf16(f"{BASE}/mtp.layers.0.mlp.shared_expert.gate_proj.weight.raw", (512, 2048))
    mu = bf16(f"{BASE}/mtp.layers.0.mlp.shared_expert.up_proj.weight.raw", (512, 2048))
    md = bf16(f"{BASE}/mtp.layers.0.mlp.shared_expert.down_proj.weight.raw", (2048, 512))
    q = bf16(f"{BASE}/mtp.layers.0.self_attn.q_proj.weight.raw", (8192, 2048))
    k = bf16(f"{BASE}/mtp.layers.0.self_attn.k_proj.weight.raw", (512, 2048))
    v = bf16(f"{BASE}/mtp.layers.0.self_attn.v_proj.weight.raw", (512, 2048))

    total = 0
    manifest = {}
    for nm, N, K, w in (("fch", 2048, 2048, fch), ("fce", 2048, 2048, fce),
                        ("mg", 512, 2048, mg), ("mu", 512, 2048, mu),
                        ("mdown", 2048, 512, md), ("mq", 8192, 2048, q),
                        ("mk", 512, 2048, k), ("mv", 512, 2048, v)):
        got = build(BASE, nm, N, K, w)
        manifest[nm] = [(d, n, lo) for d, n, lo in got]
        total += sum(n for _, n, _ in got)
        print(nm, "chunks:", [(d.rsplit('/', 1)[-1], n) for d, n, _ in got])
    json_out = {k: [(d, n, lo) for d, n, lo in v] for k, v in manifest.items()}
    import json
    json.dump(json_out, open(BASE + "/mtp2_manifest.json", "w"), indent=1)
    print("total programs:", total)


if __name__ == "__main__":
    main()
