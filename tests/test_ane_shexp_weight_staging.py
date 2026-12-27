"""Check emitted MIL/weight bytes independently of the Apple compiler."""

import struct
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import ane_shexp_build as build


@pytest.mark.parametrize("mixed_dtype", [False, True])
def test_weight_maps_reuse_sources_and_slice_fused_bands(tmp_path, monkeypatch, mixed_dtype):
    gate = np.arange(48, dtype=np.float16).reshape(6, 8)
    gate[0, 0] = -0.0
    up = np.asfortranarray(gate + 50, dtype=np.float32 if mixed_dtype else np.float16)
    down = np.arange(48, dtype=np.float16).reshape(8, 6)
    source = {"gate": gate, "up": up, "down": down}
    for role, p in build.weight_paths(tmp_path, 0).items():
        np.save(p, source[role])
    original_load = np.load
    calls = []

    def load(path, **kwargs):
        calls.append(path.name)
        assert kwargs["mmap_mode"] == "r"
        return original_load(path, **kwargs)

    monkeypatch.setattr(build.np, "load", load)
    weights = build.LayerWeights(tmp_path, 0)
    assert weights.shapes() == {role: weight.shape for role, weight in source.items()}
    tiles = {"gu": (3, 2, 4, 4), "down": (2, 1, 4, 6)}
    full = np.concatenate((gate, up), axis=0)
    for nb in range(3):
        for kb in range(2):
            actual = weights.tile(f"gu-n{nb}-k{kb}", tiles)
            expected = full[nb * 4:(nb + 1) * 4, kb * 4:(kb + 1) * 4]
            assert actual.dtype == expected.dtype
            assert actual.tobytes() == expected.tobytes()
            if not mixed_dtype:
                assert np.shares_memory(actual, weights.plane("gate")) == (nb == 0)
                assert np.shares_memory(actual, weights.plane("up")) == (nb == 2)
    for nb in range(2):
        tile = weights.tile(f"down-n{nb}-k0", tiles)
        assert np.shares_memory(tile, weights.plane("down"))
        np.testing.assert_array_equal(tile, down[nb * 4:(nb + 1) * 4])
    assert len(calls) == len(set(calls)) == 3


def test_emitted_blob_is_exact_for_strided_fp16_tile(tmp_path, monkeypatch):
    # Preserve storage patterns (including signed zero and NaN payloads) when
    # converting a strided FP16 view to the compiler's contiguous BLOBFILE.
    values = np.array([[0x8000, 0x7E13, 0x3C00], [0x0000, 0x7D11, 0xBC00]], dtype="<u2")
    tile = values.view("<f2")[:, :2]
    monkeypatch.setattr(build.subprocess, "run", lambda *a, **kw: None)
    build.build_one("mil-hwxc", tmp_path, tile, 8)
    header = bytearray(128)
    struct.pack_into("<IIQQ", header, 64, 0xDEADBEEF, 1, 8, 128)
    assert (tmp_path / "weights.bin").read_bytes() == bytes(header) + struct.pack("<4H", 0x8000, 0x7E13, 0, 0x7D11)
    text = (tmp_path / "model.mil").read_text()
    assert "tensor<fp16, [2, 2]> W" in text
    assert text.count(" = matmul(") == 1
