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

Performance:
  `repack()` uses a zero-copy NumPy buffer scatter over `kern` by default
  (bit-for-bit identical to the scalar `repack_scalar()` reference). When
  repacking multiple weight matrices or layers against the same read map,
  `compile_plan(positions)` precomputes the scatter indices and aliasing
  metadata once so `plan.apply(kern, weights)` avoids per-call Python
  dict/loop overhead.

CLI:
  kern_repack.py BLOB.kern W.npy MAP.json -o OUT.kern
  W.npy: float32 [32, C] dense weights, W[j,c] for j=0..31, column c.
"""
from __future__ import annotations

import argparse
import json
import math
import struct
import sys
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class RepackPlan:
    """Pre-compiled zero-copy scatter plan for a kern read-position map."""

    rows: np.ndarray
    cols: np.ndarray
    col_ids: np.ndarray
    is_uniform_32: bool
    fp16_pos: np.ndarray
    uniq_fp16_pos: np.ndarray
    uniq_word_idx: np.ndarray
    first_idx: np.ndarray
    inv: np.ndarray
    dup_mask: np.ndarray
    has_aliases: bool
    fp32_aligned: bool
    unique_count: int
    min_col: int
    max_col: int
    min_off: int
    max_end: int

    def apply(self, kern: bytearray, weights: np.ndarray) -> tuple[bytearray, int]:
        """Scatter `weights[j, c]` into `kern` in place using zero-copy views."""
        nj, nc = weights.shape
        if nj != 32:
            raise ValueError("weights must be [32, C] (j-major); got %d rows"
                             % nj)
        if self.unique_count == 0:
            return kern, 0
        if self.min_col < 0 or self.max_col >= nc:
            bad_col = self.min_col if self.min_col < 0 else self.max_col
            raise ValueError("map column %d outside weight width 0..%d"
                             % (bad_col, nc - 1))
        n_bytes = len(kern)
        if self.min_off < 0 or self.max_end > n_bytes:
            bad_mask = (self.fp16_pos < 0) | (self.fp16_pos * 2 + 4 > n_bytes)
            idx = int(np.flatnonzero(bad_mask)[0])
            raise ValueError("column %d read %d at fp16 %d is outside"
                             " the blob (%d bytes)"
                             % (int(self.cols[idx]), int(self.rows[idx]),
                                int(self.fp16_pos[idx]), n_bytes))

        if self.is_uniform_32:
            # Column-major gather followed by transpose yields exact (c, j) order.
            raw_vals = weights[:, self.col_ids].T.reshape(-1)
        else:
            raw_vals = weights[self.rows, self.cols]

        if self.has_aliases:
            first_vals = raw_vals[self.first_idx]
            mismatch = np.flatnonzero(
                self.dup_mask & (raw_vals != first_vals[self.inv]))
            if mismatch.size > 0:
                idx = int(mismatch[0])
                idx0 = int(self.first_idx[self.inv[idx]])
                raise ValueError(
                    "columns %d(j=%d) and %d(j=%d) read the same fp16"
                    " %d with different weights (%r vs %r)"
                    % (int(self.cols[idx0]), int(self.rows[idx0]),
                       int(self.cols[idx]), int(self.rows[idx]),
                       int(self.fp16_pos[idx]),
                       raw_vals[idx0], raw_vals[idx]))
            write_vals = first_vals
        else:
            write_vals = raw_vals

        # w70/w82: the scalar struct.pack_into path raised OverflowError on a
        # weight outside fp32 range; the vectorized cast would silently write
        # inf and ship a corrupt kern blob. Both paths now share one contract:
        # a non-finite input is refused as such, and a finite input that falls
        # outside fp32 range is refused as out-of-range.
        if not np.isfinite(write_vals).all():
            raise OverflowError("non-finite weight: %r"
                                % (write_vals[np.argmax(~np.isfinite(write_vals))],))
        vals_f32 = np.asarray(write_vals, dtype="<f4")
        if not np.isfinite(vals_f32).all():
            raise OverflowError("weight outside fp32 range: %r" % (write_vals[np.argmax(~np.isfinite(vals_f32))],))
        if self.fp32_aligned:
            view = np.frombuffer(kern, dtype="<f4", count=n_bytes // 4)
            view[self.uniq_word_idx] = vals_f32
            del view
        else:
            view16 = np.frombuffer(kern, dtype="<u2", count=n_bytes // 2)
            words16 = np.ascontiguousarray(vals_f32).view("<u2").reshape(-1, 2)
            view16[self.uniq_fp16_pos] = words16[:, 0]
            view16[self.uniq_fp16_pos + 1] = words16[:, 1]
            del view16
        return kern, self.unique_count


def compile_plan(positions: dict[int, list[int]], *,
                 n_bytes: int | None = None,
                 width: int | None = None) -> RepackPlan:
    """Pre-compile a position map into contiguous scatter indices.

    Validates column width and blob bounds eagerly when `width` / `n_bytes`
    are provided; `RepackPlan.apply()` re-checks O(1) bounds against the live
    `weights` and `kern` passed at scatter time.
    """
    if not positions:
        empty = np.empty(0, dtype=np.int64)
        return RepackPlan(
            rows=empty, cols=empty, col_ids=empty, is_uniform_32=False,
            fp16_pos=empty, uniq_fp16_pos=empty, uniq_word_idx=empty,
            first_idx=empty, inv=empty, dup_mask=np.empty(0, dtype=bool),
            has_aliases=False, fp32_aligned=True,
            unique_count=0, min_col=0, max_col=-1, min_off=0, max_end=0,
        )

    col_list = list(positions.keys())
    pos_lists = list(positions.values())
    if width is not None:
        for c in col_list:
            if c < 0 or c >= width:
                raise ValueError("map column %d outside weight width 0..%d"
                                 % (c, width - 1))

    is_uniform_32 = all(len(ps) == 32 for ps in pos_lists)
    if is_uniform_32:
        col_ids = np.asarray(col_list, dtype=np.int64)
        fp16_pos = np.asarray(pos_lists, dtype=np.int64).reshape(-1)
        cols = np.repeat(col_ids, 32)
        rows = np.tile(np.arange(32, dtype=np.int64), len(col_list))
    else:
        col_ids = np.empty(0, dtype=np.int64)
        col_chunks = []
        row_chunks = []
        pos_chunks = []
        for c, ps in zip(col_list, pos_lists):
            k = len(ps)
            if k == 0:
                continue
            col_chunks.append(np.full(k, c, dtype=np.int64))
            row_chunks.append(np.arange(k, dtype=np.int64))
            pos_chunks.append(np.asarray(ps, dtype=np.int64))
        if not pos_chunks:
            empty = np.empty(0, dtype=np.int64)
            return RepackPlan(
                rows=empty, cols=empty, col_ids=empty, is_uniform_32=False,
                fp16_pos=empty, uniq_fp16_pos=empty, uniq_word_idx=empty,
                first_idx=empty, inv=empty, dup_mask=np.empty(0, dtype=bool),
                has_aliases=False, fp32_aligned=True, unique_count=0,
                min_col=0, max_col=-1, min_off=0, max_end=0,
            )
        cols = np.concatenate(col_chunks)
        rows = np.concatenate(row_chunks)
        fp16_pos = np.concatenate(pos_chunks)

    min_col = int(cols.min())
    max_col = int(cols.max())
    min_pos = int(fp16_pos.min())
    max_pos = int(fp16_pos.max())
    min_off = min_pos * 2
    max_end = max_pos * 2 + 4

    if n_bytes is not None and (min_off < 0 or max_end > n_bytes):
        bad_mask = (fp16_pos < 0) | (fp16_pos * 2 + 4 > n_bytes)
        idx = int(np.flatnonzero(bad_mask)[0])
        raise ValueError("column %d read %d at fp16 %d is outside"
                         " the blob (%d bytes)"
                         % (int(cols[idx]), int(rows[idx]),
                            int(fp16_pos[idx]), n_bytes))

    uniq_pos, first_idx, inv = np.unique(
        fp16_pos, return_index=True, return_inverse=True)
    inv = inv.ravel()
    unique_count = int(uniq_pos.size)
    has_aliases = unique_count < int(fp16_pos.size)

    # w82: distinct positions one fp16 slot apart write overlapping 4-byte
    # spans. The scalar path's dict-order writes and the vectorized scatter
    # leave different bytes in the shared half-word, so a caller-built map
    # that overlaps is refused instead of diverging silently.
    adjacent = np.flatnonzero(np.diff(uniq_pos) == 1)
    if adjacent.size:
        i = int(adjacent[0])
        raise ValueError(
            "fp16 positions %d and %d overlap: each read writes 4 bytes, so"
            " adjacent slots share 2 bytes and the paths write them in"
            " different orders"
            % (int(uniq_pos[i]), int(uniq_pos[i + 1])))
    if has_aliases:
        uniq_fp16_pos = uniq_pos
        dup_mask = np.arange(fp16_pos.size, dtype=np.intp) != first_idx[inv]
    else:
        uniq_fp16_pos = fp16_pos
        first_idx = np.empty(0, dtype=np.intp)
        inv = np.empty(0, dtype=np.intp)
        dup_mask = np.empty(0, dtype=bool)

    fp32_aligned = bool(np.all((uniq_fp16_pos & 1) == 0))
    uniq_word_idx = (uniq_fp16_pos >> 1) if fp32_aligned else np.empty(0, dtype=np.int64)

    return RepackPlan(
        rows=rows,
        cols=cols,
        col_ids=col_ids,
        is_uniform_32=is_uniform_32,
        fp16_pos=fp16_pos,
        uniq_fp16_pos=uniq_fp16_pos,
        uniq_word_idx=uniq_word_idx,
        first_idx=first_idx,
        inv=inv,
        dup_mask=dup_mask,
        has_aliases=has_aliases,
        fp32_aligned=fp32_aligned,
        unique_count=unique_count,
        min_col=min_col,
        max_col=max_col,
        min_off=min_off,
        max_end=max_end,
    )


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


def repack_scalar(kern, weights, positions):
    """Reference scalar implementation of `repack()` for parity & ABBA checks."""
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
        # w82 parity: plan.apply refuses a non-finite input; the scalar arm
        # must too (struct.pack writes inf/nan silently), so both raise the
        # same OverflowError family.
        if not math.isfinite(val):
            raise OverflowError("non-finite weight: %r" % (val,))
        struct.pack_into("<f", kern, off, val)
    return kern, len(writes)


def repack(kern, weights, positions, *, plan: RepackPlan | None = None):
    """Write weights[j, c] as fp32 at kern byte 2*positions[c][j].

    kern: bytearray of the kern blob (modified in place; also returned).
    weights: numpy array shape (32, C) — row j, column c. Columns beyond
        the map are ignored; map columns beyond the weight width error.
    plan: optional pre-compiled `RepackPlan` from `compile_plan(positions)`
        for amortized multi-layer / repeated weight updates.
    Returns (kern, words_written).
    """
    if plan is not None:
        return plan.apply(kern, weights)
    nj, nc = weights.shape
    if nj != 32:
        raise ValueError("weights must be [32, C] (j-major); got %d rows"
                         % nj)
    compiled = compile_plan(positions, n_bytes=len(kern), width=nc)
    return compiled.apply(kern, weights)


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
