#!/usr/bin/env python3
"""Host checks for tools/parakeet_encoder_islands.py: the CPU reference
ops and metric helpers. Pure NumPy only -- the island-routed program,
tokenizer and ANE dispatcher are not exercised."""

import hashlib
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import parakeet_encoder_islands as pe


def test_cpu_matmul_transpose_flags():
    x = np.arange(6, dtype=np.float32).reshape(2, 3)
    y = np.arange(12, dtype=np.float32).reshape(3, 4)
    assert np.array_equal(pe.cpu_matmul(x, y, False, False), x @ y)
    # transpose_y lets a [4,3] y act as [3,4]
    yt = np.arange(12, dtype=np.float32).reshape(4, 3)
    assert np.array_equal(pe.cpu_matmul(x, yt, False, True), x @ yt.T)
    # transpose_x lets a [3,2] x act as [2,3]
    xt = np.arange(6, dtype=np.float32).reshape(3, 2)
    assert np.array_equal(pe.cpu_matmul(xt, y, True, False), xt.T @ y)


def test_cpu_c_pv_noisy_bands():
    # |y| < 2^-17 flushed to zero
    x = np.array([[2.0 ** -20]], dtype=np.float32)
    y = np.array([[1.0]], dtype=np.float32)
    assert pe.cpu_c_pv_noisy(x, y, False, False)[0, 0] == 0.0
    # 2^-17 <= |y| < 2^-10 quantised onto the 2^-16 grid
    x = np.array([[1.5 * 2.0 ** -16 + 1e-8]], dtype=np.float32)
    got = pe.cpu_c_pv_noisy(x, y, False, False)[0, 0]
    grid = np.round(float(x[0, 0]) / 2.0 ** -16) * 2.0 ** -16
    assert got == pytest.approx(grid)
    # |y| >= 2^-10 rounds to fp16
    x = np.array([[0.2]], dtype=np.float32)
    got = pe.cpu_c_pv_noisy(x, y, False, False)[0, 0]
    assert got == np.float32(np.float16(0.2))


def test_wer():
    assert pe.wer("the cat sat", "the cat sat") == 0.0
    assert pe.wer("the cat sat", "the dog sat") == pytest.approx(1 / 3)
    assert pe.wer("", "anything") == 1.0
    assert pe.wer("", "") == 0.0
    # insertion and deletion both count
    assert pe.wer("a b", "a x b") == pytest.approx(0.5)


def test_sha256_file(tmp_path):
    p = tmp_path / "f.bin"
    p.write_bytes(b"payload" * 100)
    assert pe.sha256_file(p) == hashlib.sha256(b"payload" * 100).hexdigest()


def test_diff_metrics():
    a = np.array([1.0, 2.0])
    b = np.array([1.0, 4.0])
    r = pe.diff(a, b)
    assert r["max_abs"] == pytest.approx(2.0)
    assert r["mean_abs"] == pytest.approx(1.0)
    assert r["rel_l2"] == pytest.approx(2.0 / np.linalg.norm(b))
    assert r["bit_exact"] is False
    # nonfinite lanes are counted, and propagate into the deltas
    r2 = pe.diff(np.array([1.0, np.nan, np.inf]),
                 np.array([1.0, 0.0, np.inf]))
    assert r2["nan"] == 1
    assert r2["inf"] == 2
    r3 = pe.diff(np.zeros(3), np.zeros(3))
    assert r3["bit_exact"] is True
    assert r3["rel_l2"] == 0.0
