"""Pair search parity: storage format, Euclidean distances, and Lloyd precision."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import vq3


def broadcast_reference(pairs, lut):
    return ((pairs[:, None, :] - lut[None]) ** 2).sum(-1).argmin(1)


@pytest.mark.parametrize("centroid_dtype", [np.float32, np.float64])
def test_pair_search_matches_two_term_oracle_across_strided_tile_tails(monkeypatch, centroid_dtype):
    rng = np.random.default_rng(2303)
    pairs = rng.standard_normal((103, 4)).astype(np.float32)[:, ::2]
    lut = rng.standard_normal((2, 64)).astype(centroid_dtype).T
    # 7 rows per distance tile, with a nonempty tail.
    monkeypatch.setattr(vq3, "DISTANCE_SCRATCH_BYTES", 2 * 64 * lut.itemsize * 7)
    lut[:2] = [0.5, 0.25]
    pairs[0] = lut[0]
    actual = vq3._nearest_pairs(pairs, lut)
    np.testing.assert_array_equal(actual, broadcast_reference(pairs, lut))
    assert actual[0] == 0


def test_mixed_precision_lloyd_distance_preserves_near_tie_order():
    pairs = np.array([[1.0, 0.0]], dtype=np.float32)
    lut = np.array([[1.0 - 2**-25, 0.0], [1.0, 0.0]], dtype=np.float64)
    assert broadcast_reference(pairs, lut)[0] == 1
    assert vq3._nearest_pairs(pairs, lut)[0] == 1
    # The public assignment contract takes fp32; its rounded tie must pick 0.
    assert vq3.assign(pairs, lut)[0] == 0


@pytest.mark.parametrize("prefit", [True, False])
def test_projection_pack_has_identical_indices_centroids_scales_and_stream(prefit):
    rng = np.random.default_rng(376)
    weights = rng.standard_normal((72, 272)).astype(np.float16)[:, ::2]
    lut = rng.standard_normal((64, 2)).astype(np.float16) if prefit else None
    kwargs = {"lut": lut, "iters": 6, "seed": 17, "fit_sample": 3097}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(vq3, "_nearest_pairs", broadcast_reference)
        expected = vq3.pack(weights, **kwargs)
    actual = vq3.pack(weights, **kwargs)
    for ref, got in zip(expected, actual, strict=True):
        assert got.shape == ref.shape and got.dtype == ref.dtype
        assert got.tobytes() == ref.tobytes()
    assert vq3.pack6(actual[0]) == vq3.pack6(expected[0])
    assert vq3.dequant(*actual).tobytes() == vq3.dequant(*expected).tobytes()
