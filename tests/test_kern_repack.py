#!/usr/bin/env python3
"""Host checks for tools/kern_repack.py: the read-map position table drives
fp32 writes into the kern blob, untouched bytes survive, and the engine-side
simulate_read returns exactly the weight column."""

import json
import struct
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import kern_repack  # noqa: E402


def blob(n_fp32=1024, seed=0):
    return bytearray(np.random.RandomState(seed)
                     .randn(n_fp32).astype('<f4').tobytes())


def test_repack_roundtrip():
    kern = blob()
    before = bytes(kern)
    w = np.arange(32 * 4, dtype=np.float32).reshape(32, 4)
    pos = kern_repack.stride2_map(lambda c: 200 * c, 4)
    kern, n = kern_repack.repack(kern, w, pos)
    assert n == 128
    for c in range(4):
        got = kern_repack.simulate_read(kern, pos, c)
        np.testing.assert_allclose(got, w[:, c])
    # bytes outside the map survive verbatim
    touched = {p // 2 for ps in pos.values() for p in ps}
    for i in range(1024):
        if i not in touched:
            assert kern[4 * i:4 * i + 4] == before[4 * i:4 * i + 4]


def test_load_map_validates(tmp_path):
    good = {"columns": {"0": [2 * i for i in range(32)]}}
    p = tmp_path / "m.json"
    p.write_text(json.dumps(good))
    assert kern_repack.load_map(str(p))[0][0] == 0

    for bad, frag in [
        ({"columns": {"0": [2 * i for i in range(16)]}}, "need 32"),
        ({"columns": {"0": [1] + [2 * i for i in range(31)]}}, "odd"),
        ({"columns": {"0": [-2] + [2 * i for i in range(31)]}}, "negative"),
    ]:
        p.write_text(json.dumps(bad))
        with pytest.raises(ValueError, match=frag):
            kern_repack.load_map(str(p))


def test_repack_bounds():
    w = np.zeros((32, 2), dtype=np.float32)
    with pytest.raises(ValueError, match="width"):
        kern_repack.repack(blob(), w, {5: [0] * 32})
    with pytest.raises(ValueError, match="outside"):
        kern_repack.repack(blob(64), np.zeros((32, 1)),
                           {0: [0] * 31 + [2000]})
    with pytest.raises(ValueError, match="outside"):
        # negative offsets must not wrap to the blob tail
        kern_repack.repack(blob(64), np.zeros((32, 1)),
                           {0: [0] * 31 + [-2]})
    with pytest.raises(ValueError, match="rows"):
        kern_repack.repack(blob(), np.zeros((16, 1)), {0: [0] * 32})


def test_repack_refuses_a_weight_outside_fp32_range_like_the_scalar_path():
    """w70: np.asarray(dtype='<f4') silently cast 1e300 to inf where the
    scalar struct.pack_into path raised OverflowError - a corrupt kern blob
    with no error. The vectorized path keeps the scalar contract."""
    positions = {0: [2 * j for j in range(32)]}
    plan = kern_repack.compile_plan(positions, n_bytes=128, width=4)
    weights = np.zeros((32, 4), dtype=np.float64)
    weights[0, 0] = 1e300
    with pytest.raises(OverflowError):
        kern_repack.repack_scalar(bytearray(128), weights, positions)
    with pytest.raises(OverflowError):
        plan.apply(bytearray(128), weights)
    with pytest.raises(OverflowError):
        kern_repack.repack(bytearray(128), weights, positions)


def test_both_paths_refuse_non_finite_weights_identically():
    """w82: scalar struct.pack_into wrote inf/nan bits silently where the
    vectorized arm raised. Both arms now refuse with OverflowError naming
    the actual cause."""
    positions = {0: [2 * j for j in range(32)]}
    plan = kern_repack.compile_plan(positions, n_bytes=128, width=4)
    for bad in (float("inf"), float("-inf"), float("nan"), -float("inf")):
        weights = np.zeros((32, 4), dtype=np.float64)
        weights[3, 0] = bad
        with pytest.raises(OverflowError, match="non-finite"):
            kern_repack.repack_scalar(bytearray(128), weights, positions)
        with pytest.raises(OverflowError, match="non-finite"):
            plan.apply(bytearray(128), weights)


def test_compile_plan_refuses_half_word_overlapping_positions():
    """w82: positions one fp16 slot apart write overlapping 4-byte spans;
    the paths left different bytes in the shared half-word with no error."""
    overlapping = {0: [1, 2] + [10 + 2 * j for j in range(30)]}
    with pytest.raises(ValueError, match="overlap"):
        kern_repack.compile_plan(overlapping)
    with pytest.raises(ValueError, match="overlap"):
        kern_repack.repack(blob(), np.zeros((32, 1)), overlapping)
    # Adjacent-but-not-overlapping odd positions stay legal (stride 2).
    kern_repack.compile_plan({0: [1 + 2 * j for j in range(32)]})


def test_repack_duplicate_position():
    w = np.zeros((32, 2), dtype=np.float32)
    # same slot, different weight: conflicting writes must error, not
    # silently overwrite
    pos = {0: [100 + 2 * j for j in range(32)],
           1: [100 + 2 * j for j in range(32)]}
    w[0, 1] = 1.0
    with pytest.raises(ValueError, match="same fp16"):
        kern_repack.repack(blob(), w, pos)
    # same slot, same weight: shared read windows alias legitimately
    w2 = np.zeros((32, 2), dtype=np.float32)
    kern, n = kern_repack.repack(blob(), w2, pos)
    assert n == 32


def test_cli(tmp_path):
    import subprocess
    kern = blob()
    k = tmp_path / "b.kern"
    k.write_bytes(bytes(kern))
    w = np.arange(32 * 2, dtype=np.float32).reshape(32, 2)
    np.save(tmp_path / "w.npy", w)
    m = tmp_path / "m.json"
    m.write_text(json.dumps(
        {"columns": {str(c): [400 * c + 2 * j for j in range(32)]
                     for c in range(2)}}))
    out = tmp_path / "o.kern"
    r = subprocess.run(
        [sys.executable, str(ROOT / "tools/kern_repack.py"),
         str(k), str(tmp_path / "w.npy"), str(m), "-o", str(out)],
        capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    got = out.read_bytes()
    v = struct.unpack_from("<f", got, 400 * 2)[0]
    assert v == w[0, 1]


def test_vectorized_and_compiled_plan_match_scalar_bit_for_bit():
    rng = np.random.RandomState(42)
    for width, dtype in ((4, np.float32), (64, np.float32), (256, np.float64)):
        base = blob(n_fp32=width * 40 + 64, seed=width)
        w = rng.randn(32, width).astype(dtype)
        w[0, 0] = -0.0
        pos = kern_repack.stride2_map(lambda c: 80 * c, width)

        k_ref = bytearray(base)
        k_vec = bytearray(base)
        k_plan = bytearray(base)
        _, n_ref = kern_repack.repack_scalar(k_ref, w, pos)
        _, n_vec = kern_repack.repack(k_vec, w, pos)
        plan = kern_repack.compile_plan(pos, n_bytes=len(base), width=width)
        _, n_plan = kern_repack.repack(k_plan, w, pos, plan=plan)

        assert n_vec == n_ref == n_plan == 32 * width
        assert bytes(k_vec) == bytes(k_ref)
        assert bytes(k_plan) == bytes(k_ref)


def test_unaligned_odd_fp16_positions_match_scalar_bit_for_bit():
    # Direct callers (bypassing load_map) can pass odd fp16 offsets (byte off % 4 == 2).
    rng = np.random.RandomState(7)
    base = blob(n_fp32=512, seed=7)
    w = rng.randn(32, 4).astype(np.float32)
    pos = kern_repack.stride2_map(lambda c: 1 + 100 * c, 4)

    k_ref = bytearray(base)
    k_vec = bytearray(base)
    _, n_ref = kern_repack.repack_scalar(k_ref, w, pos)
    plan = kern_repack.compile_plan(pos)
    assert plan.fp32_aligned is False
    _, n_vec = plan.apply(k_vec, w)
    assert n_vec == n_ref == 128
    assert bytes(k_vec) == bytes(k_ref)


def test_compiled_plan_reusable_and_detects_alias_conflicts_including_nan():
    pos = {0: [100 + 2 * j for j in range(32)],
           1: [100 + 2 * j for j in range(32)]}
    plan = kern_repack.compile_plan(pos)
    assert plan.has_aliases is True
    assert plan.unique_count == 32

    for scale in (1.0, -3.5):
        w_ok = np.full((32, 2), scale, dtype=np.float32)
        k_ref, n_ref = kern_repack.repack_scalar(blob(), w_ok, pos)
        k_plan, n_plan = plan.apply(blob(), w_ok)
        assert n_plan == n_ref == 32
        assert bytes(k_plan) == bytes(k_ref)

    w_nan = np.zeros((32, 2), dtype=np.float32)
    w_nan[5, 0] = np.nan
    w_nan[5, 1] = np.nan
    with pytest.raises(ValueError, match="same fp16"):
        plan.apply(blob(), w_nan)


def test_bytearray_is_resizable_after_zero_copy_repack():
    # Zero-copy np.frombuffer views must be released before return so the caller's
    # bytearray has no lingering buffer export lock.
    kern = blob(n_fp32=256)
    w = np.ones((32, 2), dtype=np.float32)
    pos = kern_repack.stride2_map(lambda c: 80 * c, 2)
    kern_repack.repack(kern, w, pos)
    kern.append(0xAA)
    assert kern[-1] == 0xAA


def test_kern_repack_bench_harness_verifies_parity_and_speedup():
    import kern_repack_bench  # noqa: E402

    report = kern_repack_bench.run_benchmark(widths=(256,), reps=2)
    assert report["schema"] == "omarchy-ane/kern-repack-abba/v1"
    assert report["parity_ok"] is True
    row = report["rows"][0]
    assert row["width"] == 256
    assert row["words"] == 256 * 32
    assert row["parity_ok"] is True
    assert row["compiled_speedup"] > 1.0
