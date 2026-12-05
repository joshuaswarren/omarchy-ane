#!/usr/bin/env python3
"""Build whole-projection {S,2048,2048} envelope-matvec packs for the
Qwen4 MLP (S <= 128 tokens).

mil-hwxc's matmul envelope covers rows {1,16,32,64,128,...,512} at
K=N=2048, so one program evaluates an entire padded projection on a
dense [S,2048] fp16 surface -- the {512}-tile strided slicer is bypassed
by emitting the full shape in one standalone MIL.

Two packs per S:

  gu<S>/    x[S,2048] x Wcat[2048,2048] -> [S,2048], where Wcat rows
            0:512 are gate.npy, rows 512:1024 are up.npy, rest zero.
            Output cols 0:512 are the gate product, 512:1024 the up
            product, 1024:2048 exactly zero.  gate+up in ONE eval.
  down<S>/  xp[S,2048] x Wpad[2048,2048] -> [S,2048]; xp must carry the
            activation in cols 0:512 (zero elsewhere) and Wpad holds
            down.npy in cols 0:512.  All 2048 output cols are valid.

Verified on jw16 vs a real-weight fp64 oracle at S in {16,64,128}
(maxdiff <= 0.008).  The {144..512,2048,2048} envelope rows are a
different multi-task family (9 task descriptors) whose weights the
current interleave packer mis-lays -- outputs are wrong -- so S=256+
is not usable from the envelope; use 64-row {64,K,N} matvec tiles
beyond S=128 instead (see session_wide_block.py --matvec).

--matvec additionally builds the dense 64-row tile packs used by
session_wide_block.py --matvec: mvpack_{gate,up}64{a,b} as
{64,1024,512} K-halves and mvpack_down64{a,b} as {64,512,1024}
N-halves.

Usage:
    build_wide_packs.py MIL_HWXC WEIGHTS_DIR OUT_DIR S [S ...] [--matvec]

    WEIGHTS_DIR holds gate.npy up.npy down.npy (fp16: gate/up
    [512,2048], down [2048,512]).  OUT_DIR gets gu<S>/ and down<S>/
    each containing out/{manifest.json,program-0.anec}.
"""

MIL_TILE = """program(1.3)
[buildInfo = dict<string, string>({})]
{{
  func main<ios18>(tensor<fp16, [64, {K}]> x) {{
    bool f = const()[name = string("f"), val = bool(false)];
    bool ty = const()[name = string("ty"), val = bool(true)];
    tensor<fp16, [{N}, {K}]> w = const()[name = string("w"), val = tensor<fp16, [{N}, {K}]>(BLOBFILE(path = string("@model_path/weights.bin"), offset = uint64(64)))];
    tensor<fp16, [64, {N}]> product = matmul(transpose_x = f, transpose_y = ty, x = x, y = w)[name = string("product")];
  }} -> (product);
}}
"""
import json
import struct
import subprocess
import sys
from pathlib import Path

import numpy as np

MIL = """program(1.3)
[buildInfo = dict<string, string>({})]
{{
  func main<ios18>(tensor<fp16, [{S}, 2048]> x) {{
    bool f = const()[name = string("f"), val = bool(false)];
    bool ty = const()[name = string("ty"), val = bool(true)];
    tensor<fp16, [2048, 2048]> w = const()[name = string("w"), val = tensor<fp16, [2048, 2048]>(BLOBFILE(path = string("@model_path/weights.bin"), offset = uint64(64)))];
    tensor<fp16, [{S}, 2048]> product = matmul(transpose_x = f, transpose_y = ty, x = x, y = w)[name = string("product")];
  }} -> (product);
}}
"""


def write_blob(path: Path, w: np.ndarray):
    """weights.bin: 64B pad + <IIQQ> header at byte 64, fp16 at 88."""
    payload = np.ascontiguousarray(w.astype("<f2")).tobytes()
    path.write_bytes(
        b"\0" * 64 + struct.pack("<IIQQ", 0xDEADBEEF, 0, len(payload), 88)
        + payload)


def build(hwxc: Path, name: str, w: np.ndarray, S: int, out_root: Path):
    d = out_root / name
    (d / "model").mkdir(parents=True, exist_ok=True)
    write_blob(d / "model" / "weights.bin", w)
    (d / "m.mil").write_text(MIL.replace("{S}", str(S))
                             .replace("{{", "{").replace("}}", "}"))
    out = d / "out"
    r = subprocess.run(
        [str(hwxc), "--mil", str(d / "m.mil"),
         "--model-root", str(d / "model") + "/", "--target", "H13",
         "--output", str(out) + "/"],
        capture_output=True, text=True)
    progs = sorted(out.glob("program-*.anec")) if out.exists() else []
    if r.returncode or len(progs) != 1:
        raise RuntimeError(f"mil-hwxc {name}: {r.stdout}{r.stderr}")
    man = json.loads((out / "manifest.json").read_text())
    shape = man["programs"][0]["inputs"][0]["shape"]
    if shape != [S, 2048]:
        raise RuntimeError(f"{name}: input shape {shape} != [{S},2048]")
    print(f"{name}: 1 program ({out / 'program-0.anec'})", flush=True)


def build_tile(hwxc: Path, name: str, w: np.ndarray,
               K: int, N: int, out_root: Path):
    d = out_root / name
    (d / "model").mkdir(parents=True, exist_ok=True)
    write_blob(d / "model" / "weights.bin", w)
    (d / "m.mil").write_text(MIL_TILE.replace("{K}", str(K))
                             .replace("{N}", str(N))
                             .replace("{{", "{").replace("}}", "}"))
    out = d / "out"
    r = subprocess.run(
        [str(hwxc), "--mil", str(d / "m.mil"),
         "--model-root", str(d / "model") + "/", "--target", "H13",
         "--output", str(out) + "/"],
        capture_output=True, text=True)
    progs = sorted(out.glob("program-*.anec")) if out.exists() else []
    if r.returncode or len(progs) != 1:
        raise RuntimeError(f"mil-hwxc {name}: {r.stdout}{r.stderr}")
    print(f"{name}: 1 program", flush=True)


def main():
    if len(sys.argv) < 5:
        sys.exit(__doc__)
    hwxc = Path(sys.argv[1])
    wdir = Path(sys.argv[2])
    out_root = Path(sys.argv[3])
    gate = np.load(wdir / "gate.npy")   # [512,2048]
    up = np.load(wdir / "up.npy")       # [512,2048]
    down = np.load(wdir / "down.npy")   # [2048,512]

    wcat = np.zeros((2048, 2048), np.float16)
    wcat[:512] = gate
    wcat[512:1024] = up
    wpad = np.zeros((2048, 2048), np.float16)
    wpad[:, :512] = down

    for s_arg in sys.argv[4:]:
        if s_arg.startswith("-"):
            continue
        S = int(s_arg)
        if S > 128:
            raise SystemExit("envelope rows >128 use a 9-TD family the "
                             "current packer mis-lays; cap S at 128")
        build(hwxc, f"gu{S}", wcat, S, out_root)
        build(hwxc, f"down{S}", wpad, S, out_root)

    if "--matvec" in sys.argv:
        build_tile(hwxc, "mvpack_gate64a", gate[:, :1024], 1024, 512, out_root)
        build_tile(hwxc, "mvpack_gate64b", gate[:, 1024:], 1024, 512, out_root)
        build_tile(hwxc, "mvpack_up64a", up[:, :1024], 1024, 512, out_root)
        build_tile(hwxc, "mvpack_up64b", up[:, 1024:], 1024, 512, out_root)
        build_tile(hwxc, "mvpack_down64a", down[:1024], 512, 1024, out_root)
        build_tile(hwxc, "mvpack_down64b", down[1024:], 512, 1024, out_root)


if __name__ == "__main__":
    main()
