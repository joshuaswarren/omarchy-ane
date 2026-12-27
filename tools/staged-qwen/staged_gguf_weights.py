#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Materialize the staged runner's tied GGUF weights in one dequant pass."""

from __future__ import annotations

import numpy as np

HEAD_CHUNK_ROWS = 1024


def load_host_weights(path, *, chunk_rows=HEAD_CHUNK_ROWS):
    """Return (FP16 embedding, FP16 norm, C-order FP32 head.T, GGUF fields).

    Keep the staged decoder's dtype rules and contiguous transposed head;
    avoid a second dequantization and the full untransposed FP32 allocation.
    """
    from gguf import GGUFReader
    from gguf.quants import dequantize

    reader = GGUFReader(path)
    tensors = {t.name: t for t in reader.tensors}

    def decode(tensor, rows):
        # Preserve the staged runner's existing raw-tensor branch.
        return rows if tensor.tensor_type == 30 else dequantize(rows, tensor.tensor_type)

    tied = tensors["token_embd.weight"]
    data = np.asarray(tied.data)
    first = decode(tied, data[:chunk_rows])
    emb = np.empty((len(data), first.shape[1]), dtype=np.float16)
    head_t = np.empty((first.shape[1], len(data)), dtype=np.float32)
    emb[:len(first)] = first
    head_t[:, :len(first)] = first.T
    del first
    for start in range(chunk_rows, len(data), chunk_rows):
        stop = min(start + chunk_rows, len(data))
        chunk = decode(tied, data[start:stop])
        emb[start:stop] = chunk
        head_t[:, start:stop] = chunk.T

    norm = tensors["output_norm.weight"]
    final_norm = decode(norm, np.asarray(norm.data)).astype(np.float16)
    return emb, final_norm, head_t, reader.fields
