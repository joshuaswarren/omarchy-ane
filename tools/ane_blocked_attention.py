#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Plan fused causal attention tiles for a backend with a known SRAM budget.

A dispatch holds a panel of Q tiles and their online softmax state for one
KV head and its grouped query heads. Stream each K/V tile once per panel;
reuse one score/probability slab across Q tiles and query heads. Only the
normalized panel output crosses the dispatch boundary. This is a lowering
contract, not a claim that existing ANEP packs keep these values in SRAM.
"""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path

TENSOR_BYTES = 2       # FP16 Q/K/V and final output
ACCUM_BYTES = 4        # FP32 score/probability, numerator, running max and sum
PLAN_SCHEMA = "ane-attention-tiles-v1"


def _ceil_div(value: int, step: int) -> int:
    return (value + step - 1) // step


@dataclass(frozen=True)
class Workload:
    tokens: int
    prefill_block: int
    query_heads: int
    kv_heads: int
    head_dim: int
    window: int | None = None   # causal window including self; None means global

    def __post_init__(self):
        if min(self.tokens, self.prefill_block, self.query_heads, self.kv_heads, self.head_dim) <= 0:
            raise ValueError("all workload dimensions must be positive")
        if self.query_heads % self.kv_heads:
            raise ValueError("each KV head must own an equal group of query heads")
        if self.window is not None and self.window <= 0:
            raise ValueError("a causal window must include at least the current token")

    @property
    def heads_per_group(self) -> int:
        return self.query_heads // self.kv_heads


@dataclass(frozen=True, order=True)
class Tile:
    q: int       # fixed rows per Q tile
    k: int       # fixed columns per K/V tile
    reuse: int   # Q tiles sharing each K/V load

    def __post_init__(self):
        if min(self.q, self.k, self.reuse) <= 0:
            raise ValueError("Q, K and reuse tile sizes must be positive")


@dataclass(frozen=True)
class Span:
    start: int
    stop: int   # exclusive, in unpadded absolute token coordinates

    @property
    def rows(self) -> int:
        return self.stop - self.start


@dataclass(frozen=True)
class Panel:
    queries: tuple[Span, ...]
    keys: Span
    window: int | None

    def steps(self, tile: Tile) -> Iterator[tuple[Span, tuple[int, ...]]]:
        """One K/V load and the Q tile indices that can attend to it."""
        for start in range(self.keys.start, self.keys.stop, tile.k):
            keys = Span(start, min(start + tile.k, self.keys.stop))
            active = tuple(i for i, q in enumerate(self.queries)
                           if keys.start < q.stop and keys.stop > _oldest(q.start, self.window))
            yield keys, active


def _oldest(query_start: int, window: int | None) -> int:
    return 0 if window is None else max(0, query_start - window + 1)


def block_panels(workload: Workload, tile: Tile, start: int) -> Iterator[Panel]:
    """Yield the panel schedule for one prefill block, reused for each KV head.

    K/V for real tokens through this block must already be available to the
    kernel; causal and sliding masks are applied per score using absolute
    positions. The oldest keys needed by the block must not be evicted before
    it runs. SRAM slots may be padded, but no padded token is read from or
    written to the KV cache. A KV head h owns query heads [h*g, (h+1)*g).
    """
    if not 0 <= start < workload.tokens or start % workload.prefill_block:
        raise ValueError("start must be an unpadded prefill block boundary")
    stop = min(start + workload.prefill_block, workload.tokens)
    for panel_start in range(start, stop, tile.q * tile.reuse):
        panel_stop = min(panel_start + tile.q * tile.reuse, stop)
        queries = tuple(Span(q, min(q + tile.q, panel_stop))
                        for q in range(panel_start, panel_stop, tile.q))
        yield Panel(queries, Span(_oldest(panel_start, workload.window), panel_stop), workload.window)


def _floor_sum(count: int, step: int, offset: int, divisor: int) -> int:
    """Sum floor((step*i + offset) / divisor) for i in [0, count).

    Remove the quotient terms, then exchange the remaining rows and columns
    under the integer line. Each exchange decreases the divisor.
    """
    total = 0
    while count:
        slope, step = divmod(step, divisor)
        intercept, offset = divmod(offset, divisor)
        total += slope * count * (count - 1) // 2 + intercept * count
        count, offset = divmod(step * count + offset, divisor)
        if count:
            step, divisor = divisor, step
    return total


def _prefix_visits(blocks: int, width: int, tile: Tile) -> int:
    """Sum visits over whole blocks in which every query still sees key zero."""
    q, k = tile.q, tile.k
    queries = _ceil_div(width, q)
    if width % k == 0:
        first = _floor_sum(queries - 1, q, q + k - 1, k) + width // k
        return blocks * first + queries * (width // k) * blocks * (blocks - 1) // 2
    if blocks < queries:
        return sum(_floor_sum(queries - 1, q, base + q + k - 1, k)
                   + _ceil_div(base + width, k) for base in range(0, blocks * width, width))
    return sum(_floor_sum(blocks, width, end + k - 1, k) for end in range(q, width, q)) + \
        _floor_sum(blocks, width, width + k - 1, k)


def _panel_visits(rows: int, tile: Tile, lag: int, lead: int) -> int:
    """Subtract the K tiles entirely before the oldest key of each Q tile."""
    q, k = tile.q, tile.k
    queries = _ceil_div(rows, q)
    visits = _floor_sum(queries - 1, q, lead + q + k - 1, k) + _ceil_div(lead + rows, k)
    first = _ceil_div(lag - lead, q)
    if first < queries:
        visits -= _floor_sum(queries - first, q, lead + first * q - lag, k)
    return visits


def _window_block(width: int, tile: Tile, lag: int, base: int) -> tuple[int, int]:
    """Return one block's key rows and Q/K visits."""
    stride = tile.q * tile.reuse
    if base >= lag:
        whole, tail = divmod(width, stride)
        visits = whole * _panel_visits(stride, tile, lag, lag) if whole else 0
        if tail:
            visits += _panel_visits(tail, tile, lag, lag)
        return width + _ceil_div(width, stride) * lag, visits
    rows = visits = 0
    for offset in range(0, width, stride):
        count = min(stride, width - offset)
        lead = min(lag, base + offset)
        rows += lead + count
        visits += _panel_visits(count, tile, lag, lead)
    return rows, visits


def _schedule_counts(workload: Workload, tile: Tile) -> tuple[int, int, int]:
    """Count panels, key rows and Q/K visits without materializing a schedule."""
    step = workload.prefill_block
    full, tail = divmod(workload.tokens, step)
    stride = tile.q * tile.reuse
    per_block = _ceil_div(step, stride)
    panels = full * per_block + _ceil_div(tail, stride)
    lag = workload.tokens if workload.window is None else workload.window - 1
    last_query = (step - 1) // tile.q * tile.q
    covered = min(full, (lag + step - last_query) // step)
    rows = visits = 0
    if covered:
        ends = stride * per_block * (per_block - 1) // 2 + step
        rows = covered * ends + per_block * step * covered * (covered - 1) // 2
        visits = _prefix_visits(covered, step, tile)
    if covered < full and covered * step < lag:
        cut_rows, cut_visits = _window_block(step, tile, lag, covered * step)
        rows += cut_rows
        visits += cut_visits
        covered += 1
    if covered < full:
        steady_rows, steady_visits = _window_block(step, tile, lag, covered * step)
        rows += (full - covered) * steady_rows
        visits += (full - covered) * steady_visits
    if tail:
        tail_rows, tail_visits = _window_block(tail, tile, lag, full * step)
        rows += tail_rows
        visits += tail_visits
    return panels, rows, visits


def live_bytes(workload: Workload, tile: Tile, alignment: int) -> int:
    """Aligned simultaneous allocations, excluding the backend's scratch reserve."""
    d = workload.head_dim
    q_rows = tile.q * tile.reuse * workload.heads_per_group
    q_units = _ceil_div(q_rows * d * TENSOR_BYTES, alignment)
    kv_units = _ceil_div(tile.k * d * TENSOR_BYTES, alignment)
    numerator = _ceil_div(q_rows * d * ACCUM_BYTES, alignment)
    reduction = _ceil_div(q_rows * ACCUM_BYTES, alignment)
    scores = _ceil_div(tile.q * tile.k * ACCUM_BYTES, alignment)
    return alignment * (q_units + 2 * kv_units + numerator + 2 * reduction + scores)


@dataclass(frozen=True)
class DeviceProfile:
    target: str
    source: str
    sram_bytes: int
    reserve_bytes: int
    alignment_bytes: int
    dram_bytes_per_s: float
    gemm_flops_per_s: float
    launch_s: float     # one fused panel/KV-head dispatch
    tile_s: float       # per-head Q/K tile overhead not counted as GEMM work

    def __post_init__(self):
        if self.target not in {"H16", "H17", "H18", "H18G"} or not self.source:
            raise ValueError("specify the ANE target and provenance of the profile")
        if not 0 <= self.reserve_bytes < self.sram_bytes or self.alignment_bytes <= 0:
            raise ValueError("provide a usable SRAM budget, reserve and allocation alignment")
        rates = (self.dram_bytes_per_s, self.gemm_flops_per_s)
        if not all(math.isfinite(rate) and rate > 0 for rate in rates):
            raise ValueError("effective DRAM and GEMM rates must be positive and finite")
        if not all(math.isfinite(cost) and cost >= 0 for cost in (self.launch_s, self.tile_s)):
            raise ValueError("launch and tile costs must be finite and nonnegative")


@dataclass(frozen=True)
class Estimate:
    sram_bytes: int        # aligned peak including reserve
    dispatches: int
    matrix_tiles: int     # per head, including partial causal/padded tiles
    gemm_flops: int
    q_output_bytes: int
    kv_bytes: int
    fused_dram_bytes: int
    staged_dram_bytes: int
    fused_seconds: float
    staged_seconds: float
    fused_attention_tok_s: float
    staged_attention_tok_s: float


def estimate(workload: Workload, tile: Tile, profile: DeviceProfile) -> Estimate:
    """One-layer traffic/time model for the same tiled work with and without a spill.

    The staged arm materializes the padded FP32 score slab once (write + read
    per tile). Both arms otherwise use identical tiling, K/V loads, GEMM work
    and dispatch costs. This isolates the score traffic; it doesn't assume
    any extra launches, probability traffic, or state spilling in the staged
    arm. Time sums GEMM, DRAM and calibrated launch/tile costs, with no credit
    for overlap. Q/K/V projection, cache writes and the rest of prefill are
    not included.
    """
    peak = live_bytes(workload, tile, profile.alignment_bytes) + profile.reserve_bytes
    if peak > profile.sram_bytes:
        raise ValueError(f"tile {tile} requires {peak} SRAM bytes, budget is {profile.sram_bytes}")
    return _describe(workload, profile, peak, _cost(workload, tile, profile))


def _cost(workload: Workload, tile: Tile, profile: DeviceProfile):
    panels, kv_rows, visits = _schedule_counts(workload, tile)

    dispatches = panels * workload.kv_heads
    matrix_tiles = visits * workload.query_heads
    cells = matrix_tiles * tile.q * tile.k
    # QK and PV, each with two FLOPs per multiply-add.
    flops = 4 * cells * workload.head_dim
    q_output = 2 * workload.tokens * workload.query_heads * workload.head_dim * TENSOR_BYTES
    kv = 2 * kv_rows * workload.kv_heads * workload.head_dim * TENSOR_BYTES
    fused_dram = q_output + kv
    same_work = (flops / profile.gemm_flops_per_s + dispatches * profile.launch_s
                 + matrix_tiles * profile.tile_s)
    fused = same_work + fused_dram / profile.dram_bytes_per_s
    return fused, fused_dram, same_work, cells, dispatches, matrix_tiles, flops, q_output, kv


def _describe(workload: Workload, profile: DeviceProfile, peak: int, cost) -> Estimate:
    fused, fused_dram, same_work, cells, dispatches, matrix_tiles, flops, q_output, kv = cost
    staged_dram = fused_dram + 2 * cells * ACCUM_BYTES
    staged = same_work + staged_dram / profile.dram_bytes_per_s
    return Estimate(peak, dispatches, matrix_tiles, flops, q_output, kv, fused_dram, staged_dram,
                    fused, staged, workload.tokens / fused, workload.tokens / staged)


def plan_attention(workload: Workload, profile: DeviceProfile, tiles: Iterable[Tile]) -> dict:
    """Select the fastest modeled tile among the backend-provided legal families."""
    best_score = best_cost = None
    for tile in set(tiles):
        peak = live_bytes(workload, tile, profile.alignment_bytes) + profile.reserve_bytes
        if peak > profile.sram_bytes:
            continue
        cost = _cost(workload, tile, profile)
        score = (cost[0], cost[1], peak, tile)
        if best_score is None or score < best_score:
            best_score, best_cost = score, cost
    if best_score is None:
        raise ValueError("none of the backend's tile families fit the SRAM budget plus reserve")
    _, _, peak, tile = best_score
    best = _describe(workload, profile, peak, best_cost)
    no_reuse = estimate(workload, Tile(tile.q, tile.k, 1), profile)
    return {"schema": PLAN_SCHEMA, "workload": asdict(workload), "profile": asdict(profile),
            "tile": asdict(tile), "estimate": asdict(best), "same_tile_no_panel_reuse": asdict(no_reuse)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="JSON workload, profile and backend-supported tiles")
    args = parser.parse_args(argv)
    config = json.loads(args.config.read_text())
    plan = plan_attention(Workload(**config["workload"]), DeviceProfile(**config["profile"]),
                          [Tile(**tile) for tile in config["tiles"]])
    print(json.dumps(plan, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
