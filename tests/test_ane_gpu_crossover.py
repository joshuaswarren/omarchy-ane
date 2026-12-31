"""Host checks for tools/ane_gpu_crossover.py — the narrow-vs-wide ANE-vs-GPU
layer crossover table and cost model. Pure model tests; no hardware."""

import json
import sys
from dataclasses import replace
from itertools import product
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_gpu_crossover as x


def layer(kind, name="l", weight=2.0, gflops=4.0, reg_heavy=False, chainable=True):
    return x.Layer(kind, name, weight, gflops, reg_heavy=reg_heavy,
                   chainable=chainable)


class TestChipTable:
    def test_regimes_follow_the_four_classes(self):
        for soc in ("t8103", "t6000", "t6001", "t6002",
                    "t8112", "t6020", "t6021", "t6022"):
            assert x.chip(soc).regime is x.GpuRegime.STATIC, soc
        for soc in ("t8122", "t6030", "t6031", "t8132", "t6040", "t6041"):
            assert x.chip(soc).regime is x.GpuRegime.DYNAMIC_CACHE, soc
        for soc in ("t8142", "t8152"):
            assert x.chip(soc).regime is x.GpuRegime.NAX_NARROW, soc
        for soc in ("t6050", "t6051"):
            assert x.chip(soc).regime is x.GpuRegime.NAX_WIDE, soc

    def test_narrow_and_wide_core_counts(self):
        assert x.chip("t8142").gpu_cores == 10   # M5 10c
        assert x.chip("t8152").gpu_cores == 12   # M6 12c
        assert x.chip("t6050").gpu_cores == 40   # M5 Max 40c
        assert x.chip("t6051").gpu_cores == 80   # M5 Ultra 80c

    def test_dual_engines_only_where_measured(self):
        assert x.chip("t8152").ane_engines == 2   # T8152 dual-ANE receipts
        assert x.chip("t8142").ane_engines == 1
        assert x.chip("t6050").ane_engines == 1

    def test_lookup_by_name_and_soc(self):
        assert x.chip("M5 Max") is x.chip("t6050")
        assert x.chip("m6") is x.chip("t8152")
        with pytest.raises(KeyError):
            x.chip("t9999")

    def test_wired_budgets_pin_the_m4_cliff(self):
        # The M4 24 GB machine fell off at a 13.3 GiB working set; the table
        # carries that exact budget, and >=36 GB-class parts clear it.
        assert x.chip("t8132").wired_gib == 13.3
        assert x.chip("t6050").wired_gib >= 36.0
        assert x.chip("t6051").wired_gib >= 36.0


class TestAneCost:
    def test_dispatch_falls_by_generation(self):
        l = layer(x.LayerKind.SHEXP)
        assert x.ane_cost_us(l, x.chip("t8103"), x.Context()) \
            > x.ane_cost_us(l, x.chip("t8132"), x.Context())

    def test_second_engine_lowers_the_dispatch_floor(self):
        l = layer(x.LayerKind.SHEXP, gflops=0.0)
        single = x.ane_cost_us(l, x.chip("t8142"), x.Context())
        dual = x.ane_cost_us(l, x.chip("t8152"), x.Context())
        assert dual < single
        # The floor drop is the wavefront-measured 2.13x on dispatch only;
        # the 2.0 GiB weight stream still costs its 52 µs on top.
        assert dual == pytest.approx(
            x.ANE_DISPATCH_US[18] / x.DUAL_ANE_DISPATCH_SPEEDUP + 2.0 * x.ANE_GIB_US)

    def test_ane_price_tracks_weight_bytes_not_flops(self):
        # ANE_GIB_US is µs per GiB of streamed weights (the S-row receipt is a
        # matvec), so a 2 GiB layer at zero flops still pays its stream, and
        # extra flops do not move the price until a compute receipt exists.
        c, ctx = x.chip("t8142"), x.Context()
        heavy = layer(x.LayerKind.SHEXP, weight=2.0, gflops=0.0)
        light = layer(x.LayerKind.SHEXP, weight=0.0, gflops=0.0)
        flops = layer(x.LayerKind.SHEXP, weight=2.0, gflops=8.0)
        assert x.ane_cost_us(heavy, c, ctx) > x.ane_cost_us(light, c, ctx)
        assert x.ane_cost_us(heavy, c, ctx) == pytest.approx(
            x.ANE_DISPATCH_US[17] + 2.0 * x.ANE_GIB_US)
        assert x.ane_cost_us(flops, c, ctx) == x.ane_cost_us(heavy, c, ctx)

    def test_routed_moe_and_kv_never_run_on_ane(self):
        for kind in (x.LayerKind.ROUTED_MOE, x.LayerKind.KV):
            with pytest.raises(x.Ineligible):
                x.ane_cost_us(layer(kind), x.chip("t8152"), x.Context())

    def test_wired_residency_cliff_blocks_ane(self):
        l = layer(x.LayerKind.SHEXP, weight=14.0)
        with pytest.raises(x.Ineligible, match="cliff"):
            x.ane_cost_us(l, x.chip("t8132"), x.Context())   # 13.3 GiB budget
        # A >=36 GB-budget part keeps the same layer resident.
        assert x.ane_cost_us(l, x.chip("t6050"), x.Context()) > 0

    def test_wired_cliff_routes_gpu_with_reason(self):
        r = x.route(layer(x.LayerKind.SHEXP, weight=14.0), x.chip("t8132"))
        assert r.backend == "gpu" and "cliff" in r.reason


class TestGpuCost:
    def test_narrow_beats_wide_per_core(self):
        l = layer(x.LayerKind.ROUTED_MOE, gflops=8.0)
        narrow = x.gpu_cost_us(l, x.chip("t8152"), x.Context())
        wide = x.gpu_cost_us(l, x.chip("t6050"), x.Context())
        # Wide is faster in absolute terms only because of core count; the
        # per-core constants still favor narrow.
        assert (x.GPU_US_PER_GFLOP_CORE[x.GpuRegime.NAX_NARROW]
                < x.GPU_US_PER_GFLOP_CORE[x.GpuRegime.NAX_WIDE])
        assert wide < narrow

    def test_static_step_cliff_kicks_in(self):
        small = layer(x.LayerKind.ROUTED_MOE, gflops=x.STATIC_STEP_GFLOP)
        big = layer(x.LayerKind.ROUTED_MOE, gflops=x.STATIC_STEP_GFLOP + 4.0)
        c = x.chip("t6021")
        per = x.GPU_US_PER_GFLOP_CORE[x.GpuRegime.STATIC] / c.gpu_cores
        over = x.gpu_cost_us(big, c, x.Context()) - x.gpu_cost_us(small, c, x.Context())
        assert over == pytest.approx(4.0 * x.STATIC_STEP_PENALTY * per)

    def test_reg_heavy_sign_flip_narrow_vs_wide(self):
        base = layer(x.LayerKind.ROUTED_MOE, reg_heavy=False)
        heavy = layer(x.LayerKind.ROUTED_MOE, reg_heavy=True)
        for c in (x.chip("t8142"), x.chip("t8152")):
            assert x.gpu_cost_us(heavy, c, x.Context()) \
                < x.gpu_cost_us(base, c, x.Context())       # +2% on narrow
        for c in (x.chip("t6050"), x.chip("t6051")):
            assert x.gpu_cost_us(heavy, c, x.Context()) \
                > x.gpu_cost_us(base, c, x.Context())       # -2.8% on wide

    def test_dynamic_cache_reg_tax_on_kv(self):
        c = x.chip("t8132")
        moe = x.gpu_cost_us(layer(x.LayerKind.ROUTED_MOE), c, x.Context())
        kv = x.gpu_cost_us(layer(x.LayerKind.KV), c, x.Context())
        assert kv - moe == pytest.approx(2.0 * x.DYNAMIC_REG_TAX_US_PER_GIB)

    def test_lpm_makes_wide_dispatch_bound(self):
        l = layer(x.LayerKind.ROUTED_MOE, gflops=1.0)
        c = x.chip("t6051")
        normal = x.gpu_cost_us(l, c, x.Context())
        pinned = x.gpu_cost_us(l, c, x.Context(lpm=True))
        assert pinned - x.HANDOFF_US >= x.LP_DISPATCH_US
        assert pinned > normal

    def test_lpm_does_nothing_without_a_cap_row(self):
        l = layer(x.LayerKind.ROUTED_MOE)
        c = x.chip("t6050")          # M5 Max is wide but carries no lp_cap pin
        assert x.gpu_cost_us(l, c, x.Context(lpm=True)) \
            == x.gpu_cost_us(l, c, x.Context())

    def test_gpu_chain_removes_the_handoff(self):
        l = layer(x.LayerKind.ROUTED_MOE)
        c = x.chip("t8142")
        plain = x.gpu_cost_us(l, c, x.Context())
        chained = x.gpu_cost_us(l, c, x.Context(gpu_chain=True))
        # The ~290-314 us bubble plus the narrow share (+5.74-9.07% on M5 10c).
        assert plain - chained == pytest.approx(x.HANDOFF_US + x.HANDOFF_NARROW_US)

    def test_gpu_chain_leaves_unchainable_layers_alone(self):
        l = layer(x.LayerKind.ROUTED_MOE, chainable=False)
        c = x.chip("t8142")
        assert x.gpu_cost_us(l, c, x.Context(gpu_chain=True)) \
            == x.gpu_cost_us(l, c, x.Context())

    def test_narrow_handoff_is_larger_than_wide(self):
        l = layer(x.LayerKind.ROUTED_MOE, gflops=0.0)
        narrow = x.gpu_cost_us(l, x.chip("t8142"), x.Context())
        wide = x.gpu_cost_us(l, x.chip("t6050"), x.Context())
        assert narrow - wide == pytest.approx(x.HANDOFF_NARROW_US)


class TestRouteAndCrossover:
    def test_same_layer_flips_between_static_chips(self):
        # 10c M2's GPU is too narrow to beat the ANE; the 19c Pro's is not —
        # same generation, pure core-count crossover. Weighted 5 GiB so the
        # per-GiB ANE stream price (390 µs) lands between the two GPU legs
        # (418 µs on 10c, 362 µs on 19c).
        l = layer(x.LayerKind.SHEXP, weight=5.0)
        r = x.crossover(l, x.chip("t8112"), x.chip("t6020"))
        assert r["M2"] == "ane" and r["M2 Pro"] == "gpu" and r["flip"]

    def test_mo2_shexp_overlaps_only_on_dual_engine(self):
        l = layer(x.LayerKind.SHEXP)
        assert x.route(l, x.chip("t8152")).overlapped is True
        assert x.route(l, x.chip("t8142")).overlapped is False

    def test_overlap_requires_the_flag(self):
        l = layer(x.LayerKind.SHEXP)
        r = x.route(l, x.chip("t8152"), x.Context(overlap_mode2=False))
        assert r.overlapped is False

    def test_non_shexp_never_overlaps(self):
        r = x.route(layer(x.LayerKind.ATTENTION), x.chip("t8152"))
        assert r.overlapped is False

    def test_routed_moe_is_gpu_everywhere(self):
        l = layer(x.LayerKind.ROUTED_MOE)
        for c in x.CHIPS.values():
            assert x.route(l, c).backend == "gpu", c.name

    def test_crossover_reports_reasons(self):
        r = x.crossover(layer(x.LayerKind.SHEXP), x.chip("t8112"), x.chip("t8152"))
        assert set(r) == {"layer", "M2", "M6", "flip", "reasons"}
        assert len(r["reasons"]) == 2

    def test_chip_with_no_ane_routes_gpu(self):
        no_ane = x.Chip("test", "t0000", 0, 0, 8, x.GpuRegime.STATIC, 0, 0.0)
        r = x.route(layer(x.LayerKind.SHEXP), no_ane)
        assert r.backend == "gpu"


class TestPlan:
    def moe_block(self):
        return [layer(x.LayerKind.SHEXP, "shexp0"),
                layer(x.LayerKind.ROUTED_MOE, "moe0", gflops=8.0)]

    def test_mode2_overlap_folds_into_the_gpu_leg(self):
        c = x.chip("t8152")
        p = x.plan(self.moe_block(), c)
        shexp, moe = p["rows"]
        assert shexp["overlapped"] and moe["backend"] == "gpu"
        assert p["critical_path_us"] == pytest.approx(
            max(shexp["cost_us"], moe["cost_us"]))
        # Without Mode-2 the same block pays both legs serially.
        serial = x.plan(self.moe_block(), c, x.Context(overlap_mode2=False))
        assert serial["critical_path_us"] == pytest.approx(
            shexp["cost_us"] + moe["cost_us"])

    def test_overlap_only_pays_when_it_wins(self):
        c = x.chip("t8152")
        with_ovl = x.plan(self.moe_block(), c)
        without = x.plan(self.moe_block(), c, x.Context(overlap_mode2=False))
        assert with_ovl["critical_path_us"] < without["critical_path_us"]

    def test_overlapped_legs_serialize_with_each_other(self):
        c = x.chip("t8152")
        layers = [layer(x.LayerKind.SHEXP, "a"), layer(x.LayerKind.SHEXP, "b"),
                  layer(x.LayerKind.ROUTED_MOE, "moe", gflops=0.5)]
        p = x.plan(layers, c)
        ane = sum(r["cost_us"] for r in p["rows"] if r["overlapped"])
        moe = p["rows"][-1]["cost_us"]
        assert p["critical_path_us"] == pytest.approx(max(ane, moe))

    @pytest.mark.parametrize("barrier", [
        layer(x.LayerKind.KV), layer(x.LayerKind.ATTENTION),
        layer(x.LayerKind.ATTENTION, weight=21), layer(x.LayerKind.SHEXP, weight=21),
    ])
    def test_only_adjacent_moe_can_hide_work(self, barrier):
        c = x.chip("M6")
        expert, moe = self.moe_block()
        layers = [expert, barrier, moe, expert]
        assert x.plan(layers, c) == x.plan(layers, c, x.Context(overlap_mode2=False))

    def test_chained_gpu_changes_the_winning_suffix_with_width(self):
        ctx = x.Context(gpu_chain=True)
        expert, moe = self.moe_block()
        layers = [replace(expert, name="large", weight_gib=8), expert, moe]
        # On M6 only the second expert fits under MoE. Neither fits on
        # the wider GPU, where even a serial GPU pair beats ANE dispatch.
        narrow = x.plan(layers, x.chip("M6"), ctx)
        assert [(r["backend"], r["overlapped"]) for r in narrow["rows"]] == [
            ("gpu", False), ("ane", True), ("gpu", False)]
        assert narrow["critical_path_us"] == pytest.approx(
            sum(x.gpu_cost_us(leg, x.chip("M6"), ctx) for leg in (layers[0], moe)))
        wide = x.plan(layers, x.chip("M5 Ultra"), ctx)
        assert all(r["backend"] == "gpu" and not r["overlapped"] for r in wide["rows"])

    def test_tie_keeps_serial_gpu_and_next_block_starts_fresh(self):
        ctx = x.Context(gpu_chain=True)
        expert, moe = self.moe_block()
        layers = [replace(expert, work_gflops=0), moe, expert, moe, moe, expert]
        p = x.plan(layers, x.chip("M6"), ctx)
        assert [r["overlapped"] for r in p["rows"]] == [False, False, True, False, False, False]
        assert p["critical_path_us"] == pytest.approx(
            sum(x.gpu_cost_us(layers[i], x.chip("M6"), ctx) for i in (1, 3, 4, 5)))

    @pytest.mark.parametrize("soc", ["t8152", "t6051", "t6002", "t8142"])
    @pytest.mark.parametrize("ctx", [x.Context(), x.Context(gpu_chain=True),
                                     x.Context(gpu_chain=True, lpm=True)])
    def test_matches_exhaustive_ordered_schedules(self, soc, ctx):
        c = x.chip(soc)
        expert, moe = self.moe_block()
        choices = [expert, replace(expert, weight_gib=8), replace(expert, work_gflops=24),
                   replace(expert, weight_gib=c.wired_gib + 1)]
        gpu = x.gpu_cost_us(moe, c, ctx)
        for experts in product(choices, repeat=3):
            # Enumerate every serial prefix and concurrent suffix directly.
            costs = []
            for start in range(len(experts) + 1):
                if c.ane_engines != 2 and start < len(experts):
                    continue
                try:
                    ane = sum(x.ane_cost_us(leg, c, ctx) for leg in experts[start:])
                except x.Ineligible:
                    continue
                prefix = sum(x.route(leg, c, replace(ctx, overlap_mode2=False)).cost_us
                             for leg in experts[:start])
                costs.append(prefix + max(ane, gpu))
            p = x.plan([*experts, moe], c, ctx)
            assert p["critical_path_us"] == pytest.approx(min(costs))
            rows = p["rows"][:-1]
            serial = sum(r["cost_us"] for r in rows if not r["overlapped"])
            queued = sum(r["cost_us"] for r in rows if r["overlapped"])
            assert serial + max(queued, gpu) == pytest.approx(min(costs))


class TestConstants:
    def test_receipt_pins(self):
        assert x.DUAL_ANE_DISPATCH_SPEEDUP == 2.13        # T8152 wavefront
        assert x.REG_HEAVY_NARROW_GAIN == 0.98            # +2% on M6 12c
        assert x.REG_HEAVY_WIDE_LOSS == 1.028             # -2.8% on M5 Max 40c
        assert 290 <= x.HANDOFF_US <= 314                 # the chained bubble


def test_a_nan_weight_is_refused_at_construction_not_routed_silently():
    with pytest.raises(ValueError, match="weight_gib"):
        layer(x.LayerKind.SHEXP, weight=float("nan"))


def test_an_inf_gflops_is_refused_by_name():
    with pytest.raises(ValueError, match="work_gflops"):
        layer(x.LayerKind.ATTENTION, gflops=float("inf"))


def test_negative_sizes_are_refused():
    with pytest.raises(ValueError, match="weight_gib must be a finite non-negative"):
        layer(x.LayerKind.SHEXP, weight=-1.0)
    with pytest.raises(ValueError, match="work_gflops must be a finite non-negative"):
        layer(x.LayerKind.SHEXP, gflops=-4.0)


def test_bools_do_not_count_as_sizes():
    with pytest.raises(ValueError, match="weight_gib"):
        layer(x.LayerKind.SHEXP, weight=True)


def test_zero_sizes_stay_legal():
    l = layer(x.LayerKind.ATTENTION, weight=0.0, gflops=0.0)
    assert l.weight_gib == 0.0 and l.work_gflops == 0.0


def test_every_table_row_still_routes_the_whole_stack():
    layers = [layer(x.LayerKind.SHEXP), layer(x.LayerKind.ROUTED_MOE),
              layer(x.LayerKind.ATTENTION, weight=0.5), layer(x.LayerKind.KV, weight=0.5)]
    for c in x.CHIPS.values():
        out = x.plan(layers, c)
        assert out["critical_path_us"] > 0


class TestProjectionSplit:
    def test_batch_and_prefill_reuse_weights(self):
        p = x.Projection(1024, 512, batch=3, prefill=64)
        shard = p.layer(256)
        assert shard.weight_gib == 1024 * 256 * 2 / (1 << 30)
        assert shard.work_gflops == 2 * 1024 * 256 * 3 * 64 / 1e9
        assert shard == x.Projection(1024, 512, prefill=192).layer(256)

    def test_same_projection_flips_with_gpu_width(self):
        p = x.Projection(2048, 2048, prefill=128)
        assert x.plan_split(p, x.chip("M5"))["backend"] == "ane"
        assert x.plan_split(p, x.chip("M5 Max"))["backend"] == "gpu"
        p = replace(p, batch=3)
        assert x.plan_split(p, x.chip("M6"))["backend"] == "ane"
        assert x.plan_split(p, x.chip("M5 Ultra"))["backend"] == "gpu"

    def test_more_rows_or_wider_inputs_change_the_minimum(self):
        c = x.chip("M5")
        p = x.Projection(2048, 2048, prefill=128)
        assert x.plan_split(replace(p, batch=2), c)["backend"] == "gpu"
        assert x.plan_split(replace(p, in_dim=4096), c)["backend"] == "gpu"
        split = x.plan_split(replace(p, prefill=2048), c)
        assert split["backend"] == "split"
        assert split["cost_us"] < min(split["ane_only_us"], split["gpu_only_us"])
        assert split["cost_us"] == pytest.approx(
            split["handoff_us"] + max(split["ane_us"], split["gpu_compute_us"]))
        serial = x.plan_split(replace(p, prefill=2048), c, x.Context(overlap_mode2=False))
        assert serial["cost_us"] == min(split["ane_only_us"], split["gpu_only_us"])

    def test_low_power_floor_uses_the_smallest_winning_shard(self):
        p = x.Projection(4096, 4096, prefill=1180)
        result = x.plan_split(p, x.chip("M5 Ultra"), x.Context(lpm=True))
        # Both 64 and 128 hit the same GPU floor; don't wire the extra group.
        assert result["cost_us"] == x.HANDOFF_US + x.LP_DISPATCH_US
        assert result["ane_cols"] == 64

    def test_residency_applies_to_the_shard_including_padding(self):
        p = x.Projection(4096, 4097, prefill=2048)
        c = replace(x.chip("M6"), wired_gib=p.layer(128).weight_gib)
        result = x.plan_split(p, c)
        assert (result["ane_cols"], result["gpu_cols"]) == (128, 3969)
        assert result["ane_only_us"] is None
        # A 65-column endpoint would need two groups of 64, not 65 columns.
        c = replace(c, wired_gib=p.layer(65).weight_gib)
        assert x.plan_split(replace(p, out_dim=65), c)["ane_only_us"] is None

    @pytest.mark.parametrize("kind", [x.LayerKind.KV, x.LayerKind.ROUTED_MOE])
    def test_gpu_only_kinds_never_split(self, kind):
        p = x.Projection(4096, 4096, prefill=1024, kind=kind)
        result = x.plan_split(p, x.chip("M6"))
        assert result["backend"] == "gpu" and result["ane_only_us"] is None
        assert result["ane_us"] == 0 and result["gpu_cols"] == p.out_dim
        json.dumps(result, allow_nan=False)

    def test_no_ane_and_no_forced_mode2(self):
        p = x.Projection(64, 7)
        c = x.chip("M6")
        assert x.plan_split(p, replace(c, ane_engines=0))["backend"] == "gpu"
        # A single projection has no independent MoE leg to hide under.
        result = x.plan_split(p, c, x.Context(gpu_chain=True))
        assert result["backend"] == "gpu" and result["handoff_us"] == 0
        assert result["ane_only_us"] == pytest.approx(
            x.ANE_DISPATCH_US[18] / 2.13 + 2 * 64 * 64 / (1 << 30) * x.ANE_GIB_US
            + 2 * 64 * 64 / 1e9 * 160 / 2)

    @pytest.mark.parametrize("field", ["in_dim", "out_dim", "batch", "prefill"])
    def test_positive_integer_dimensions(self, field):
        for bad in (0, -1, True, 1.5, float("nan"), float("inf")):
            with pytest.raises(ValueError, match=field):
                replace(x.Projection(128, 128), **{field: bad})

    @pytest.mark.parametrize("name", ["M1", "M2", "M5", "M6", "M5 Max", "M5 Ultra"])
    @pytest.mark.parametrize("ctx", [x.Context(), x.Context(gpu_chain=True, lpm=True)])
    def test_matches_exhaustive_column_search(self, name, ctx):
        c = x.chip(name)
        step = 32 * c.ane_engines
        for width, rows in [(1, 1), (65, 8), (2048, 128), (4097, 512), (4096, 4096)]:
            p = x.Projection(4096, width, prefill=rows, reg_heavy=True)
            result = x.plan_split(p, c, ctx)
            assert result["ane_cols"] + result["gpu_cols"] == width
            if result["gpu_cols"]:
                assert result["ane_cols"] % step == 0

            # Independent linear oracle, including both endpoints and the
            # padded tail. Price the GPU leg without its serial handoff.
            costs = {}
            for n in [*range(0, width, step), width]:
                ane = gpu = handoff = 0.0
                if n:
                    shard = p.layer((n + step - 1) // step * step)
                    ane = (x.ane_cost_us(shard, c, ctx)
                           + shard.work_gflops * 160 / c.ane_engines)
                if n < width:
                    shard = p.layer(width - n)
                    gpu = x.gpu_cost_us(shard, c, replace(ctx, gpu_chain=True))
                    handoff = x.gpu_cost_us(shard, c, ctx) - gpu
                costs[n] = max(ane, gpu) + handoff
            assert result["cost_us"] == pytest.approx(costs[result["ane_cols"]])
            assert result["cost_us"] == pytest.approx(min(costs.values()))


def test_projection_cli_and_legacy_table(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["route", "--chip", "t6050", "--projection",
                                     "2048", "2048", "--batch", "2", "--prefill", "64"])
    x.main()
    result = json.loads(capsys.readouterr().out)
    assert result == x.plan_split(x.Projection(2048, 2048, 2, 64), x.chip("M5 Max"))
    monkeypatch.setattr(sys, "argv", ["route", "--table"])
    x.main()
    rows = json.loads(capsys.readouterr().out)
    assert [row["chip"] for row in rows] == [c.name for c in x.CHIPS.values()]
    assert all("ane_cols" not in row and "reason" in row for row in rows)


@pytest.mark.parametrize("args", [["--batch", "2"], ["--projection", "2", "3", "--gflops", "1"],
                                  ["--projection", "2", "3", "--prefill", "0"]])
def test_projection_cli_rejects_ambiguous_or_invalid_input(monkeypatch, capsys, args):
    monkeypatch.setattr(sys, "argv", ["route", *args])
    with pytest.raises(SystemExit) as exc:
        x.main()
    assert exc.value.code == 2
    assert "error:" in capsys.readouterr().err
