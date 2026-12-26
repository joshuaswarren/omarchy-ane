"""Host-only checks of the tile contract, recurrence and traffic accounting."""

import json
import sys
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import ane_blocked_attention as attn


def _profile(**changes):
    fixture = attn.DeviceProfile("H18", "synthetic unit-test profile, not hardware data",
                                 512 * 1024, 4096, 64, 32e9, 10e12, 3e-6, 2e-8)
    return replace(fixture, **changes)


def _mask(query, key, window):
    valid = key <= query
    return valid if window is None else valid & (key >= query - window + 1)


@pytest.mark.parametrize("window", [None, 1, 4, 9])
def test_schedule_visits_exactly_the_causal_window_across_tails(window):
    work = attn.Workload(13, 5, 4, 2, 8, window)
    tile = attn.Tile(2, 3, 2)
    pairs, visits = [], 0
    for start in (0, 5, 10):
        for panel in attn.block_panels(work, tile, start):
            assert panel.queries[0].start >= start
            assert panel.keys.stop <= min(work.tokens, start + work.prefill_block)
            for keys, active in panel.steps(tile):
                assert keys.rows <= tile.k and active
                for i in active:
                    visits += 1
                    q = panel.queries[i]
                    pairs.extend((r, k) for r in range(q.start, q.stop) for k in range(keys.start, keys.stop)
                                 if _mask(r, k, window))
    assert sorted(pairs) == [(q, k) for q in range(work.tokens) for k in range(q + 1) if _mask(q, k, window)]
    assert attn.estimate(work, tile, _profile()).matrix_tiles == visits * work.query_heads


def test_integer_floor_sum_matches_direct_sums():
    for count in range(13):
        for step in (0, 1, 7, 16, 63):
            for offset in (0, 1, 8, 63, 71):
                for k in (1, 2, 7, 16, 31):
                    assert attn._floor_sum(count, step, offset, k) == sum(
                        (i * step + offset) // k for i in range(count))


def test_aggregate_counts_match_explicit_schedule_on_cutoffs_and_partial_blocks():
    rng = np.random.default_rng(385)
    for _ in range(144):
        n = int(rng.integers(1, 97))
        block = int(rng.integers(1, 29))
        q, k, reuse = (int(a) for a in rng.integers(1, [23, 17, 6]))
        # Exercise a window ending on a block boundary, a cutoff inside a
        # panel, single-token attention, and the fully global regime.
        for window in (None, 1, block, max(1, block + q - 1), n + 1):
            work = attn.Workload(n, block, 8, 2, 16, window)
            tile = attn.Tile(q, k, reuse)
            panels = [p for start in range(0, n, block) for p in attn.block_panels(work, tile, start)]
            visits = sum(len(active) for p in panels for _, active in p.steps(tile))
            assert attn._schedule_counts(work, tile) == (len(panels), sum(p.keys.rows for p in panels), visits)


@pytest.mark.parametrize("tokens,window", [(17, 64), (95, 78), (185, 38), (186, 37), (186, 19), (193, 1)])
def test_costs_slide_through_full_blocks_cutoff_and_tail(tokens, window):
    work = attn.Workload(tokens, 37, 8, 1, 256, window)
    tile = attn.Tile(6, 11, 3)
    panels = [p for start in range(0, tokens, 37) for p in attn.block_panels(work, tile, start)]
    visits = sum(len(active) for p in panels for _, active in p.steps(tile))
    assert attn._schedule_counts(work, tile) == (len(panels), sum(p.keys.rows for p in panels), visits)


@pytest.mark.parametrize(("block", "q", "k"), [(128, 12, 64), (120, 8, 64), (117, 16, 64)])
def test_global_counts_match_explicit_schedule_across_k_phases(block, q, k):
    # Aligned starts, a repeating 8-phase alignment, and more phases than
    # query endpoints. The tail ends mid-query and mid-panel in each case.
    work = attn.Workload(11 * block + 37, block, 8, 2, 256)
    for reuse in (1, 3, 8):
        tile = attn.Tile(q, k, reuse)
        panels = [p for start in range(0, work.tokens, block) for p in attn.block_panels(work, tile, start)]
        visits = sum(len(active) for p in panels for _, active in p.steps(tile))
        assert attn._schedule_counts(work, tile) == (len(panels), sum(p.keys.rows for p in panels), visits)


def test_planner_counts_long_context_without_expanding_dispatches(monkeypatch):
    def unexpected_expansion(*args):
        pytest.fail("costing must not enumerate the dispatch schedule")

    monkeypatch.setattr(attn, "block_panels", unexpected_expansion)
    profile = _profile()
    tile = attn.Tile(16, 64, 2)
    for window in (None, 512):
        n = 32_769
        work = attn.Workload(n, 128, 8, 2, 128, window)
        result = attn.plan_attention(work, profile, [tile])
        assert result["estimate"]["dispatches"] == (1024 + 1) * 2


def _streaming_reference(work, tile, q, k, v):
    """Interpret the public schedule with a stable online softmax recurrence."""
    got = np.zeros_like(q)
    for start in range(0, work.tokens, work.prefill_block):
        for panel in attn.block_panels(work, tile, start):
            for head in range(work.query_heads):
                kv = head // work.heads_per_group
                states = [(np.full(span.rows, -np.inf), np.zeros(span.rows), np.zeros((span.rows, work.head_dim)))
                          for span in panel.queries]
                for keys, active in panel.steps(tile):
                    for i in active:
                        span = panel.queries[i]
                        valid = _mask(np.arange(span.start, span.stop)[:, None], np.arange(keys.start, keys.stop), work.window)
                        # Rows with no valid keys in the tile must keep their state.
                        rows = valid.any(axis=1)
                        scores = q[span.start:span.stop, head][rows] @ k[keys.start:keys.stop, kv].T
                        scores = np.where(valid[rows], scores, -np.inf)
                        m, den, num = states[i]
                        next_max = np.maximum(m[rows], scores.max(axis=1))
                        old_weight = np.exp(m[rows] - next_max)
                        weights = np.exp(scores - next_max[:, None])
                        den[rows] = den[rows] * old_weight + weights.sum(axis=1)
                        num[rows] = num[rows] * old_weight[:, None] + weights @ v[keys.start:keys.stop, kv]
                        m[rows] = next_max
                for span, (_, den, num) in zip(panel.queries, states, strict=True):
                    got[span.start:span.stop, head] = num / den[:, None]
    return got


@pytest.mark.parametrize("window", [None, 1, 4])
@pytest.mark.parametrize("tile", [attn.Tile(2, 3, 2), attn.Tile(3, 2, 1)])
def test_schedule_online_softmax_matches_dense_grouped_attention(window, tile):
    work = attn.Workload(13, 5, 4, 2, 8, window)
    rng = np.random.default_rng(3)
    q = 9 * rng.normal(size=(work.tokens, work.query_heads, work.head_dim))
    k, v = rng.normal(size=(2, work.tokens, work.kv_heads, work.head_dim))
    t = np.arange(work.tokens)
    dense = np.zeros_like(q)
    for head in range(work.query_heads):
        kv = head // work.heads_per_group
        scores = np.where(_mask(t[:, None], t, window), q[:, head] @ k[:, kv].T, -np.inf)
        weights = np.exp(scores - scores.max(axis=1, keepdims=True))
        dense[:, head] = (weights / weights.sum(axis=1, keepdims=True)) @ v[:, kv]
    np.testing.assert_allclose(_streaming_reference(work, tile, q, k, v), dense, rtol=1e-12, atol=1e-12)


def test_counts_padding_gqa_and_a_matched_staged_spill():
    work = attn.Workload(5, 3, 4, 2, 4)
    tile = attn.Tile(2, 2, 2)
    profile = _profile(sram_bytes=512, reserve_bytes=64, alignment_bytes=16,
                       dram_bytes_per_s=1000, gemm_flops_per_s=1000, launch_s=0.125, tile_s=0.0625)
    row = attn.estimate(work, tile, profile)
    # 8 live Q/state rows for one KV head's two query heads. 3+5 valid KV
    # rows per KV head; 3+3 score slabs per query head, including padded tails.
    assert row.sram_bytes == 368
    assert (row.dispatches, row.matrix_tiles, row.gemm_flops) == (4, 24, 1536)
    assert (row.q_output_bytes, row.kv_bytes, row.fused_dram_bytes) == (320, 256, 576)
    assert row.staged_dram_bytes == 1344
    assert row.fused_seconds == pytest.approx(4.112)
    assert row.staged_seconds - row.fused_seconds == pytest.approx(768 / 1000)
    assert row.fused_attention_tok_s == pytest.approx(work.tokens / 4.112)


@pytest.mark.parametrize("tokens", [4096, 8193, 32768])
def test_optimizer_reuses_kv_in_long_prefill_without_adding_matrix_work(tokens):
    work = attn.Workload(tokens, 256, 8, 2, 128)
    tiles = [attn.Tile(32, 64, reuse) for reuse in (8, 1, 4, 2)]
    result = attn.plan_attention(work, _profile(), tiles)
    best, baseline = result["estimate"], result["same_tile_no_panel_reuse"]
    assert result["tile"] == {"q": 32, "k": 64, "reuse": 4}
    assert best["matrix_tiles"] == baseline["matrix_tiles"]
    assert best["q_output_bytes"] == baseline["q_output_bytes"]
    assert best["kv_bytes"] < baseline["kv_bytes"]
    assert best["fused_attention_tok_s"] > baseline["fused_attention_tok_s"]


def test_optimizer_penalizes_wasted_work_in_a_padded_tail():
    work = attn.Workload(3, 4, 4, 2, 8)
    small, large = attn.Tile(4, 4, 1), attn.Tile(8, 8, 1)
    profile = _profile()
    assert attn.estimate(work, small, profile).fused_dram_bytes == attn.estimate(work, large, profile).fused_dram_bytes
    assert attn.plan_attention(work, profile, [large, small])["tile"] == asdict(small)


def test_optimizer_accounts_for_alignment_and_reserve_at_admission():
    work, tile = attn.Workload(4096, 128, 8, 2, 128, 512), attn.Tile(16, 64, 2)
    profile = _profile(alignment_bytes=256)
    exact = attn.live_bytes(work, tile, 256) + profile.reserve_bytes
    assert attn.plan_attention(work, replace(profile, sram_bytes=exact), [tile])["estimate"]["sram_bytes"] == exact
    with pytest.raises(ValueError, match="none .* fit"):
        attn.plan_attention(work, replace(profile, sram_bytes=exact - 1), [tile])


def test_cli_exports_reproducible_plan(tmp_path, capsys):
    work, tile = attn.Workload(4096, 128, 8, 2, 128, 512), attn.Tile(16, 64, 2)
    profile = _profile(target="H16")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"workload": asdict(work), "profile": asdict(profile), "tiles": [asdict(tile)]}))
    assert attn.main([str(config)]) == 0
    assert json.loads(capsys.readouterr().out) == attn.plan_attention(work, profile, [tile])
