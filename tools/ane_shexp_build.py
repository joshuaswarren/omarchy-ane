#!/usr/bin/env python3
"""Build shared-expert tile packs for a row batch S and emit the runner spec.

    tools/ane_shexp_build.py --rows 8 --npy NPY_DIR --out OUT_DIR
        --milc PATH [--hwx2anep PATH] [--layer 0] [--prefix NAME]
        [--iova 0x30000000] [--fused | --legacy-tiles]
        [--tiles '{"gate":[1,2,512,1024],"up":[1,2,512,1024],
                   "down":[2,1,1024,512]}']

For S=8 with gate/up [512,2048] and down [2048,512], the default
uses four calls: two K-tiles from concat(W_gate, W_up), one per engine,
then two down N-tiles. The 48-tile control is available via --legacy-tiles.
Other row batches keep the historical choice unless a layout is requested.
Fused packs default to a separate prefix to avoid baseline firmware names.
For multi-layer residency build one OUT_DIR per layer with a disjoint --iova base
(layer L -> base + L*ntiles*16MiB); every program needs its own
16 MiB window.

Each tile is y[S,N] = x[S,K] @ W[N,K]^T compiled by mil-hwxc
(--target H18, --format hwx) and folded to .anep by hwx2anep --h18g
--iova-base <per-tile 16 MiB window>. The H18 matmul envelope admits
rows in {1, 2, 8, 64} with reduction/columns in {256, 512, 1024}; the
S=64 packs retain and ack but produce zero output on the resident path
(m6 receipt 2026-12-11-m6-h18-batched-prefill) - build them only for
stream forensics.

Packs land in OUT_DIR/<prefix>-l<layer>-<tile>.anep plus
OUT_DIR/spec-<prefix>.json for the runner; copy the .anep set into
/lib/firmware on the bench host.
"""
import argparse
import hashlib
import json
import pathlib
import re
import shutil
import struct
import subprocess
import sys

import numpy as np

import hwx2anep

PACKER = pathlib.Path(hwx2anep.__file__).resolve()
ROWS_OK = (1, 2, 8, 64)
WINDOW = 0x01000000  # 16 MiB per-program iova window
# (n-blocks, k-blocks, n-tile, k-tile) per mat; historical 48-tile control.
DEFAULT_TILES = {"gate": (2, 8, 256, 256), "up": (2, 8, 256, 256),
                 "down": (8, 2, 256, 256)}
# fused gate+up: one [1024, 2048] weight (concat of the two [512, 2048]),
# 2 K-tiles; down unchanged. 4 programs/layer, 2 resident slots/engine.
FUSED_TILES = {"gu": (1, 2, 1024, 1024), "down": (2, 1, 1024, 512)}
MEASURED_SHAPES = {"gate": (512, 2048), "up": (512, 2048), "down": (2048, 512)}


def weight_paths(npy, layer):
    return {m: pathlib.Path(npy) / f"blk.{layer}.ffn_{m}_shexp.weight.npy" for m in MEASURED_SHAPES}


def select_tiles(rows, shapes, *, fused=False, legacy=False, custom=None):
    """Use only the exact four-call cell measured by the M6 S=8 A/B."""
    if fused:
        return FUSED_TILES
    if custom is not None:
        return custom
    if not legacy and rows == 8 and shapes == MEASURED_SHAPES:
        return FUSED_TILES
    return DEFAULT_TILES


def fingerprint(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def weight_fingerprints(npy, layer):
    return {name: fingerprint(path) for name, path in weight_paths(npy, layer).items()}


def names_of(tiles):
    mats = ("gu",) if "gu" in tiles else ("gate", "up")
    return (["%s-n%d-k%d" % (m, nb, kb)
             for m in mats
             for nb in range(tiles[m][0]) for kb in range(tiles[m][1])]
            + ["down-n%d-k%d" % (nb, kb)
               for nb in range(tiles["down"][0])
               for kb in range(tiles["down"][1])])


MIL = """program(1.3)
[buildInfo = dict<string, string>({{}})]
{{
  func main<ios18>(tensor<fp16, [{rows}, {k}]> x) {{
    bool tx = const()[name = string("tx"), val = bool(false)];
    bool ty = const()[name = string("ty"), val = bool(true)];
    tensor<fp16, [{n}, {k}]> W = const()[name = string("W"), val = tensor<fp16, [{n}, {k}]>(BLOBFILE(path = string("@model_path/weights.bin"), offset = uint64(64)))];
    tensor<fp16, [{rows}, {n}]> y = matmul(x = x, y = W, transpose_x = tx, transpose_y = ty)[name = string("projection")];
  }} -> (y);
}}
"""

RETAIN_RE = re.compile(
    r"retain opts\s+iova_bufs=(0x[0-9a-f]+)\s+iova_text=(0x[0-9a-f]+)"
    r"\s+iova_kern=(0x[0-9a-f]+)\s+kern_slot=(\d+)")


class LayerWeights:
    """Open each source plane once; keep tiles as views until the BLOBFILE write."""

    def __init__(self, npy, layer):
        self.paths = weight_paths(npy, layer)
        self._planes = {}

    def plane(self, role):
        if role not in self._planes:
            self._planes[role] = np.load(self.paths[role], mmap_mode="r", allow_pickle=False)
        return self._planes[role]

    def shapes(self):
        return {role: self.plane(role).shape for role in self.paths}

    def tile(self, name, tiles):
        role, n_block, k_block = name.split("-")
        nb, kb = int(n_block[1:]), int(k_block[1:])
        _, _, n_t, k_t = tiles[role]
        n0, n1 = nb * n_t, (nb + 1) * n_t
        cols = slice(kb * k_t, (kb + 1) * k_t)
        if role != "gu":
            return self.plane(role)[n0:n1, cols]

        # Slice the projection width before stitching the gate/up row bands.
        # Tiles in one band borrow that map; crossing tiles allocate only
        # their own rows and columns, never the whole fused weight plane.
        gate, up = self.plane("gate"), self.plane("up")
        if gate.ndim != 2 or up.ndim != 2 or gate.shape[1] != up.shape[1]:
            return np.concatenate((gate, up), axis=0)[n0:n1, cols]
        cut = gate.shape[0]
        if gate.dtype != up.dtype:
            # Preserve NumPy's old concat promotion even for one-band tiles.
            return np.concatenate((gate[:, cols], up[:, cols]), axis=0)[n0:n1]
        if n1 <= cut:
            return gate[n0:n1, cols]
        if n0 >= cut:
            return up[n0 - cut:n1 - cut, cols]
        return np.concatenate((gate[n0:cut, cols], up[:n1 - cut, cols]), axis=0)


def tile_weights(npy, layer, name, tiles):
    """Return one tile; repeated emission uses a shared LayerWeights instead."""
    return LayerWeights(npy, layer).tile(name, tiles)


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
    copy = re.search(r"copy at \+(0x[0-9a-f]+)", plan)
    if not copy and "text_const=0)" not in plan:
        raise ValueError("no constant placement in plan for %s:\n%s" % (d, plan))
    return (*mo.groups(), copy[1] if copy else "0x0")


def pack_tile(converter, d, base, pack):
    """Write the H18G pack and derive retain opts from the same IOVA layout."""
    hwx = d / "out/program-0.hwx"
    manifest = d / "out/manifest.json"
    if converter.resolve() == PACKER:
        blob, plan = hwx2anep.build(hwx.read_bytes(), json.loads(manifest.read_text()),
                                   h18g=True, iova_base=base)
        bufs, text, kern = plan["buffers"][0]["addr"], plan["text_addr"], plan["kern_addr"]
        if kern is None:
            raise ValueError(f"{hwx}: shared-expert matmul has no kernel weights")
        pack.write_bytes(blob)
        return hex(bufs), hex(text), hex(kern), plan["kern_slot"], hex(plan["const_copy_offset"])

    # External converters still use their existing command-line contract.
    bufs, text, kern, slot, text_const = plan_opts(converter, d, base)
    subprocess.run(
        [sys.executable, str(converter), "--hwx", str(hwx), "--manifest", str(manifest),
         "--h18g", "--iova-base", hex(base), "-o", str(pack)],
        check=True, capture_output=True, text=True)
    return bufs, text, kern, int(slot), text_const


def build_one(milc, d, wt, rows):
    d.mkdir(parents=True, exist_ok=True)
    head = bytearray(128)
    # weights.bin BLOBFILE header (tests/h13_first_run/first_run.py:50)
    struct.pack_into("<IIQQ", head, 64, 0xDEADBEEF, 1, wt.nbytes, 128)
    # A contiguous FP16 tile writes straight from its buffer. A strided
    # tile materializes once, without a second bytes() or header+body copy.
    payload = np.ascontiguousarray(wt, np.float16)
    with (d / "weights.bin").open("wb") as f:
        f.write(head)
        f.write(memoryview(payload).cast("B"))
    n, k = wt.shape
    (d / "model.mil").write_text(MIL.format(rows=rows, n=n, k=k))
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
    ap.add_argument("--hwx2anep", type=pathlib.Path, default=PACKER,
                    help="converter override (defaults to the repository packer)")
    ap.add_argument("--layer", type=int, default=0)
    ap.add_argument("--prefix")
    ap.add_argument("--iova", type=lambda x: int(x, 0), default=0x30000000,
                    help="iova window base for program 0 (each program "
                         "gets +16MiB); give each layer a disjoint base "
                         "for multi-layer residency")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--fused", action="store_true", help="force the existing four-tile fused layout; overrides --tiles")
    mode.add_argument("--legacy-tiles", action="store_true", help="force the 48-tile 256x256 control")
    ap.add_argument("--tiles", help="explicit JSON {mat: [nb, kb, n_tile, k_tile]}")
    args = ap.parse_args()
    if args.legacy_tiles and args.tiles is not None:
        ap.error("--legacy-tiles and --tiles cannot be combined")

    custom = ({m: tuple(t) for m, t in json.loads(args.tiles).items()}
              if args.tiles is not None and not args.fused else None)
    weights = LayerWeights(args.npy, args.layer)
    shapes = (weights.shapes()
              if args.rows == 8 and not (args.fused or args.legacy_tiles or custom is not None) else {})
    tiles = select_tiles(args.rows, shapes, fused=args.fused, legacy=args.legacy_tiles, custom=custom)
    provenance = {
        "layer": args.layer,
        "weights_sha256": weight_fingerprints(args.npy, args.layer),
        "milc_sha256": fingerprint(shutil.which(args.milc) or args.milc),
        "hwx2anep_sha256": fingerprint(args.hwx2anep),
    }

    prefix = args.prefix or ("q4sx%d" % args.rows + ("-fused" if "gu" in tiles else ""))
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    programs = {}
    for i, name in enumerate(names_of(tiles)):
        pack = out / ("%s-l%02d-%s.anep" % (prefix, args.layer, name))
        d = out / ("work-%s" % name)
        wt = weights.tile(name, tiles)
        base = args.iova + i * WINDOW
        build_one(args.milc, d, wt, args.rows)
        bufs, text, kern, slot, text_const = pack_tile(args.hwx2anep, d, base, pack)
        programs[name] = {"file": pack.name, "bufs": bufs, "text": text,
                          "text_const": text_const, "kern": kern,
                          "kern_slot": slot}
        print("built", i, name, flush=True)
    spec = out / ("spec-%s.json" % prefix)
    spec.write_text(json.dumps({"rows": args.rows, "tiles": tiles,
                                "programs": programs, "provenance": provenance}, indent=1))
    print("wrote", spec, "with", len(programs), "programs")


if __name__ == "__main__":
    main()
