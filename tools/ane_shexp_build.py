#!/usr/bin/env python3
"""Build the 48 shexp tile packs (one layer) for a given row batch S and
emit the spec file tools/ane_shexp_layer.py runs from.

    tools/ane_shexp_build.py --rows 8 --npy NPY_DIR --out OUT_DIR
        --milc PATH --hwx2anep PATH [--layer 0] [--prefix q4sx8]

Each tile is y[S,256] = x[S,256] @ W[256,256]^T compiled by mil-hwxc
(--target H18, --format hwx) and folded to .anep by hwx2anep --h18g
--iova-base <per-tile 16 MiB window>. The H18 matmul envelope admits
rows in {1, 2, 8, 64} with reduction/columns in {256, 512, 1024}; the
S=64 packs retain and ack but produce zero output on the resident path
(m6 receipt 2026-12-11-m6-h18-batched-prefill) - build them only for
stream forensics.

Packs land in OUT_DIR/packs-<prefix>-l<layer>-<tile>.anep plus
OUT_DIR/spec-<prefix>.json for the runner; copy the .anep set into
/lib/firmware on the bench host.
"""
import argparse
import json
import pathlib
import re
import struct
import subprocess
import sys

import numpy as np

T = 256
ROWS_OK = (1, 2, 8, 64)
WINDOW = 0x01000000  # 16 MiB per-program iova window
NAMES = (["%s-n%d-k%d" % (m, nb, kb)
          for m in ("gate", "up") for nb in range(2) for kb in range(8)]
         + ["down-n%d-k%d" % (nb, kb) for nb in range(8) for kb in range(2)])

MIL = """program(1.3)
[buildInfo = dict<string, string>({{}})]
{{
  func main<ios18>(tensor<fp16, [{rows}, 256]> x) {{
    bool tx = const()[name = string("tx"), val = bool(false)];
    bool ty = const()[name = string("ty"), val = bool(true)];
    tensor<fp16, [256, 256]> W = const()[name = string("W"), val = tensor<fp16, [256, 256]>(BLOBFILE(path = string("@model_path/weights.bin"), offset = uint64(64)))];
    tensor<fp16, [{rows}, 256]> y = matmul(x = x, y = W, transpose_x = tx, transpose_y = ty)[name = string("projection")];
  }} -> (y);
}}
"""

RETAIN_RE = re.compile(
    r"retain opts\s+iova_bufs=(0x[0-9a-f]+)\s+iova_text=(0x[0-9a-f]+)"
    r"\s+iova_kern=(0x[0-9a-f]+)\s+kern_slot=(\d+)")


def tile_weights(npy, layer, name):
    m = name.split("-")[0]
    w = np.load(pathlib.Path(npy)
                / ("blk.%d.ffn_%s_shexp.weight.npy" % (layer, m)))
    nb, kb = (int(x[1:]) for x in name.split("-")[1:])
    return w[nb * T:(nb + 1) * T, kb * T:(kb + 1) * T]


def plan_opts(hwx2anep, d, base):
    plan = subprocess.run(
        [sys.executable, str(hwx2anep),
         "--hwx", str(d / "out/program-0.hwx"),
         "--manifest", str(d / "out/manifest.json"),
         "--h18g", "--iova-base", hex(base), "--print-plan"],
        check=True, capture_output=True, text=True).stdout
    mo = RETAIN_RE.search(plan)
    if not mo:
        raise ValueError("no retain opts in plan for %s:\n%s" % (d, plan))
    return mo.groups()


def build_one(milc, d, wt, rows):
    d.mkdir(parents=True, exist_ok=True)
    head = bytearray(128)
    # weights.bin BLOBFILE header (tests/h13_first_run/first_run.py:50)
    struct.pack_into("<IIQQ", head, 64, 0xDEADBEEF, 1, wt.nbytes, 128)
    (d / "weights.bin").write_bytes(
        bytes(head) + np.ascontiguousarray(wt, np.float16).tobytes())
    (d / "model.mil").write_text(MIL.format(rows=rows))
    subprocess.run([str(milc), "--target", "H18", "--format", "hwx",
                    "--mil", str(d / "model.mil"), "--model-root", str(d),
                    "--output", str(d / "out")],
                   check=True, capture_output=True, text=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rows", type=int, required=True, choices=ROWS_OK)
    ap.add_argument("--npy", required=True, help="blk.*.npy weight dir")
    ap.add_argument("--out", required=True)
    ap.add_argument("--milc", required=True, help="mil-hwxc binary")
    ap.add_argument("--hwx2anep", required=True)
    ap.add_argument("--layer", type=int, default=0)
    ap.add_argument("--prefix")
    args = ap.parse_args()

    prefix = args.prefix or "q4sx%d" % args.rows
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    programs = {}
    for i, name in enumerate(NAMES):
        pack = out / ("%s-l%02d-%s.anep" % (prefix, args.layer, name))
        d = out / ("work-%s" % name)
        wt = tile_weights(args.npy, args.layer, name)
        base = 0x30000000 + i * WINDOW
        build_one(args.milc, d, wt, args.rows)
        bufs, text, kern, slot = plan_opts(args.hwx2anep, d, base)
        subprocess.run(
            [sys.executable, str(args.hwx2anep),
             "--hwx", str(d / "out/program-0.hwx"),
             "--manifest", str(d / "out/manifest.json"),
             "--h18g", "--iova-base", hex(base), "-o", str(pack)],
            check=True, capture_output=True, text=True)
        programs[name] = {"file": pack.name, "bufs": bufs, "text": text,
                          "text_const": "0x280", "kern": kern,
                          "kern_slot": int(slot)}
        print("built", i, name, flush=True)
    spec = out / ("spec-%s.json" % prefix)
    spec.write_text(json.dumps({"rows": args.rows, "programs": programs},
                               indent=1))
    print("wrote", spec, "with", len(programs), "programs")


if __name__ == "__main__":
    main()
