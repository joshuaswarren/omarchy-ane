#!/usr/bin/env python3
"""Kern weight repack for the matvec read map g(j,c).

The matvec engine reads each output column's 32 weights as fp32 words at
column-dependent, non-contiguous positions in the kern surface — dense
row-major packing samples a shuffled subset of the blob, which is the
[64,1024] -> [64,32] discrepancy's mechanism (m6 kern probes, kzA/kzB/kzC).

This module patches an existing kern blob IN PLACE at the decoded read
positions: fp16 index g(j,c) := W[j,c] as a little-endian fp32 at byte
offset 2*g(j,c). Everything else in the blob is preserved.

The position map is a parameter, not a baked model: pass the table the
kmark/lr/pramp probes decode, or a model dict for an interim guess.

positions format (JSON):
  {"columns": {"0": [p0, p1, ..., p31], "1": [...], ...}}
  — 32 fp16 indices per column; all must be even (fp32-aligned).

CLI:
  kern_repack.py BLOB.kern W.npy MAP.json -o OUT.kern
  W.npy: float32 [32, C] dense weights, W[j,c] for j=0..31, column c.
"""
import argparse
import json
import struct
import sys


def load_map(path):
    """Return positions[c] -> list of 32 fp16 indices."""
    with open(path) as fh:
        d = json.load(fh)
    cols = d["columns"]
    pos = {int(c): [int(p) for p in ps] for c, ps in cols.items()}
    for c, ps in pos.items():
        if len(ps) != 32:
            raise ValueError("column %d has %d positions, need 32"
                             % (c, len(ps)))
        bad = [p for p in ps if p % 2 or p < 0]
        if bad:
            raise ValueError("column %d has odd or negative fp16 positions"
                             " %s (reads are fp32-aligned, non-negative)"
                             % (c, bad[:4]))
    return pos


def repack(kern, weights, positions):
    """Write weights[j, c] as fp32 at kern byte 2*positions[c][j].

    kern: bytearray of the kern blob (modified in place; also returned).
    weights: numpy array shape (32, C) — row j, column c. Columns beyond
        the map are ignored; map columns beyond the weight width error.
    Returns (kern, words_written).
    """
    nj, nc = weights.shape
    if nj != 32:
        raise ValueError("weights must be [32, C] (j-major); got %d rows"
                         % nj)
    n_bytes = len(kern)
    writes = {}
    for c, ps in positions.items():
        if c < 0 or c >= nc:
            raise ValueError("map column %d outside weight width 0..%d"
                             % (c, nc - 1))
        for j, p in enumerate(ps):
            off = p * 2
            if off < 0 or off + 4 > n_bytes:
                raise ValueError("column %d read %d at fp16 %d is outside"
                                 " the blob (%d bytes)"
                                 % (c, j, p, n_bytes))
            val = weights[j, c]
            if off in writes:
                c0, j0, v0 = writes[off]
                if v0 != val:
                    raise ValueError(
                        "columns %d(j=%d) and %d(j=%d) read the same fp16"
                        " %d with different weights (%r vs %r)"
                        % (c0, j0, c, j, p, v0, val))
                continue
            writes[off] = (c, j, val)
    for off, (_, _, val) in writes.items():
        struct.pack_into("<f", kern, off, val)
    return kern, len(writes)


def simulate_read(kern, positions, c):
    """Engine-side view: the 32 fp32 words column c would consume."""
    return [struct.unpack_from("<f", kern, p * 2)[0]
            for p in positions[c]]


def stride2_map(base_fn, ncols):
    """Model family: column c reads at base_fn(c) + 2j (probe-fit shape).
    Returns a positions dict in the load_map format."""
    return {c: [base_fn(c) + 2 * j for j in range(32)]
            for c in range(ncols)}


def main(argv):
    ap = argparse.ArgumentParser(
        description="Patch a kern blob IN PLACE at the decoded read positions")
    ap.add_argument("blob", help="input kern blob (modified and written out)")
    ap.add_argument("weights", help="float32 [32, C] dense weights, .npy")
    ap.add_argument("map", help="positions JSON (see docstring)")
    ap.add_argument("-o", "--output", required=True, help="output kern path")
    args = ap.parse_args(argv[1:])
    import numpy as np
    with open(args.blob, "rb") as fh:
        blob = bytearray(fh.read())
    w = np.load(args.weights, allow_pickle=False)
    pos = load_map(args.map)
    kern, n = repack(blob, w, pos)
    with open(args.output, "wb") as fh:
        fh.write(kern)
    print("wrote %s (%d weight words across %d columns)"
          % (args.output, n, len(pos)))


if __name__ == '__main__':
    main(sys.argv)
