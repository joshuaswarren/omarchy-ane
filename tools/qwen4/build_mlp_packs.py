#!/usr/bin/env python3
"""Build numerically-correct Qwen4 MLP ANE packs (mm_gate/mm_up/mm_down).

Why this exists: the original mm_* packs were compiled from single
[1,K_total] matmul MILs and let mil-hwxc K-split them. Those anecs read
their input surface with a -32-channel window (slot j pairs with weight
column j-32; slots 0..31 are a separate operand region), so at most 480
of each 512-element slice reach the kernel and the last 32 K-columns are
never covered -- the old packs are structurally unable to produce a
real-weight result. Probing on jw16 verified: freshly compiled
standalone [1,512]x[512,512] matmuls read x at slot 0..511 stride-32 and
match the bf16-derived weights to ~4e-4.

This script therefore compiles every matmul as its own standalone
single-op MIL -- gate/up as four [1,512]x[512,512] K-slices, down as
four [1,512]x[512,512] N-slices -- and assembles pack dirs shaped
exactly like the originals: mm_gate/out/{manifest.json,program-0..6},
with programs 4..6 (the fp16 add tree) copied from an existing pack
(they are elementwise and verified). silu_mul is copied verbatim.

Layout produced under OUT_DIR:

    mm_gate/out/   4 fresh matmul anecs + 3 copied add anecs + manifest
    mm_up/out/     same shape
    mm_down/out/   4 fresh matmul anecs (N-split) + manifest
    silu_mul/out/  copied verbatim (silu + mul are verified)

Usage:
    build_mlp_packs.py MIL_HWXC SRC_PACKS_DIR WEIGHTS_DIR OUT_DIR

    MIL_HWXC       path to the mil-hwxc binary
    SRC_PACKS_DIR  dir holding the existing mm_gate/mm_up/mm_down/silu_mul
                   packs (for manifests, add-tree anecs, silu_mul)
    WEIGHTS_DIR    dir holding gate.npy up.npy down.npy (fp16 views of
                   the model's bf16 raws: gate/up [512,2048], down
                   [2048,512])
    OUT_DIR        new BASE_DIR for session_mlp.py
"""
import json
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import numpy as np

MIL_TMPL = """program(1.3)
[buildInfo = dict<string, string>({})]
{
  func main<ios18>(tensor<fp16, [1, 512]> x) {
    bool f = const()[name = string("f"), val = bool(false)];
    bool ty = const()[name = string("ty"), val = bool(true)];
    tensor<fp16, [512, 512]> w = const()[name = string("w"), val = tensor<fp16, [512, 512]>(BLOBFILE(path = string("@model_path/weights.bin"), offset = uint64(64)))];
    tensor<fp16, [1, 512]> product = matmul(transpose_x = f, transpose_y = ty, x = x, y = w)[name = string("product")];
  } -> (product);
}
"""


def write_blob(weights_bin: Path, w: np.ndarray):
    """weights.bin: 64B zero pad + <IIQQ> chunk header at byte 64,
    fp16 payload at byte 88 (absolute offset, as current mil-hwxc
    requires)."""
    payload = np.ascontiguousarray(w.astype("<f2")).tobytes()
    header = b"\0" * 64 + struct.pack("<IIQQ", 0xDEADBEEF, 0, len(payload), 88)
    weights_bin.write_bytes(header + payload)


def compile_matmul(hwxc: Path, work: Path, w: np.ndarray) -> Path:
    """Compile one standalone [1,512]x[512,512] matmul; return anec path."""
    work.mkdir(parents=True, exist_ok=True)
    model = work / "model"
    model.mkdir(exist_ok=True)
    write_blob(model / "weights.bin", w)
    (work / "matvec.mil").write_text(MIL_TMPL)
    out = work / "out"
    r = subprocess.run(
        [str(hwxc), "--mil", str(work / "matvec.mil"),
         "--model-root", str(model) + "/", "--target", "H13",
         "--output", str(out) + "/"],
        capture_output=True, text=True)
    if r.returncode or not (out / "program-0.anec").exists():
        raise RuntimeError(f"mil-hwxc failed on {work}: {r.stdout}{r.stderr}")
    return out / "program-0.anec"


def main():
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    hwxc, src_dir, weights_dir, out_dir = map(Path, sys.argv[1:])
    if not hwxc.exists():
        sys.exit(f"mil-hwxc not found: {hwxc}")
    for pk in ("mm_gate", "mm_up", "mm_down", "silu_mul"):
        if not (src_dir / pk / "out" / "manifest.json").exists():
            sys.exit(f"missing pack {src_dir/pk}")
    wg = np.load(weights_dir / "gate.npy").astype("<f2")
    wu = np.load(weights_dir / "up.npy").astype("<f2")
    wd = np.load(weights_dir / "down.npy").astype("<f2")
    if wg.shape != (512, 2048) or wu.shape != (512, 2048) \
            or wd.shape != (2048, 512):
        sys.exit("unexpected weight shapes")

    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out_dir / ".build"
    # (pack, program index) -> compiled anec
    specs = {}
    for i in range(4):
        specs[("mm_gate", i)] = wg[:, 512 * i:512 * i + 512]
        specs[("mm_up", i)] = wu[:, 512 * i:512 * i + 512]
        specs[("mm_down", i)] = wd[512 * i:512 * i + 512, :]

    built = {}
    for (pk, i), w in specs.items():
        anec = compile_matmul(hwxc, tmp / f"{pk}_{i}", w)
        built[(pk, i)] = anec
        print(f"built {pk} program-{i}")

    for pk, nprog in (("mm_gate", 7), ("mm_up", 7), ("mm_down", 4)):
        dst = out_dir / pk / "out"
        dst.mkdir(parents=True, exist_ok=True)
        shutil.copy(src_dir / pk / "out" / "manifest.json",
                    dst / "manifest.json")
        for i in range(nprog):
            if (pk, i) in built:
                shutil.copy(built[(pk, i)], dst / f"program-{i}.anec")
            else:
                # verified elementwise add-tree programs from the source pack
                shutil.copy(src_dir / pk / "out" / f"program-{i}.anec",
                            dst / f"program-{i}.anec")
    shutil.copytree(src_dir / "silu_mul" / "out",
                    out_dir / "silu_mul" / "out", dirs_exist_ok=True)
    print(f"packs assembled under {out_dir}")


if __name__ == "__main__":
    main()
