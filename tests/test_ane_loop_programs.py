#!/usr/bin/env python3
"""Looped-block program reuse over the H18G resident-slot model (WB #355)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import ane_loop_programs as lp  # noqa: E402
import ane_pal_lut as pal  # noqa: E402


def _block(block_id, programs=2, table=(0.0, 1.0, -1.0, 2.0)):
    descs = [pal.pal_descriptor(_palette_weights(table), pal.PAL_2, kdim=4, ndim=4)
             for _ in range(programs)]
    return lp.ProgramPackage(block_id, [f"image-{block_id}-{i}".encode() for i in range(programs)], descs)


def _palette_weights(table):
    return [table[i % len(table)] for i in range(16)]  # fills the 4x4 plane


class TestLoopSteadyState:
    def test_first_iteration_loads_everything_and_the_rest_reuse(self):
        cache = lp.LoopProgramCache()
        block = _block("inkling-block")
        plans = cache.run_loop(block, 9)
        assert plans[0]["loads"] == (0, 1) and plans[0]["reused"] is False
        assert all(p["reused"] and p["loads"] == () for p in plans[1:])
        assert cache.stats["loads"] == 2 and cache.stats["reused"] == 8

    def test_a_looped_block_keeps_palettized_tables_hot_across_iterations(self):
        cache = lp.LoopProgramCache()
        block = _block("looped", programs=1)
        for plan in cache.run_loop(block, 64):
            pass
        assert cache.stats["loads"] == 1  # one LOAD_PROGRAM for the whole loop
        assert cache.stats["reused"] == 63

    def test_fingerprint_covers_image_and_descriptors(self):
        cache = lp.LoopProgramCache()
        a = _block("same-image", table=(0.0, 1.0, -1.0, 2.0))
        b = lp.ProgramPackage("same-image", a.programs, a.descriptors)  # same image, same weights
        cache.bind(a)
        plan = cache.bind(b)
        assert plan["reused"] is True

    def test_descriptor_change_forces_a_new_identity(self):
        cache = lp.LoopProgramCache()
        a = _block("weights-move", table=(0.0, 1.0, -1.0, 2.0))
        cache.bind(a)
        b = _block("weights-move", table=(0.0, 1.0, -1.0, 4.0))
        with pytest.raises(ValueError, match="changed mid-loop"):
            cache.bind(b)
        assert cache.stats["refusals"] == 1


class TestReloadPolicy:
    def test_weight_updated_leg_reloads_only_when_allowed(self):
        cache = lp.LoopProgramCache()
        a = _block("leg", programs=1)
        cache.bind(a)
        b = _block("leg", programs=1, table=(0.0, 1.0, -1.0, 4.0))
        plan = cache.bind(b, allow_reload=True)
        assert plan["reused"] is False and plan["loads"] == (0,)
        assert cache.stats["loads"] == 2 and cache.stats["evictions"] == 0  # slots were free; the stale identity lingers until LRU

    def test_changed_identity_of_a_different_block_is_not_a_refusal(self):
        cache = lp.LoopProgramCache()
        cache.bind(_block("block-a", programs=1))
        plan = cache.bind(_block("block-b", programs=1))
        assert plan["reused"] is False  # a new block arriving is normal, not a mid-loop change


class TestSlotBudget:
    def test_residency_is_an_lru_over_sixteen_slots(self):
        cache = lp.LoopProgramCache()
        for i in range(8):
            cache.bind(_block(f"b{i}", programs=2))
        assert len(cache._resident) == 8 and cache.stats["evictions"] == 0
        cache.bind(_block("b0", programs=2))  # re-binding b0 refreshes its LRU position
        for i in range(9, 16):
            cache.bind(_block(f"b{i}", programs=2))  # 15 distinct now, one slot free
        assert cache.stats["evictions"] == 0
        cache.bind(_block("b16", programs=2))  # must evict the least recently used
        assert cache.stats["evictions"] == 1

    def test_a_block_larger_than_the_engine_refuses(self):
        cache = lp.LoopProgramCache(slot_count=16)
        with pytest.raises(ValueError, match="cannot be resident"):
            cache.bind(_block("too-big", programs=17))

    def test_bad_slot_count_refuses(self):
        with pytest.raises(ValueError, match="slot_count"):
            lp.LoopProgramCache(slot_count=0)

    def test_zero_iterations_refuse(self):
        with pytest.raises(ValueError, match="iterations"):
            lp.LoopProgramCache().run_loop(_block("x"), 0)


class TestFingerprintAndStats:
    def test_fingerprints_are_stable_across_rebuilds(self):
        a = _block("stable", programs=2)
        b = _block("stable", programs=2)
        assert a.fingerprint == b.fingerprint

    def test_stats_survive_a_full_loop_and_report_reuse_share(self):
        cache = lp.LoopProgramCache()
        cache.run_loop(_block("steady", programs=3), 33)
        assert cache.stats == {"reused": 32, "loads": 3, "evictions": 0, "refusals": 0}
