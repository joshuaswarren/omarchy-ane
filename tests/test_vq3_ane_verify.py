"""vq3_ane_verify: the surface packer and lane comparison refuse by name."""
import importlib.util
import pathlib
import sys

import numpy as np
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import vq3_ane_verify as vq  # noqa: E402


def test_pack_surface_strides_one_value_per_channel():
    out = vq.pack_surface(np.array([1.0, 2.0, 3.0, 4.0], dtype=np.float32), 64 * 4)
    assert out.size == 64 * 4 // 2
    assert out[0] == 1.0 and out[32] == 2.0 and out[64] == 3.0 and out[96] == 4.0
    assert out[1] == 0.0 and out[33] == 0.0


def test_pack_surface_refuses_values_past_the_allocation():
    with pytest.raises(ValueError, match="fp16 words"):
        vq.pack_surface(np.ones(5, dtype=np.float32), 64 * 4)


def test_pack_surface_refuses_an_odd_allocation():
    with pytest.raises(ValueError, match="whole number of fp16 words"):
        vq.pack_surface(np.ones(1, dtype=np.float32), 63)


def test_compare_refuses_a_laneless_surface():
    with pytest.raises(ValueError, match="no lanes"):
        vq.compare(np.array([], dtype="<f2"), np.array([], dtype=np.float32),
                   np.zeros((0, 2), dtype=np.float32))


def test_compare_passes_an_exact_lane_and_reports_zero_error():
    w = np.array([[1.0, 2.0]], dtype=np.float32)
    x = np.array([0.5, 0.25], dtype=np.float32)
    got = np.array([vq.to_half_away(1.0 * 0.5 + 2.0 * 0.25)], dtype="<f2")
    out = vq.compare(got, x, w)
    assert out["pass"] is True
    assert out["lanes"] == 1 and out["lanes_in_band"] == 1
    assert out["max_abs_error"] == 0.0
