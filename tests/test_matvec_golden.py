#!/usr/bin/env python3
"""Host checks for tools/matvec_golden.py. No device.

The module is the single source of the matvec kit's correct convention —
y = x @ W with W stored K x N — against the transposed golden a failing
runner prints. These tests pin the RNG contract and the view/delta helpers.
"""

import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import matvec_golden as mg  # noqa: E402


def test_gen_x_deterministic_and_fp16():
    a = mg.gen_x(8)
    b = mg.gen_x(8)
    assert a.dtype == np.float16
    np.testing.assert_array_equal(a, b)
    assert a.shape == (8, mg.K)
    assert float(a.max()) <= 0.5 and float(a.min()) >= -0.5


def test_stream_draws_sequentially_from_one_rng():
    arms = list(mg.gen_x_stream((8, 16)))
    assert [r for r, _ in arms] == [8, 16]
    # Arm 2's x is NOT a fresh gen_x(16): the shared rng was already consumed.
    assert not np.array_equal(arms[1][1], mg.gen_x(16))
    # But it equals a re-run of the whole stream.
    arms2 = list(mg.gen_x_stream((8, 16)))
    np.testing.assert_array_equal(arms[1][1], arms2[1][1])


def test_load_weight_reshapes_k_by_n(tmp_path):
    w = np.arange(mg.K * mg.N, dtype=np.float16)
    p = tmp_path / "weight-kn.f16"
    w.tofile(p)
    loaded = mg.load_weight(p)
    assert loaded.shape == (mg.K, mg.N)
    assert loaded.dtype == np.float32
    np.testing.assert_array_equal(loaded, w.astype(np.float32).reshape(mg.K, mg.N))


def test_golden_is_x_matmul_w_not_transposed():
    x = mg.gen_x(4, k=8).astype(np.float32)
    rng = np.random.default_rng(1)
    w = rng.random((8, 8)).astype(np.float32)  # K=N: x @ w.T is shape-legal
    np.testing.assert_allclose(mg.golden(x, w), x @ w)
    # The wrong convention differs materially for a non-symmetric W.
    assert mg.orientation_delta(x, w) > 0


def test_check_output_tolerance():
    x = mg.gen_x(4, k=8).astype(np.float32)
    w = np.random.default_rng(2).random((8, 6)).astype(np.float32)
    y = mg.golden(x, w)
    max_abs, ok = mg.check_output(y, x, w)
    assert ok and max_abs < 1e-6
    max_abs, ok = mg.check_output(y + 10.0, x, w)
    assert not ok and max_abs >= 10.0


def test_transposed_view_shape_and_content():
    rows, n = 3, 5
    y = np.arange(rows * n, dtype=np.float32)
    v = mg.transposed_view(y, rows, n=n)
    assert v.shape == (rows, n)
    # reshape(n, rows).T: element [i, j] comes from flat[j * rows + i].
    np.testing.assert_array_equal(v, y.reshape(n, rows).T)
