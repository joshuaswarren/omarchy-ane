"""Synthetic E4B decoder surfaces and assistant outputs; no device or checkpoint."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "tools"))
from gemma4_e4b_drafter import DraftTable, draft_inputs


def cache(context):
    # Distinguish the layer and group without allocating a decoder cache.
    arrays = {}
    for group, layers, slots, dim in [(0, 20, 544, 256), (1, 4, context, 512)]:
        for role, dims in [("k", (slots, dim)), ("v", (dim, slots))]:
            values = np.arange(layers, dtype=np.float16)[:, None, None, None].copy()
            arrays[f"kv_cache_{role}_{group}"] = np.broadcast_to(values, (layers, 2, *dims))
    return arrays


@pytest.mark.parametrize("step", [1, 512, 513, 544, 545, 700, 4096, 8192])
def test_last_layer_views_and_physical_ring_masks(step):
    context = 8192 if step > 4096 else 4096
    kv = cache(context)
    position, inputs = draft_inputs(kv, step, context=context)
    assert position == step - 1
    for name, array in kv.items():
        view = inputs[name]
        assert view.shape == (1, *array.shape[1:])
        assert np.shares_memory(view, array) and not view.flags.writeable
        assert view[0, 0, 0, 0] == array.shape[0] - 1
    # Independent reference: find the newest absolute position in each slot.
    newest = step - 1 - (step - 1 - np.arange(544)) % 544
    local = np.where((newest >= 0) & (newest >= step - 512), 0, -100).astype(np.float32)
    full = np.where(np.arange(context) < step, 0, -100).astype(np.float32)
    for name, expected in [("mask_local", local), ("mask_global", full)]:
        np.testing.assert_array_equal(inputs[name], expected[None, None, None, :], strict=True)


def test_reject_incompatible_decoder_cache():
    kv = cache(4096)
    with pytest.raises(ValueError, match="context"):
        draft_inputs(kv, 1, context=4096.0)
    for step in [0, 4097, 1.5, True]:
        with pytest.raises(ValueError, match="time_step"):
            draft_inputs(kv, step, context=4096)
    with pytest.raises(ValueError, match="kv_cache_k_1"):
        draft_inputs(kv, 1, context=8192)
    kv["kv_cache_v_1"] = kv["kv_cache_k_1"]
    with pytest.raises(ValueError, match="kv_cache_v_1"):
        draft_inputs(kv, 1, context=4096)
    kv["kv_cache_k_0"] = np.broadcast_to(np.float32(0), kv["kv_cache_k_0"].shape)
    with pytest.raises(ValueError, match="kv_cache_k_0"):
        draft_inputs(kv, 1, context=4096)


def test_pack_and_scan_real_geometry_uses_scale_ordering_and_only_top_32():
    order = np.arange(262144)[::-1]
    weights = np.zeros((262144, 256), dtype=np.float32)
    weights[order[0], 0] = 1000  # rank 33 must not enter the scan
    weights[order[128], 0] = 3   # larger raw INT8 dot, smaller scaled dot
    weights[order[-1], :3] = [4, -8, 0.1]
    table = DraftTable.pack(weights, order)
    assert table.weights.shape == (2048, 128, 256) and table.weights.dtype == np.int8
    assert table.ids.dtype == np.int32 and table.scales.dtype == np.float32
    np.testing.assert_array_equal(table.weights[-1, -1, :3], [64, -127, 2])
    assert table.scales[0, 1] == pytest.approx(1e-9 / 127, abs=1e-17)
    logits = np.zeros((1, 1, 2048), dtype=np.float32)
    logits[0, 0, :32] = np.arange(1, 33)
    logits[0, 0, -1] = 1.5
    hidden = np.zeros((1, 1, 256), dtype=np.float32)
    hidden[0, 0, 0] = 1
    assert table.scan(logits, hidden) == order[-1]
    logits[0, 0, -1] = 1  # tie at rank 32: centroid 0 enters, 2047 leaves
    assert table.scan(logits, hidden) == order[0]
    assert table.scan(logits, np.zeros_like(hidden)) == order[31 * 128]
    with pytest.raises(ValueError):
        table.scan(logits, hidden[:, :, :-1])
    logits[0, 0, 0] = np.nan
    with pytest.raises(ValueError):
        table.scan(logits, hidden)


def test_reject_bad_assistant_table():
    weights = np.broadcast_to(np.float32(0), (262144, 256))
    order = np.arange(262144)
    with pytest.raises(ValueError):
        DraftTable.pack(weights[:, :-1], order)
    with pytest.raises(ValueError):
        DraftTable.pack(weights, order.astype(float))
    with pytest.raises(ValueError, match="non-finite"):
        DraftTable.pack(np.broadcast_to(np.float32(np.nan), weights.shape), order)
    with pytest.raises(ValueError):
        DraftTable.pack(np.broadcast_to(np.int8(0), weights.shape), order)
    order[-1] = 0
    with pytest.raises(ValueError):
        DraftTable.pack(weights, order)
