#!/usr/bin/env python3
"""Host checks for tools/island_real.py: the capture-manifest gates and
the pure compare/metric helpers. All manifests, tensors and surfaces
are fabricated under tmp_path; nothing reaches a device or the capture
fixture root."""

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import island_real as il


def record(layer, island, name, shape=(1, 1, 2, 2), dtype="float16",
           path="t.npy"):
    return {"layer": layer, "island": island,
            "tensors": [{"name": name, "path": path, "shape": list(shape),
                         "dtype": dtype}]}


def test_capture_record_picks_the_one(tmp_path):
    r0, r1 = record(0, "isle", "x", path="t0.npy"), record(1, "isle", "x", path="t1.npy")
    records = [r0, r1]
    assert il.capture_record(records, 1, "isle", "x")["path"] == "t1.npy"
    with pytest.raises(SystemExit):
        il.capture_record(records, 2, "isle", "x")      # zero matches
    records2 = [record(0, "isle", "x"), record(0, "isle", "x")]
    with pytest.raises(SystemExit):
        il.capture_record(records2, 0, "isle", "x")     # two matches


def test_load_tensor_gates(tmp_path):
    desc = {"N": 1, "C": 1, "H": 2, "W": 2, "dtype": "fp16",
            "row_bytes": 8}
    arr = np.arange(4, dtype=np.float16).reshape(1, 1, 2, 2)
    np.save(tmp_path / "t.npy", arr)
    records = [record(0, "isle", "x")]
    out = il.load_tensor(tmp_path, records, 0, "isle", "x", desc)
    assert np.array_equal(out, arr)

    # shape drift in the manifest
    bad = [record(0, "isle", "x", shape=(1, 1, 3, 2))]
    with pytest.raises(SystemExit):
        il.load_tensor(tmp_path, bad, 0, "isle", "x", desc)

    # path escapes the capture root
    esc = [record(0, "isle", "x", path="../outside.npy")]
    with pytest.raises(SystemExit):
        il.load_tensor(tmp_path, esc, 0, "isle", "x", desc)


def test_pack_surface_lanes(tmp_path):
    desc = {"N": 1, "C": 1, "H": 2, "W": 3, "dtype": "fp16", "row_bytes": 16}
    arr = np.arange(6, dtype=np.float16).reshape(1, 1, 2, 3)
    p = tmp_path / "s"
    il.pack_surface(str(p), arr, desc)
    flat = np.fromfile(str(p), dtype=np.float16)
    # 8 fp16 lanes per row; rows 0..5 hold the values, padding is zero
    assert flat[0:3].tolist() == [0, 1, 2]
    assert flat[3:8].tolist() == [0] * 5
    assert flat[8:11].tolist() == [3, 4, 5]


def test_magnitude():
    arr = np.array([[-1.0, 2.0], [-3.0, 0.5]])
    m = il.magnitude(arr)
    assert m == {"min": 0.5, "max": 3.0, "mean": 1.625}


def test_reference_bmm():
    x = np.arange(4, dtype=np.float64).reshape(1, 1, 2, 2)
    w = np.arange(6, dtype=np.float64).reshape(1, 1, 2, 3)
    exact, sums = il.reference_bmm({5: w, 6: x})
    assert np.allclose(exact, np.einsum("bcmk,bckn->bcmn", x, w))
    assert np.allclose(sums, np.einsum("bcmk,bckn->bcmn", np.abs(x), np.abs(w)))


def test_compare_to_capture():
    a = np.array([1.0, 2.0, np.inf, np.inf, np.nan])
    b = np.array([1.0, 2.5, np.inf, -np.inf, 1.0])
    r = il.compare_to_capture(a, b)
    assert r["finite_comparison_lanes"] == 2
    assert r["matching_signed_infinity_lanes"] == 1
    assert r["mismatched_nonfinite_lanes"] == 2
    # delta on the finite lanes: |2.0-2.5| = 0.5
    assert r["max_abs_finite_lanes"] == pytest.approx(0.5)


def test_bmm_metrics_bounds():
    exact = np.ones((1, 1, 2, 2))
    sums = np.ones((1, 1, 2, 2)) * 100.0
    # error of 2^-11 * sums exactly on the bound
    ok = exact + (2.0 ** -11) * sums
    m_ok = il.bmm_metrics(ok, exact, sums)
    assert m_ok["exact_product"] == "PASS"
    assert m_ok["lanes_out_of_bound"] == 0
    over = exact + (2.0 ** -11) * sums * 2
    m_bad = il.bmm_metrics(over, exact, sums)
    assert m_bad["exact_product"] == "FAIL"
    assert m_bad["worst_error_over_2^-11_sum_abs_terms"] == pytest.approx(2.0)


def test_finite_counts():
    arr = np.array([1.0, np.nan, np.inf, -np.inf])
    assert il.finite_counts(arr) == {"nan": 1, "inf": 2}
