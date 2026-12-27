"""anemll_wave_a: Wave A helpers — FP16 1 MiB cliff guard, M5 INT8 split planner, Bonsai paired-VQ verification."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import anemll_wave_a as wa  # noqa: E402


# --- (1) FP16 1 MiB cliff -------------------------------------------------------

def test_detect_cliff_boundary_is_exact():
    """524288 elements = exactly 1 MiB of FP16: no crossing; one element more crosses."""
    at = wa.detect_fp16_cliff(524288)
    assert at["bytes"] == 1 << 20 and at["crosses"] is False and at["headroom_bytes"] == 0
    over = wa.detect_fp16_cliff(524289)
    assert over["crosses"] is True and over["headroom_bytes"] == -2


def test_guard_refuses_by_name_and_allows_opt_in():
    try:
        wa.guard_fp16_surface("attn.v", 600000)
    except wa.CliffError as e:
        assert "attn.v" in str(e) and "allow_over" in str(e)
    else:
        raise AssertionError("a over-cliff surface must be refused by name")
    report = wa.guard_fp16_surface("attn.v", 600000, allow_over=True)
    assert report["crosses"] is True


def test_cliff_refuses_non_int_and_negative():
    for bad in (1.5, True, -4):
        try:
            wa.detect_fp16_cliff(bad)
        except wa.WaveAError:
            pass
        else:
            raise AssertionError(f"{bad!r} must be refused")


# --- (2) M5 INT8 projection split ----------------------------------------------

def test_split_picks_the_smallest_factor_that_fits():
    plan = wa.plan_m5_int8_projection_split(1000, per_split_cap_bytes=600)
    assert plan["factor"] == 2 and plan["chunk_bytes"] == 500  # 2x fits, 1x would not
    plan4 = wa.plan_m5_int8_projection_split(1000, per_split_cap_bytes=300)
    assert plan4["factor"] == 4 and plan4["chunk_bytes"] == 250  # 2x=500 misses, 4x=250 fits
    plan8 = wa.plan_m5_int8_projection_split(1000, per_split_cap_bytes=126)
    assert plan8["factor"] == 8 and plan8["chunk_bytes"] == 125


def test_split_ceil_division_is_whole_or_refused():
    """101 elements at 8x = 13-byte chunks (ceil); a cap of 12 refuses even at 8x."""
    plan = wa.plan_m5_int8_projection_split(101, per_split_cap_bytes=13)
    assert plan["chunk_elements"] == 13 and plan["chunks"] == 8
    try:
        wa.plan_m5_int8_projection_split(101, per_split_cap_bytes=12)
    except wa.SplitPlanError as e:
        assert "largest" in str(e) and str(wa.M5_SPLIT_FACTORS[-1]) in str(e)
    else:
        raise AssertionError("no fitting factor must be refused, never silent 1x")


def test_split_config_is_validated():
    try:
        wa.plan_m5_int8_projection_split(1000, 600, factors=(2, 2, 4))
    except wa.SplitPlanError as e:
        assert "twice" in str(e)
    else:
        raise AssertionError("duplicate factors must be refused")
    try:
        wa.plan_m5_int8_projection_split(1000, 600, factors=(2, 0))
    except wa.SplitPlanError as e:
        assert "positive" in str(e)
    else:
        raise AssertionError("non-positive factors must be refused")
    try:
        wa.plan_m5_int8_projection_split(1000, 600, factors=())
    except wa.SplitPlanError as e:
        assert "empty" in str(e)
    else:
        raise AssertionError("an empty factor config must be refused")


def test_split_refuses_degenerate_inputs():
    for args in ((0, 600), (-5, 600), (1000, 0)):
        try:
            wa.plan_m5_int8_projection_split(*args)
        except wa.SplitPlanError:
            pass
        else:
            raise AssertionError(f"{args} must be refused")
    try:
        wa.plan_m5_int8_projection_split(1000, 600, dtype_bytes=1.5)
    except wa.SplitPlanError:
        pass
    else:
        raise AssertionError("a fractional dtype size must be refused")


# --- (3) Bonsai paired-VQ -------------------------------------------------------

def _desc(**kw):
    base = dict(name="bonsai.lut0", entries=16, entry_width=2, index_dtype="u4",
                scales=(1.0, 0.5))
    base.update(kw)
    return wa.PairedVQDescriptor(**base)


def test_paired_vq_happy_path():
    """Bonsai 2.5's shape: 16 entries, pair per entry, u4 index, one scale per output."""
    out = wa.verify_paired_vq(_desc())
    assert out == {"name": "bonsai.lut0", "entries": 16, "entry_width": 2,
                   "index_dtype": "u4", "scales_count": 2}


def test_paired_vq_refuses_each_broken_invariant_by_name():
    cases = [
        (_desc(entry_width=3), "2 weights"),
        (_desc(index_dtype="fp16"), "allowed index dtype"),
        (_desc(index_dtype="u4", entries=32), "cannot be addressed"),
        (_desc(entries=0), "entries must be > 0"),
        (_desc(scales=()), "non-empty tuple"),
        (_desc(scales=(1.0, float("nan"))), "finite positive"),
        (_desc(scales=(1.0, -2.0)), "finite positive"),
        (_desc(scales=[1.0, 0.5]), "non-empty tuple"),
        (_desc(name="  "), "non-empty"),
        (_desc(entries=-1), "must be >= 0"),
    ]
    for desc, needle in cases:
        try:
            wa.verify_paired_vq(desc)
        except wa.PairedVQError as e:
            assert needle in str(e), f"{needle!r} not named for {desc}"
        else:
            raise AssertionError(f"{desc} must be refused")


def test_paired_vq_refuses_non_descriptors():
    try:
        wa.verify_paired_vq({"name": "not a dataclass"})
    except wa.PairedVQError as e:
        assert "PairedVQDescriptor" in str(e)
    else:
        raise AssertionError("a plain dict must be refused")
