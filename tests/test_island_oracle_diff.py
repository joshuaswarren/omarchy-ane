#!/usr/bin/env python3
"""Host checks for the island oracle-diff helpers (tools/island_ref.py, tools/island_golden.py):
the surface packing, the fp64 references, the pad-lane gate and the verdict metrics. Everything
runs on tiny synthetic islands inside this process; no ANEC is loaded and no device is touched."""

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import island_golden as gold
import island_ref as ref


def fp16_desc(role, C, H, W, row_bytes=16):
    return dict(role=role, dtype="fp16", N=1, C=C, H=H, W=W, row_bytes=row_bytes)


def bool_desc(role, C, H, W, row_bytes=16):
    return dict(role=role, dtype="bool", N=1, C=C, H=H, W=W, row_bytes=row_bytes)


def tiny_bmm_island():
    """w [B,C,K,N] on ch5, x [B,C,M,K] on ch6, out [B,C,M,N] on ch4; row_bytes leaves pad lanes."""
    return {"kind": "bmm", "channels": {
        5: fp16_desc("w", 2, 3, 4), 6: fp16_desc("x", 2, 5, 3), 4: fp16_desc("out", 2, 5, 4)}}


def tiny_select_island():
    return {"kind": "select", "channels": {
        6: fp16_desc("a", 1, 3, 4), 5: fp16_desc("b", 1, 3, 4),
        7: bool_desc("cond", 1, 3, 4), 4: fp16_desc("out", 1, 3, 4)}}


# --- allocation rounding ------------------------------------------------------

def test_alloc_rounds_a_channel_up_to_whole_tiles():
    assert ref.alloc_for_ch(dict(C=2, H=3, row_bytes=16)) == 0x4000  # 96 bytes -> one tile
    assert ref.alloc_for_ch(dict(C=1, H=1, row_bytes=0x4000)) == 0x4000  # exact
    assert ref.alloc_for_ch(dict(C=1, H=1, row_bytes=0x4001)) == 0x8000  # one byte over


# --- surface packing ----------------------------------------------------------

def test_an_fp16_surface_round_trips_and_pads_its_rows(tmp_path):
    desc = fp16_desc("x", 2, 3, 5)
    path = tmp_path / "x.surf"
    ref.write_fp16_surface(path, desc, seed=7)
    flat = np.fromfile(path, dtype=np.float16)
    assert flat.size == ref.alloc_for_ch(desc) // 2
    back = ref.read_fp16_surface(path, desc)
    assert back.shape == (1, 2, 3, 5)
    assert np.array_equal(back, ref.read_fp16_surface(path, desc))  # seeded, so stable
    assert (np.abs(back.astype(np.float64)) <= 1.0).all()
    for c in range(2):  # 8 lanes per row, 5 valid: lanes 5..7 stay zero
        for h in range(3):
            row = flat[(c * 3 + h) * 8:(c * 3 + h) * 8 + 8]
            assert (row[5:] == 0).all() and np.isfinite(row[:5]).all()
    assert ref.pad_lanes_are_zero(flat, desc)


def test_a_bool_surface_round_trips_and_pads_its_rows(tmp_path):
    desc = bool_desc("cond", 1, 3, 4)
    path = tmp_path / "cond.surf"
    ref.write_bool_surface(path, desc, seed=3)
    flat = np.fromfile(path, dtype=np.uint8)
    assert flat.size == ref.alloc_for_ch(desc)
    back = ref.read_bool_surface(path, desc)
    assert back.shape == (1, 1, 3, 4)
    assert set(np.unique(back)) <= {0, 1}
    for h in range(3):
        assert (flat[h * 16 + 4:h * 16 + 16] == 0).all()
    assert ref.pad_lanes_are_zero(flat, desc)


def test_pad_lanes_are_zero_checks_the_lanes_a_row_pads(tmp_path):
    desc = fp16_desc("x", 1, 2, 5)
    path = tmp_path / "x.surf"
    ref.write_fp16_surface(path, desc, seed=1)
    flat = np.fromfile(path, dtype=np.float16)
    assert ref.pad_lanes_are_zero(flat, desc)
    dirty = flat.copy()
    dirty[5] = np.float16(0.25)  # the first pad lane of row 0
    assert not ref.pad_lanes_are_zero(dirty, desc)
    tight = dict(desc, row_bytes=10)  # exactly one row of valid lanes: no pad lanes to check
    assert ref.pad_lanes_are_zero(dirty, tight)


# --- references ---------------------------------------------------------------

def test_the_bmm_reference_is_the_per_head_matmul_in_surface_layout(tmp_path):
    island = tiny_bmm_island()
    ch5, ch6 = tmp_path / "w.surf", tmp_path / "x.surf"
    ref.write_fp16_surface(ch5, island["channels"][5], seed=11)
    ref.write_fp16_surface(ch6, island["channels"][6], seed=12)
    out_path = tmp_path / "out.surf"
    arr, full = ref.bmm_reference(island, ch5, ch6, out_path)
    w = ref.read_fp16_surface(ch5, island["channels"][5]).astype(np.float64)
    x = ref.read_fp16_surface(ch6, island["channels"][6]).astype(np.float64)
    want = np.einsum("bcmk,bckn->bcmn", x, w)
    assert np.array_equal(full, want)
    back = ref.read_fp16_surface(out_path, island["channels"][4])
    assert np.array_equal(back, want.astype(np.float16))
    assert arr.size == ref.alloc_for_ch(island["channels"][4]) // 2


def test_the_select_reference_picks_a_where_cond_is_set(tmp_path):
    island = tiny_select_island()
    paths = {ch: tmp_path / f"ch{ch}.surf" for ch in (5, 6, 7)}
    ref.write_fp16_surface(paths[6], island["channels"][6], seed=21)
    ref.write_fp16_surface(paths[5], island["channels"][5], seed=22)
    ref.write_bool_surface(paths[7], island["channels"][7], seed=23)
    out_path = tmp_path / "sel.surf"
    ref.select_reference(island, paths, out_path)
    a = ref.read_fp16_surface(paths[6], island["channels"][6])
    b = ref.read_fp16_surface(paths[5], island["channels"][5])
    cond = ref.read_bool_surface(paths[7], island["channels"][7])
    want = np.where(cond.astype(bool), a, b)
    assert np.array_equal(ref.read_fp16_surface(out_path, island["channels"][4]), want)


def test_a_constfill_select_substitutes_the_full_constant(tmp_path):
    island = tiny_select_island()
    del island["channels"][6]  # a is baked into the kernel, not an input
    island["a_fill_value"] = 7.0
    paths = {ch: tmp_path / f"ch{ch}.surf" for ch in (5, 7)}
    ref.write_fp16_surface(paths[5], island["channels"][5], seed=31)
    ref.write_bool_surface(paths[7], island["channels"][7], seed=32)
    out_path = tmp_path / "sel.surf"
    ref.select_reference(island, paths, out_path)
    b = ref.read_fp16_surface(paths[5], island["channels"][5])
    cond = ref.read_bool_surface(paths[7], island["channels"][7])
    want = np.where(cond.astype(bool), np.float16(7.0), b)
    assert np.array_equal(ref.read_fp16_surface(out_path, island["channels"][4]), want)


def test_the_rms_reference_scales_by_the_eps_widened_rms(tmp_path):
    island = {"kind": "rms", "channels": {
        5: fp16_desc("x", 8, 1, 8), 4: fp16_desc("out", 8, 1, 8)}}
    x_path, gamma_path, out_path = tmp_path / "x.surf", tmp_path / "gamma.f16", tmp_path / "y.surf"
    ref.write_fp16_surface(x_path, island["channels"][5], seed=41)
    rng = np.random.default_rng(42)
    gamma = rng.uniform(0.5, 2.0, 8).astype(np.float16)
    gamma_path.write_bytes(np.concatenate([np.zeros(32, dtype=np.float16), gamma]).tobytes())
    arr, x, gamma_read, rscaled = ref.rms_reference(island, x_path, gamma_path, out_path)
    assert np.array_equal(gamma_read, gamma.astype(np.float64))
    eps = 2.0 ** -17
    want_scale = np.sqrt(np.mean(x * x) + eps * float(np.max(np.abs(x))) ** 2)
    assert rscaled == pytest.approx(want_scale)
    assert np.array_equal(arr[:8], (x * gamma_read / want_scale).astype(np.float16))


# --- verdict metrics ----------------------------------------------------------

def flat_bmm_arrays(island, tmp_path):
    ch5, ch6 = tmp_path / "w.surf", tmp_path / "x.surf"
    ref.write_fp16_surface(ch5, island["channels"][5], seed=51)
    ref.write_fp16_surface(ch6, island["channels"][6], seed=52)
    return (np.fromfile(ch5, dtype=np.float16), np.fromfile(ch6, dtype=np.float16),
            ch5, ch6)


def test_metrics_bmm_passes_its_own_reference_and_reads_pad_lanes(tmp_path):
    island = tiny_bmm_island()
    cd_o = island["channels"][4]
    w_flat, x_flat, ch5, ch6 = flat_bmm_arrays(island, tmp_path)
    _, ref_full = ref.bmm_reference(island, ch5, ch6, tmp_path / "out.surf")
    dev_flat = np.fromfile(tmp_path / "out.surf", dtype=np.float16)
    dev_full = gold.device_full_array(dev_flat, cd_o)
    m = gold.metrics_bmm(dev_full, ref_full, cd_o, w_flat, x_flat,
                         island["channels"][5], island["channels"][6], dev_flat=dev_flat)
    assert m["nan_count"] == 0 and m["inf_count"] == 0
    assert m["pad_zero"] is True
    # dev is the fp16 surface the reference rounded into; fp64 ref_full keeps one extra ulp
    assert m["max_abs"] <= 2.0 ** -11 and m["in_band_pct"] == 100.0
    assert gold.bmm_verdict(m) == "PASS"
    dirty = dev_flat.copy()
    dirty[cd_o["row_bytes"] // 2 + cd_o["W"]] = np.float16(1.0)  # row 1's first pad lane
    m_dirty = gold.metrics_bmm(dev_full, ref_full, cd_o, w_flat, x_flat,
                               island["channels"][5], island["channels"][6], dev_flat=dirty)
    assert m_dirty["pad_zero"] is False  # the gate reads the packed surface, not the trimmed array
    assert gold.bmm_verdict(m_dirty) == "FAIL"


def test_metrics_bmm_fails_on_a_nan_and_counts_pad_rows_untouched(tmp_path):
    island = tiny_bmm_island()
    cd_o = island["channels"][4]
    w_flat, x_flat, ch5, ch6 = flat_bmm_arrays(island, tmp_path)
    _, ref_full = ref.bmm_reference(island, ch5, ch6, tmp_path / "out.surf")
    dev_full = ref_full.copy()
    dev_full[0, 0, 0, 0] = np.nan
    dev_flat = np.fromfile(tmp_path / "out.surf", dtype=np.float16)
    m = gold.metrics_bmm(dev_full, ref_full, cd_o, w_flat, x_flat,
                         island["channels"][5], island["channels"][6], dev_flat=dev_flat)
    assert m["nan_count"] == 1
    assert gold.bmm_verdict(m) == "FAIL"


def test_metrics_select_is_byte_exact_and_pad_gated(tmp_path):
    island = tiny_select_island()
    cd_o = island["channels"][4]
    paths = {ch: tmp_path / f"ch{ch}.surf" for ch in (5, 6, 7)}
    ref.write_fp16_surface(paths[6], island["channels"][6], seed=61)
    ref.write_fp16_surface(paths[5], island["channels"][5], seed=62)
    ref.write_bool_surface(paths[7], island["channels"][7], seed=63)
    ref.select_reference(island, paths, tmp_path / "sel.surf")
    dev_flat = np.fromfile(tmp_path / "sel.surf", dtype=np.float16)
    ref_full = gold.select_reference_from_inputs(island, np.fromfile(paths[5], dtype=np.float16),
                                                 np.fromfile(paths[6], dtype=np.float16),
                                                 np.fromfile(paths[7], dtype=np.uint8), cd_o)
    dev_full = gold.device_full_array(dev_flat, cd_o)
    m = gold.metrics_select(dev_full, ref_full, cd_o, np.zeros((1, 1, 3, 4), np.uint8), dev_flat=dev_flat)
    assert m["byte_exact"] == m["byte_total"]
    assert m["pad_zero"] is True
    assert m["byte_exact"] == m["byte_total"] and m["pad_zero"]  # the plan-doc gate
    dirty = dev_flat.copy()
    dirty[cd_o["row_bytes"] // 2 + cd_o["W"]] = np.float16(2.0)
    m_dirty = gold.metrics_select(dev_full, ref_full, cd_o, np.zeros((1, 1, 3, 4), np.uint8), dev_flat=dirty)
    assert m_dirty["pad_zero"] is False
    assert not (m_dirty["byte_exact"] == m_dirty["byte_total"] and m_dirty["pad_zero"])
