"""QKV lowering, matched traffic and resident call ABI without hardware."""

import json
import struct
import sys
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import ane_qkv_projection as qkv


GEOMETRY = qkv.Geometry(7, 4, 2, 13, 7)  # 52 Q, 26 K, 14 V
GRID = qkv.Grid(rows=3, k=4, n=32, bundle_tiles=1)


def _weights(geometry):
    rng = np.random.default_rng(27)
    return {role: rng.integers(-3, 4, (heads * dim, geometry.inputs)).astype("<f2")
            for role, (heads, dim) in zip(qkv.ROLES, geometry.heads(), strict=True)}


def test_layout_pads_only_tail_and_returns_strided_head_views():
    layout = qkv.layout_for(GEOMETRY, GRID, "fused")
    assert layout == qkv.Layout((0, 52, 78), 96)
    assert qkv.layout_for(GEOMETRY, GRID, "separate") == qkv.Layout((0, 64, 96), 128)
    storage = np.arange(5 * 96, dtype=np.float32).reshape(5, 96)
    values = qkv.split_projection(storage, GEOMETRY, layout)
    assert [values[role].shape for role in qkv.ROLES] == [(5, 4, 13), (5, 2, 13), (5, 2, 7)]
    for role in qkv.ROLES:
        assert np.shares_memory(storage, values[role])
        assert values[role].strides[0] == storage.strides[0]
    np.testing.assert_array_equal(values["k"][3, 1], storage[3, 65:78])
    np.testing.assert_array_equal(values["v"][3, 1], storage[3, 85:92])


def test_written_mil_and_weight_banks_match_exact_packed_weights(tmp_path):
    weights = _weights(GEOMETRY)
    root = tmp_path / "sources"
    spec = qkv.build_projection(weights, GEOMETRY, GRID, root)
    assert not spec["native_h18g"]
    for arm in qkv.ARMS:
        layout = qkv.layout_for(GEOMETRY, GRID, arm)
        expected = np.zeros((layout.outputs, 8), dtype=np.float16)
        for role, offset in zip(qkv.ROLES, layout.starts, strict=True):
            expected[offset:offset + len(weights[role]), :7] = weights[role]
        for k, n, width in qkv._bundles(GEOMETRY, GRID, layout):
            folder = root / arm / f"k{k}-n{n}"
            mil = (folder / "model.mil").read_text()
            assert f"tensor<fp16, [{width}, {GRID.k}]> W" in mil
            assert "transpose_y = ty" in mil
            raw = (folder / "weights.bin").read_bytes()
            assert struct.unpack_from("<IIQQ", raw, 64) == (0xDEADBEEF, 1, width * GRID.k * 2, 128)
            np.testing.assert_array_equal(np.frombuffer(raw[128:], dtype="<f2").reshape(width, GRID.k),
                                          expected[n:n + width, k:k + GRID.k])


@pytest.mark.parametrize("arm", qkv.ARMS)
def test_k_splits_and_bank_and_token_tails_match_independent_head_projections(arm):
    weights = _weights(GEOMETRY)
    x = np.arange(5 * 7).reshape(5, 7) % 7 - 3
    layout = qkv.layout_for(GEOMETRY, GRID, arm)

    @contextmanager
    def open_bank(k, n, width):
        w = qkv.pack_weights(weights, GEOMETRY, GRID, layout, k, n, width)

        def invoke(i, payload):
            act = np.frombuffer(payload, dtype="<f2").reshape(GRID.rows, GRID.k)
            y = act.astype(np.float32) @ w[i * GRID.n:(i + 1) * GRID.n].astype(np.float32).T
            return 10, y.astype("<f2").tobytes()

        yield invoke

    output, stats = qkv._run_tiles(x, GEOMETRY, GRID, arm, open_bank)
    for role, (heads, dim) in zip(qkv.ROLES, GEOMETRY.heads(), strict=True):
        dense = x @ weights[role].astype(np.float32).T
        np.testing.assert_array_equal(output[role], dense.reshape(5, heads, dim))
    assert stats["calls"] == (12 if arm == "fused" else 16)
    assert stats["engine_ns"] == stats["calls"] * 10


@pytest.mark.parametrize("layout", ["dense", "strided", "readonly", "big-endian", "fp32"])
def test_prefill_borrows_only_pinnable_tiles_and_reuses_zero_padded_scratch(layout):
    geometry = qkv.Geometry(4, 2, 1, 8, 8)  # one fused output tile
    x = np.arange(1, 29, dtype="<f2").reshape(7, 4)
    if layout == "strided":
        x = x[:, ::-1]
    elif layout == "readonly":
        x.flags.writeable = False
    elif layout == "big-endian":
        x = x.astype(">f2")
    elif layout == "fp32":
        x = x.astype("<f4")
    original = x.copy()
    tiles = []

    @contextmanager
    def open_bank(k, n, width):
        def invoke(i, payload):
            assert isinstance(payload, memoryview) and not payload.readonly
            tile = np.frombuffer(payload, dtype="<f2").reshape(GRID.rows, GRID.k)
            start = len(tiles) * GRID.rows
            live = original[start:start + GRID.rows]
            np.testing.assert_array_equal(tile[:len(live)], live)
            assert not tile[len(live):].any()
            assert np.shares_memory(tile, x) == (layout == "dense" and len(live) == GRID.rows)
            tiles.append(tile)
            return 1, bytes(GRID.rows * GRID.n * 2)
        yield invoke

    _, stats = qkv._run_tiles(x, geometry, GRID, "fused", open_bank)
    assert stats["calls"] == 3
    if layout != "dense":
        assert all(np.shares_memory(tile, tiles[0]) for tile in tiles)
    np.testing.assert_array_equal(x, original)


def test_model_counts_only_real_tile_reduction_on_matched_grid():
    estimate = qkv.estimate(GEOMETRY, GRID, 5, io_bytes_per_s=1000, gemm_flops_per_s=1000, call_s=0.25)
    fused, separate = estimate["fused"], estimate["separate"]
    assert fused["calls"] == 12 and separate["calls"] == 16
    assert (fused["input_bytes"], fused["output_bytes"]) == (288, 2304)
    assert (separate["input_bytes"], separate["output_bytes"]) == (384, 3072)
    assert fused["channel_padding_bytes"] == 96 and separate["channel_padding_bytes"] == 864
    assert fused["gemm_flops"] == 9216 and separate["gemm_flops"] == 12288
    assert fused["modeled_seconds"] == pytest.approx(3 + (288 + 2304 + 9216) / 1000)
    assert fused["modeled_projection_tok_s"] > separate["modeled_projection_tok_s"]


def test_model_does_not_invent_a_gain_for_already_aligned_roles():
    geometry = qkv.Geometry(1024, 16, 4, 128, 128)
    estimate = qkv.estimate(geometry, qkv.NATIVE, 4096, io_bytes_per_s=1e9, gemm_flops_per_s=1e12, call_s=1e-6)
    assert estimate["fused"] == estimate["separate"]
    assert estimate["fused"]["channel_padding_bytes"] == 0


def _pack(grid, *, sector_strided=False):
    # A tiny structural ANEP with virtual surface sizes (not device code).
    data = bytearray(0x90)
    struct.pack_into("<4IQ", data, 0, 0x50454E41, 1, 1, 2, len(data))
    struct.pack_into("<I4xQQ", data, 0x20, 3, 0x10, 0x80)
    factor = 64 if sector_strided else 2
    struct.pack_into("<IIQ", data, 0x40, 5, 0, grid.rows * grid.k * factor)
    struct.pack_into("<IIQ", data, 0x60, 4, 1, grid.rows * grid.n * factor)
    return data


def _compiler_output(directory, grid, width, *, sector_strided=False):
    out = directory / "out"
    out.mkdir(parents=True)
    programs = []
    for i in range(width // grid.n):
        name = f"program-{i}.anep"
        (out / name).write_bytes(_pack(grid, sector_strided=sector_strided))
        base = 0x30000000 + i * 0x200000
        programs.append({"file": name, "fusedRows": grid.rows, "outputColumns": [i * grid.n, (i + 1) * grid.n],
                         "runProg": {"bufs": base, "text": base + 0x30000, "kern": base + 0x38000,
                                     "text_const": 0x280, "kern_slot": 1}})
    (out / "manifest.json").write_text(json.dumps({"fusedRows": grid.rows, "programs": programs[::-1]}))


def test_native_rejects_strided_legacy_pack_instead_of_reinterpreting_it(tmp_path):
    _compiler_output(tmp_path, qkv.NATIVE, qkv.NATIVE.n, sector_strided=True)
    with pytest.raises(ValueError, match="dense FP16"):
        qkv._native_entries(tmp_path, qkv.NATIVE, qkv.NATIVE.n)


def test_native_compiler_and_resident_binding_follow_real_dense_grid(tmp_path, monkeypatch):
    grid = qkv.NATIVE
    geometry = qkv.Geometry(3, 4, 2, 128, 16)  # fused 800 columns -> 2 programs, separate -> 3
    weights = _weights(geometry)
    root = tmp_path / "native"
    compiled = []

    def compile_stub(args, *, env, check):
        assert args[1:3] == ["--target", "H18G"] and check
        assert env["MIL_HWXC_H18G_MATVEC_N"] == "512"
        path = Path(args[args.index("--model-root") + 1])
        assert Path(args[args.index("--input") + 1]).stat().st_size == 64 * 1024 * 2
        width = ((path / "weights.bin").stat().st_size - 128) // (grid.k * 2)
        compiled.append(width)
        _compiler_output(path, grid, width)

    monkeypatch.setattr(qkv.subprocess, "run", compile_stub)
    spec = qkv.build_projection(weights, geometry, grid, root, tmp_path / "mil-hwxc")
    assert spec["geometry"] == asdict(geometry) and spec["native_h18g"]
    assert compiled == [1024, 1536]
    assert not (root / "compile-input.fp16").exists()
    x = np.array([[1, 0, -1], [2, 1, 3]], dtype=np.float16)
    matrix = np.concatenate([weights[role] for role in qkv.ROLES], axis=0).astype(np.float32)

    class FakeSession:
        def __init__(self):
            self.handles = []

        def retain_mem(self, blob, bufs, text, text_const, kern, kern_slot):
            assert text_const == 0x280 and kern_slot == 1 and blob[:4] == b"ANEP"
            assert (text - bufs, kern - bufs) == (0x30000, 0x38000)
            self.handles.append(bufs)
            return bufs

        def call_multi(self, handle, inputs, outputs):
            assert inputs[0][0] == 5 and outputs == [(4, 64 * 512 * 2)]
            act = np.frombuffer(inputs[0][1], dtype="<f2").reshape(64, 1024)
            np.testing.assert_array_equal(act[:2, :3], x)
            assert not act[2:].any() and not act[:, 3:].any()
            n = (handle - 0x30000000) // 0x200000 * grid.n
            tile = np.zeros((64, 512), dtype="<f2")
            cols = matrix[n:n + grid.n]
            tile[:, :len(cols)] = act[:, :3].astype(np.float32) @ cols.T
            return 100, 0, [tile.tobytes()]

        def free(self, handle):
            assert self.handles.pop() == handle

    session = FakeSession()
    output, stats = qkv.run_native(session, root, spec, "fused", x)
    assert stats["calls"] == 2 and stats["engine_ns"] == 200 and not session.handles
    for role, (heads, dim) in zip(qkv.ROLES, geometry.heads(), strict=True):
        dense = x.astype(np.float32) @ weights[role].astype(np.float32).T
        np.testing.assert_array_equal(output[role], dense.reshape(2, heads, dim))
