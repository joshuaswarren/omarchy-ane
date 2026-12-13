#!/usr/bin/env python3
"""Build a routed-expert .anec pack: one gu-fused and one down program
per expert, plus a manifest covering the set.

Input is extract_experts.py's output directory (true bf16 .raw files
named model.language_model.layers.<L>.mlp.experts.<E>.{gate,up,
down}_proj.weight.raw, shapes [512,2048]/[512,2048]/[2048,512]). The
gate|up concat [1024,2048] reuses the shared-expert k2048/n1024 guN
envelope and down [2048,512] the k512/n2048 downK envelope -- no
envelope extension is needed and this script refuses a compile that
misses it (more than one program, or a non-apple-parity-matvec
encoder).

    build_expert_pack.py MIL-HWXC RAW_DIR OUT_ROOT [-S S ...]
                         [--experts E ...] [--manifest NAME]

Verified on m1max-host (T6001): S=144 gu stage maxdiff 0.0025 and full
expert block (silu(gate)*up -> down) maxdiff 0.0094 vs an fp64 oracle;
8 distinct experts resident, round-robin exec, worst 0.0028. The full
8-expert top-k set for a captured token reproduced the live runtime's
ffn_moe_weighted sum at maxdiff 0.003 (Update 11 in the scope note).

S below the envelope floor (~144) still compiles but falls back to the
slicer: 448 programs for gu at S=8, 11 at S=1 -- the padded-S144 path
is the sane decode shape.
"""
import hashlib
import json
import struct
import subprocess
import sys
from pathlib import Path

import numpy as np

MIL_TMPL = """program(1.3)
[buildInfo = dict<string, string>({{}})]
{{
  func main<ios18>(tensor<fp16, [{S}, {K}]> x) {{
    bool f = const()[name = string("f"), val = bool(false)];
    bool ty = const()[name = string("ty"), val = bool(true)];
    tensor<fp16, [{N}, {K}]> w = const()[name = string("w"), val = tensor<fp16, [{N}, {K}]>(BLOBFILE(path = string("@model_path/weights.bin"), offset = uint64(64)))];
    tensor<fp16, [{S}, {N}]> product = matmul(transpose_x = f, transpose_y = ty, x = x, y = w)[name = string("product")];
  }} -> (product);
}}
"""

RAW_NAME = "model.language_model.layers.{L}.mlp.experts.{E}.{P}.weight.raw"


def bf16_read(path: Path, shape):
    """True bfloat16: u16 payload is the top half of the f32."""
    u16 = np.frombuffer(path.read_bytes(), dtype=np.uint16)
    return (u16.astype(np.uint32) << 16).view(np.float32).reshape(shape)


def write_blob(path: Path, w: np.ndarray):
    """weights.bin: 64B pad + <IIQQ> header at byte 64, fp16 at 88."""
    payload = np.ascontiguousarray(w.astype("<f2")).tobytes()
    path.write_bytes(
        b"\0" * 64 + struct.pack("<IIQQ", 0xDEADBEEF, 0, len(payload), 88)
        + payload)


def build(hwxc: Path, name: str, w: np.ndarray, N: int, K: int, S: int,
          out_root: Path) -> dict:
    d = out_root / name
    (d / "model").mkdir(parents=True, exist_ok=True)
    write_blob(d / "model" / "weights.bin", w)
    mil = (MIL_TMPL.replace("{S}", str(S)).replace("{N}", str(N))
           .replace("{K}", str(K)).replace("{{", "{").replace("}}", "}"))
    (d / "matmul.mil").write_text(mil)
    out = d / "out"
    r = subprocess.run(
        [str(hwxc), "--mil", str(d / "matmul.mil"),
         "--model-root", str(d / "model") + "/", "--target", "H13",
         "--output", str(out) + "/"],
        capture_output=True, text=True)
    progs = sorted(out.glob("program-*.anec")) if out.exists() else []
    if r.returncode or len(progs) != 1:
        raise RuntimeError(f"mil-hwxc {name}: {r.stdout}{r.stderr}")
    man = json.loads((out / "manifest.json").read_text())
    if man["programs"][0].get("encoder") != "apple-parity-matvec":
        raise RuntimeError(f"{name}: envelope miss "
                           f"({man['programs'][0].get('encoder')})")
    blob = progs[0].read_bytes()
    print(f"{name}: 1 program ({len(blob)} B)", flush=True)
    return {"anec": str(progs[0].relative_to(out_root)),
            "bytes": len(blob),
            "sha256": hashlib.sha256(blob).hexdigest()}


def main():
    args = sys.argv[1:]
    if len(args) < 3:
        sys.exit(__doc__)
    hwxc, raw_dir, out_root = Path(args[0]), Path(args[1]), Path(args[2])
    experts = None
    sizes = [144]
    manifest_name = "manifest.json"
    i = 3
    while i < len(args):
        if args[i] == "--experts":
            experts = []
            i += 1
            while i < len(args) and args[i].isdigit():
                experts.append(int(args[i])); i += 1
        elif args[i] == "-S":
            sizes = []
            i += 1
            while i < len(args) and args[i].isdigit():
                sizes.append(int(args[i])); i += 1
        elif args[i] == "--manifest":
            manifest_name = args[i + 1]; i += 2
        else:
            sys.exit(__doc__)
    raws = sorted(raw_dir.glob(RAW_NAME.format(L="*", E="*", P="gate_proj")),
                  key=lambda p: p.name)
    if experts is None:
        experts = sorted({int(p.name.split(".experts.")[1].split(".")[0])
                          for p in raws})
    layer = int(raws[0].name.split("layers.")[1].split(".")[0]) if raws else -1
    entries = []
    for e in experts:
        g = bf16_read(raw_dir / RAW_NAME.format(L=layer, E=e,
                                              P="gate_proj"), (512, 2048))
        u = bf16_read(raw_dir / RAW_NAME.format(L=layer, E=e,
                                                P="up_proj"), (512, 2048))
        dn = bf16_read(raw_dir / RAW_NAME.format(L=layer, E=e,
                                                 P="down_proj"), (2048, 512))
        gu = np.ascontiguousarray(np.concatenate((g, u), axis=0))
        for S in sizes:
            entries.append({"layer": layer, "expert": e, "proj": "gu",
                            "S": S,
                            **build(hwxc, f"envpack_expgu_e{e}_{S}", gu,
                                    1024, 2048, S, out_root)})
            entries.append({"layer": layer, "expert": e, "proj": "down",
                            "S": S,
                            **build(hwxc, f"envpack_expdown_e{e}_{S}", dn,
                                    2048, 512, S, out_root)})
    man = {"schema": "qwen4-expert-pack/1", "layer": layer,
           "experts": experts, "S": sizes, "programs": entries}
    mp = out_root / manifest_name
    mp.write_text(json.dumps(man, indent=2) + "\n")
    print(f"manifest: {mp} ({len(entries)} programs)")


if __name__ == "__main__":
    main()
