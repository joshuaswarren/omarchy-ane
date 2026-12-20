#!/usr/bin/env python3
"""Build the envpack subset packs session_prefill's envelope fast path
consumes: envpack_guN<S> (x[S,2048] x [1024,2048]^T -> [S,1024], the
fused gate|up projection) and envpack_downK<S> (x[S,512] x
[2048,512]^T -> [S,2048]).

mil-hwxc's envelope-matvec table covers S in {144..512} x
{k2048/n1024, k512/n2048} and (mil-hwx-compiler >= #81/#82) m in
{640,768,1024,2048}; the subset synthesis picks the single matching
envelope program, so each pack is ONE program-0.anec (~2-4 MB).
mil-hwx-compiler #115 adds the m<=128 two-descriptor r2rb small-subset
with the k/n/m rescale, which puts exact-S packs at S=128
(gu {128,2048,1024}, down {128,512,2048}), S=64 (gu {64,2048,1024},
down {64,512,2048}), S=32 (gu {32,2048,1024}, down {32,512,2048})
and S=96 (gu {96,2048,1024}, down {96,512,2048})
in reach as well.

    build_envpacks.py MIL-HWXC WEIGHTS_DIR OUT_ROOT [S ...]

WEIGHTS_DIR holds gate.npy [512,2048], up.npy [512,2048], down.npy
[2048,512]. Packs land in OUT_ROOT/envpack_{guN,downK}<S>/{matmul.mil,
model/weights.bin,out/} -- point session_prefill.py --pack-base at
OUT_ROOT.

Verified on m1max-host vs a real-weight fp64 oracle (block_direct.py):

    S=512   PARITY-OK maxdiff 0.01649
    S=1024  PARITY-OK maxdiff 0.01649
    S=2048  PARITY-OK maxdiff 0.01649 (m2048 donors, ~4.5% device-
            cheaper than 4x512: 7.43 vs 7.78 ms per MLP pair)
"""
import json
import struct
import subprocess
import sys
from pathlib import Path

import numpy as np

MIL_GU = """program(1.3)
[buildInfo = dict<string, string>({})]
{{
  func main<ios18>(tensor<fp16, [{S}, 2048]> x) {{
    bool f = const()[name = string("f"), val = bool(false)];
    bool ty = const()[name = string("ty"), val = bool(true)];
    tensor<fp16, [1024, 2048]> w = const()[name = string("w"), val = tensor<fp16, [1024, 2048]>(BLOBFILE(path = string("@model_path/weights.bin"), offset = uint64(64)))];
    tensor<fp16, [{S}, 1024]> product = matmul(transpose_x = f, transpose_y = ty, x = x, y = w)[name = string("product")];
  }} -> (product);
}}
"""

MIL_DN = """program(1.3)
[buildInfo = dict<string, string>({})]
{{
  func main<ios18>(tensor<fp16, [{S}, 512]> x) {{
    bool f = const()[name = string("f"), val = bool(false)];
    bool ty = const()[name = string("ty"), val = bool(true)];
    tensor<fp16, [2048, 512]> w = const()[name = string("w"), val = tensor<fp16, [2048, 512]>(BLOBFILE(path = string("@model_path/weights.bin"), offset = uint64(64)))];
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


def build(hwxc: Path, name: str, mil: str, w: np.ndarray, S: int,
          out_root: Path):
    d = out_root / name
    (d / "model").mkdir(parents=True, exist_ok=True)
    write_blob(d / "model" / "weights.bin", w)
    (d / "matmul.mil").write_text(mil.replace("{S}", str(S))
                                  .replace("{{", "{").replace("}}", "}"))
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
    enc = man["programs"][0].get("encoder")
    if enc != "apple-parity-matvec":
        raise RuntimeError(f"{name}: encoder {enc} (envelope miss)")
    print(f"{name}: 1 program ({out / 'program-0.anec'})", flush=True)


def main():
    if len(sys.argv) < 5:
        sys.exit(__doc__)
    hwxc = Path(sys.argv[1])
    wdir = Path(sys.argv[2])
    out_root = Path(sys.argv[3])
    gate = np.load(wdir / "gate.npy")   # [512,2048]
    up = np.load(wdir / "up.npy")       # [512,2048]
    down = np.load(wdir / "down.npy")   # [2048,512]
    wgu = np.ascontiguousarray(np.concatenate((gate, up), axis=0))

    for s_arg in sys.argv[4:]:
        S = int(s_arg)
        build(hwxc, f"envpack_guN{S}", MIL_GU, wgu, S, out_root)
        build(hwxc, f"envpack_downK{S}", MIL_DN, down, S, out_root)


if __name__ == "__main__":
    main()
