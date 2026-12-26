#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Emit bias-free Q/K/V projection tiles and split their output without copying.

The packed arm places logical Q, K and V consecutively before aligning the
output. The control aligns each projection independently on the same grid.
The native runner uses the dense H18G fused [64,1024] x [512,1024] cell;
it does not rewrite or shrink sector-strided HWX/ANEP surfaces.
"""

from __future__ import annotations

import argparse
import json
import os
import struct
import subprocess
import time
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from ane_chain import AccelResident, parse_anep
from ane_shexp_build import MIL  # Same FP16 matmul/BLOBFILE lowering as the shared-expert compiler.
from ane_wavefront import run_paired

SCHEMA = "ane-qkv-projection-v1"
ROLES = ("q", "k", "v")
ARMS = ("fused", "separate")
CHANNEL_BYTES = 64
ITEM_BYTES = 2


def _align(value, count):
    return (value + count - 1) // count * count


@dataclass(frozen=True)
class Grid:
    rows: int = 64
    k: int = 1024
    n: int = 512
    bundle_tiles: int = 16

    def __post_init__(self):
        if min(self.rows, self.k, self.n, self.bundle_tiles) < 1 or self.n % (CHANNEL_BYTES // ITEM_BYTES):
            raise ValueError("use a positive grid with N a multiple of 32 FP16 channels (64 bytes)")
        if self.bundle_tiles > 16:
            raise ValueError("a native bundle can hold at most 16 resident programs")


NATIVE = Grid()


@dataclass(frozen=True)
class Geometry:
    inputs: int
    query_heads: int
    kv_heads: int
    head_dim: int
    value_dim: int

    def __post_init__(self):
        if min(self.inputs, self.query_heads, self.kv_heads, self.head_dim, self.value_dim) < 1:
            raise ValueError("QKV dimensions must be positive")
        if self.query_heads % self.kv_heads:
            raise ValueError("query_heads must be a multiple of kv_heads")

    def heads(self):
        return ((self.query_heads, self.head_dim), (self.kv_heads, self.head_dim), (self.kv_heads, self.value_dim))


@dataclass(frozen=True)
class Layout:
    starts: tuple[int, int, int]
    outputs: int   # includes padded columns


def layout_for(geometry: Geometry, grid: Grid, arm: str) -> Layout:
    widths = [heads * dim for heads, dim in geometry.heads()]
    if arm == "separate":
        widths = [_align(width, grid.n) for width in widths]
    elif arm != "fused":
        raise ValueError(f"unknown QKV arm {arm}")
    q, k, v = widths
    return Layout((0, q, q + k), _align(q + k + v, grid.n))


def split_projection(projected: np.ndarray, geometry: Geometry, layout: Layout) -> dict[str, np.ndarray]:
    """Expose [tokens,heads,head_dim] views; neither seams nor tails copy."""
    return {role: projected[:, start:start + heads * dim].reshape(len(projected), heads, dim)
            for role, start, (heads, dim) in zip(ROLES, layout.starts, geometry.heads(), strict=True)}


def _validate_weights(weights, geometry):
    for role, (heads, dim) in zip(ROLES, geometry.heads(), strict=True):
        if weights[role].shape != (heads * dim, geometry.inputs):
            raise ValueError(f"{role}.weight must have shape {(heads * dim, geometry.inputs)}")


def _bundles(geometry: Geometry, grid: Grid, layout: Layout) -> Iterator[tuple[int, int, int]]:
    """Reduction start, output start and output width, in canonical sum order."""
    bundle_width = grid.n * grid.bundle_tiles
    for k in range(0, geometry.inputs, grid.k):
        for n in range(0, layout.outputs, bundle_width):
            yield k, n, min(bundle_width, layout.outputs - n)


def pack_weights(weights, geometry, grid, layout, k, start, width):
    """Pack a bank directly; only physical tail / inactive columns are zero."""
    packed = np.zeros((width, grid.k), dtype="<f2")
    k_stop = min(k + grid.k, geometry.inputs)
    for role, offset in zip(ROLES, layout.starts, strict=True):
        matrix = weights[role]
        lo, hi = max(start, offset), min(start + width, offset + matrix.shape[0])
        if lo < hi:
            packed[lo - start:hi - start, :k_stop - k] = matrix[lo - offset:hi - offset, k:k_stop]
    return packed


def _write_source(directory, matrix, rows):
    directory.mkdir(parents=True)
    n, k = matrix.shape
    (directory / "model.mil").write_text(MIL.format(rows=rows, n=n, k=k))
    header = bytearray(128)
    struct.pack_into("<IIQQ", header, 64, 0xDEADBEEF, 1, matrix.nbytes, 128)
    with (directory / "weights.bin").open("wb", buffering=0) as file:
        file.write(header)
        matrix.tofile(file)


def _native_entries(directory, grid, width, indices=None):
    """Accept only dense multi-row tiles; refuse per-row/sector emit fallback."""
    out = directory / "out"
    manifest = json.loads((out / "manifest.json").read_text())
    programs = manifest["programs"]
    if manifest.get("fusedRows") != grid.rows or len(programs) != width // grid.n:
        raise ValueError(f"{out}: compiler did not emit one native fused program per column tile")
    entries = []
    for i, program in enumerate(sorted(programs, key=lambda item: item["outputColumns"][0])):
        if program.get("fusedRows") != grid.rows or program["outputColumns"] != [i * grid.n, (i + 1) * grid.n]:
            raise ValueError(f"{out}: unexpected fused tile order or extent")
        if indices is not None and i not in indices:
            continue
        blob = (out / program["file"]).read_bytes()
        _, ios = parse_anep(blob)
        inputs = [(bid, size) for bid, direction, size, _, _ in ios if direction == 0]
        outputs = [(bid, size) for bid, direction, size, _, _ in ios if direction == 1]
        if (len(inputs) != 1 or inputs[0][1] != grid.rows * grid.k * ITEM_BYTES
                or len(outputs) != 1 or outputs[0][1] != grid.rows * grid.n * ITEM_BYTES):
            raise ValueError(f"{out}: expected dense FP16 QKV tile surfaces")
        entries.append((blob, program["runProg"], inputs[0][0], outputs[0][0]))
    return entries


def build_projection(weights, geometry, grid, out: Path, compiler: Path | None = None):
    """Write both matched arms and optionally compile the proven native cell."""
    _validate_weights(weights, geometry)
    if compiler and (grid.rows, grid.k, grid.n) != (NATIVE.rows, NATIVE.k, NATIVE.n):
        raise ValueError("native compilation is limited to the audited H18G m64/k1024/n512 cell")
    out.mkdir(parents=True)
    if compiler:
        zero = out / "compile-input.fp16"
        with zero.open("wb") as file:
            file.truncate(grid.rows * grid.k * ITEM_BYTES)
    for arm in ARMS:
        layout = layout_for(geometry, grid, arm)
        for k, n, width in _bundles(geometry, grid, layout):
            directory = out / arm / f"k{k}-n{n}"
            _write_source(directory, pack_weights(weights, geometry, grid, layout, k, n, width), grid.rows)
            if compiler:
                subprocess.run([str(compiler.resolve()), "--target", "H18G", "--mil", str(directory / "model.mil"),
                                "--model-root", str(directory), "--output", str(directory / "out"), "--input", str(zero)],
                               env={**os.environ, "MIL_HWXC_H18G_MATVEC_N": str(grid.n)}, check=True)
                _native_entries(directory, grid, width)
    if compiler:
        zero.unlink()
    spec = {"schema": SCHEMA, "geometry": asdict(geometry), "grid": asdict(grid), "native_h18g": bool(compiler)}
    (out / "qkv.json").write_text(json.dumps(spec, indent=2) + "\n")
    return spec


def _live_tile_slices(start, width, grid, intervals):
    """Translate physical tile columns to live columns in the output backing."""
    for n in range(start, start + width, grid.n):
        copies = []
        for physical, dense, cols in intervals:
            lo, hi = max(n, physical), min(n + grid.n, physical + cols)
            if lo < hi:
                copies.append((slice(lo - n, hi - n), slice(dense + lo - physical, dense + hi - physical)))
        yield copies


def _run_tiles(x, geometry, grid, arm, open_bank, *, lanes=1):
    """Shard physical N tiles, keeping each column's K reduction on one lane."""
    layout = layout_for(geometry, grid, arm)
    dense_layout = layout_for(geometry, grid, "fused")
    widths = tuple(heads * dim for heads, dim in geometry.heads())
    logical = sum(widths)
    # With packed seams one slice per tile spans any role boundaries. The
    # control also skips writes to padded channels, so only the device ABI
    # pays the physical alignment cost in the matched comparison.
    intervals = ((0, 0, logical),) if layout.starts == dense_layout.starts else tuple(
        zip(layout.starts, dense_layout.starts, widths, strict=True))
    projected = np.zeros((len(x), logical), dtype=np.float32)
    timings = [(0, 0, 0)] * lanes

    def run_lane(lane):
        scratch = np.empty((grid.rows, grid.k), dtype="<f2")
        calls = wall_ns = engine_ns = 0
        for k, n, width in _bundles(geometry, grid, layout):
            # Global column parity keeps ownership stable across banks
            # (including one-tile banks) and K slices.
            first = (lane - n // grid.n) % lanes
            indices = range(first, width // grid.n, lanes)
            if not indices:
                continue
            live_slices = tuple(_live_tile_slices(n, width, grid, intervals))
            k_len = min(grid.k, geometry.inputs - k)
            with open_bank(lane, k, n, width, indices) as invoke:
                for row in range(0, len(x), grid.rows):
                    size = min(grid.rows, len(x) - row)
                    stop = row + size
                    if size < grid.rows or k_len < grid.k:
                        scratch.fill(0)
                    scratch[:size, :k_len] = x[row:stop, k:k + k_len]
                    payload = scratch.tobytes()
                    for i in indices:
                        start_ns = time.monotonic_ns()
                        ns, output = invoke(i, payload)
                        wall_ns += time.monotonic_ns() - start_ns
                        engine_ns += ns
                        calls += 1
                        tile = np.frombuffer(output, dtype="<f2").reshape(grid.rows, grid.n)
                        # The other lane never touches these output columns.
                        for src, dst in live_slices[i]:
                            projected[row:stop, dst] += tile[:size, src]
        timings[lane] = (calls, wall_ns, engine_ns)

    if lanes == 2:
        # Each lane retains, executes and frees its own banks without a
        # rendezvous until the complete projection is ready.
        run_paired([(run_lane, (1,)), (run_lane, (0,))])
    else:
        run_lane(0)
    calls, walls, engines = zip(*timings)
    return split_projection(projected, geometry, dense_layout), {
        "calls": sum(calls), "calls_per_engine": list(calls),
        "call_wall_ns": sum(walls), "engine_ns": sum(engines),
    }


def run_native(session, root, spec, arm, x, *, peer=None):
    """Run a compiled projection on one or two independent AccelResident sessions."""
    if spec.get("schema") != SCHEMA or not spec["native_h18g"]:
        raise ValueError("run requires native H18G projection packs, not MIL-only sources")
    geometry, grid = Geometry(**spec["geometry"]), Grid(**spec["grid"])
    if x.ndim != 2 or x.shape[1] != geometry.inputs:
        raise ValueError(f"activations must have shape [tokens,{geometry.inputs}]")
    if peer is session or (peer is not None and getattr(peer, "path", None)
                           and os.path.samefile(peer.path, session.path)):
        raise ValueError("dual QKV dispatch needs distinct engines")
    sessions = (session,) if peer is None else (session, peer)

    @contextmanager
    def open_bank(lane, k, n, width, indices):
        engine = sessions[lane]
        entries = _native_entries(root / arm / f"k{k}-n{n}", grid, width, indices)
        handles = {}
        with ExitStack() as stack:
            for i, (blob, opts, in_id, out_id) in zip(indices, entries, strict=True):
                handle = engine.retain_mem(blob, opts["bufs"], opts["text"], opts["text_const"],
                                           opts["kern"], opts["kern_slot"])
                stack.callback(engine.free, handle)
                handles[i] = handle, in_id, out_id

            def invoke(i, payload):
                handle, in_id, out_id = handles[i]
                ns, _, outputs = engine.call_multi(handle, [(in_id, payload)],
                                                   [(out_id, grid.rows * grid.n * ITEM_BYTES)])
                return ns, outputs[0]

            yield invoke

    return _run_tiles(x, geometry, grid, arm, open_bank, lanes=len(sessions))


def estimate(geometry: Geometry, grid: Grid, tokens: int, *, io_bytes_per_s: float,
             gemm_flops_per_s: float, call_s: float) -> dict:
    """Matched resident-call model; transfer bytes are ABI bytes, not DRAM counters."""
    if min(tokens, io_bytes_per_s, gemm_flops_per_s) <= 0 or call_s < 0:
        raise ValueError("provide positive tokens and effective transfer/GEMM rates and nonnegative call cost")
    row_blocks = _align(tokens, grid.rows) // grid.rows
    k_tiles = _align(geometry.inputs, grid.k) // grid.k
    logical = sum(heads * dim for heads, dim in geometry.heads())
    model = {}
    for arm in ARMS:
        layout = layout_for(geometry, grid, arm)
        calls = row_blocks * k_tiles * (layout.outputs // grid.n)
        read = calls * grid.rows * grid.k * ITEM_BYTES
        write = calls * grid.rows * grid.n * ITEM_BYTES
        padded_channels = grid.rows * row_blocks * k_tiles * (layout.outputs - logical) * ITEM_BYTES
        flops = calls * 2 * grid.rows * grid.k * grid.n
        seconds = calls * call_s + (read + write) / io_bytes_per_s + flops / gemm_flops_per_s
        model[arm] = {"calls": calls, "input_bytes": read, "output_bytes": write,
                      "channel_padding_bytes": padded_channels,
                      "packed_weight_bytes": k_tiles * grid.k * layout.outputs * ITEM_BYTES,
                      "gemm_flops": flops, "modeled_seconds": seconds, "modeled_projection_tok_s": tokens / seconds}
    return model


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    build = sub.add_parser("build", help="emit matched QKV MIL sources and optionally native H18G ANEP")
    build.add_argument("--weights", required=True, type=Path, help="NPZ with [out,in] arrays q, k, v (no bias)")
    build.add_argument("--query-heads", required=True, type=int)
    build.add_argument("--kv-heads", required=True, type=int)
    build.add_argument("--head-dim", required=True, type=int)
    build.add_argument("--value-dim", type=int)
    build.add_argument("--out", required=True, type=Path)
    build.add_argument("--compiler", type=Path, help="mil-hwxc with the native H18G fused matmul emitter")
    for key, value in asdict(NATIVE).items():
        build.add_argument("--" + key.replace("_", "-"), type=int, default=value)

    run = sub.add_parser("run", help="run one native H18G arm with caller-supplied activations")
    run.add_argument("spec", type=Path)
    run.add_argument("--input", required=True, type=Path, help="NPY [tokens,input_channels]")
    run.add_argument("--output", required=True, type=Path, help="output NPZ with logical q,k,v heads")
    run.add_argument("--device", required=True, action="append",
                     help="an ANE /dev/accel node; repeat for dual-engine dispatch")
    run.add_argument("--arm", choices=ARMS, required=True)

    model = sub.add_parser("model", help="compare matching projection costs, without opening a device")
    model.add_argument("spec", type=Path)
    model.add_argument("--tokens", required=True, type=int)
    model.add_argument("--io-bytes-per-s", required=True, type=float)
    model.add_argument("--gemm-flops-per-s", required=True, type=float)
    model.add_argument("--call-s", required=True, type=float)

    args = parser.parse_args(argv)
    if args.cmd == "build":
        with np.load(args.weights, allow_pickle=False) as archive:
            weights = {role: archive[role] for role in ROLES}
        value_dim = args.head_dim if args.value_dim is None else args.value_dim
        geometry = Geometry(weights["q"].shape[1], args.query_heads, args.kv_heads, args.head_dim, value_dim)
        grid = Grid(args.rows, args.k, args.n, args.bundle_tiles)
        build_projection(weights, geometry, grid, args.out, args.compiler)
        return 0

    spec = json.loads(args.spec.read_text())
    if args.cmd == "run":
        x = np.load(args.input, allow_pickle=False)
        if len(args.device) > 2:
            parser.error("run accepts at most two --device nodes")
        with ExitStack() as stack:
            session, *peers = [stack.enter_context(closing(AccelResident(path).open()))
                               for path in args.device]
            output, report = run_native(session, args.spec.parent, spec, args.arm, x,
                                        peer=peers[0] if peers else None)
        np.savez(args.output, **output)
        print(json.dumps({"arm": args.arm, "tokens": len(x), **report}, indent=2))
    else:
        report = estimate(Geometry(**spec["geometry"]), Grid(**spec["grid"]), args.tokens,
                          io_bytes_per_s=args.io_bytes_per_s, gemm_flops_per_s=args.gemm_flops_per_s, call_s=args.call_s)
        print(json.dumps(report, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())