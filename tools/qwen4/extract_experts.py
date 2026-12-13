#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""extract_experts: routed-expert weights out of a Qwen4-Exp GGUF, as the
bf16 .raw convention the qwen4-ane packs already carry for the shared
expert (bf16_np readers, tools/qwen4/run_mtp.py).

    extract_experts.py --gguf model.gguf --layer 0 --experts 0 1 2 -o OUT

Writes OUT/model.language_model.layers.{L}.mlp.experts.{E}.<proj>.weight.raw
for proj in gate_proj, up_proj, down_proj, each [out_features, in_features]
bf16 little-endian — the same layout and dtype the shared-expert raws use,
so an expert pack build is build_envpacks-shaped: fused gate|up
[2*inter, hidden] and down [hidden, inter] MIL templates apply verbatim
(routed and shared experts are both 512-intermediate for Qwen4-35B-A3B).

Needs the `gguf` package (GGUFReader + quants.dequantize, the same import
tools/h13_qwen_decode.py makes)."""
import argparse
import sys
from pathlib import Path

import numpy as np

KINDS = {"gate_proj": "ffn_gate_exps", "up_proj": "ffn_up_exps", "down_proj": "ffn_down_exps"}


def expert_slice(tensor, e):
    """Per-expert [in, out] slice of a stacked [in, out, n_experts] expert
    tensor, transposed to the [out, in] convention the raws carry."""
    from gguf.quants import dequantize

    w = dequantize(np.asarray(tensor.data), tensor.tensor_type).reshape(tensor.shape)
    return w[:, :, e].T


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--gguf", required=True)
    ap.add_argument("--layer", type=int, required=True)
    ap.add_argument("--experts", type=int, nargs="+", required=True)
    ap.add_argument("-o", "--out", required=True)
    args = ap.parse_args(argv)

    from gguf import GGUFReader

    reader = GGUFReader(args.gguf)
    wanted = {
        f"blk.{args.layer}.{kind}.weight": proj for proj, kind in KINDS.items()
    }
    found = {t.name: t for t in reader.tensors if t.name in wanted}
    missing = sorted(set(wanted) - set(found))
    if missing:
        sys.exit(f"extract_experts: no tensors {missing} for layer {args.layer}")

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    n_experts = None
    for name, proj in sorted(wanted.items(), key=lambda kv: kv[1]):
        t = found[name]
        if t.shape[2] <= max(args.experts):
            sys.exit(f"extract_experts: {name} has {t.shape[2]} experts, asked for {max(args.experts)}")
        n_experts = t.shape[2]
        for e in args.experts:
            w = expert_slice(t, e).astype("<f2")
            dest = out / f"model.language_model.layers.{args.layer}.mlp.experts.{e}.{proj}.weight.raw"
            dest.write_bytes(w.tobytes(order="C"))
            print(f"{dest.name}: {w.shape[0]}x{w.shape[1]} bf16 {dest.stat().st_size} B")
    print(f"{n_experts} experts in blk.{args.layer}; wrote {3 * len(args.experts)} raws")
    return 0


if __name__ == "__main__":
    sys.exit(main())
