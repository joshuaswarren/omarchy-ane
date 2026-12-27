# SPDX-License-Identifier: MIT
"""Host side of a Gemma 4 E4B four-layer ANE draft step (NumPy only).

Layout: https://huggingface.co/KamilPyc/gemma-4-E4B-it-coreai/tree/main/recipe
The q4_0 QAT assistant supplies floating embeddings, not Q4_0 blocks. Only
its auxiliary vocabulary scan is packed here, separately from the FP16 graph.
"""

from dataclasses import dataclass

import numpy as np

CENTROIDS, ROWS, WIDTH = 2048, 128, 256
VOCAB = CENTROIDS * ROWS
RING, WINDOW = 544, 512


def draft_inputs(kv_cache, time_step, *, context):
    """Return the RoPE position and trimmed KV/mask feeds for a Linux adapter.

    time_step counts valid decoder tokens. Borrow only the last layer of each
    group, retaining the layer axis; consume before the next decoder update.
    This is not the full-cache ABI of the original LiteRT model.
    """
    if not isinstance(context, (int, np.integer)):
        raise ValueError("context must be an integer")
    if (isinstance(time_step, bool) or not isinstance(time_step, (int, np.integer))
            or not 1 <= time_step <= context):
        raise ValueError("time_step must be a valid token count within context")
    step = int(time_step)
    feeds = {}
    for group, layers, slots, dim in [(0, 20, RING, 256), (1, 4, context, 512)]:
        for role, axes in [("k", (slots, dim)), ("v", (dim, slots))]:
            name = f"kv_cache_{role}_{group}"
            array = kv_cache[name]
            if array.shape != (layers, 2, *axes) or array.dtype != np.float16:
                raise ValueError(f"{name}: expected FP16 {(layers, 2, *axes)}")
            feeds[name] = array[-1:]
            feeds[name].flags.writeable = False

    # Mask physical slots instead of gathering the ring into chronological order.
    local = np.full((1, 1, 1, RING), -100, dtype=np.float32)
    local[..., np.arange(max(0, step - WINDOW), step) % RING] = 0
    full = np.full((1, 1, 1, context), -100, dtype=np.float32)
    full[..., :step] = 0
    return step - 1, {**feeds, "mask_local": local, "mask_global": full}


@dataclass(frozen=True)
class DraftTable:
    weights: np.ndarray
    scales: np.ndarray
    ids: np.ndarray

    @classmethod
    def pack(cls, embeddings, token_ordering):
        """Pack assistant embed_tokens.weight once in masked_embedding token order."""
        if embeddings.shape != (VOCAB, WIDTH) or embeddings.dtype.kind != "f":
            raise ValueError(f"expected floating embeddings [{VOCAB}, {WIDTH}]")
        order = np.ravel(token_ordering)
        if order.dtype.kind not in "iu" or not np.array_equal(np.sort(order), np.arange(VOCAB)):
            raise ValueError("token_ordering must be a permutation of the vocabulary")
        ids = order.astype(np.int32).reshape(CENTROIDS, ROWS)
        weights = np.empty((*ids.shape, WIDTH), dtype=np.int8)
        scales = np.empty(ids.shape, dtype=np.float32)
        # Bound temporary memory instead of permuting the entire FP32 table.
        for start in range(0, CENTROIDS, 32):
            block = slice(start, start + 32)
            rows = np.asarray(embeddings[ids[block]], dtype=np.float32)
            if not np.isfinite(rows).all():
                raise ValueError("non-finite assistant embeddings")
            scales[block] = np.maximum(np.abs(rows).max(axis=-1), 1e-9) / 127
            weights[block] = np.rint(rows / scales[block, :, None])
        return cls(weights, scales, ids)

    def scan(self, centroid_logits, last_hidden):
        """Return one token ID. Break centroid-logit ties by ascending centroid ID."""
        logits = np.asarray(centroid_logits, dtype=np.float32).reshape(CENTROIDS)
        hidden = np.asarray(last_hidden, dtype=np.float32).reshape(WIDTH)
        if not np.isfinite(logits).all() or not np.isfinite(hidden).all():
            raise ValueError("non-finite drafter output")
        top = np.argsort(-logits, kind="stable")[:32]
        scores = np.einsum("crd,d->cr", self.weights[top], hidden) * self.scales[top]
        return int(self.ids[top].flat[scores.argmax()])
