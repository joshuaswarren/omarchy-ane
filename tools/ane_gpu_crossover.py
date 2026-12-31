#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""Narrow-vs-wide ANE-vs-GPU layer crossover routing.

Which engine should run each kind of layer is not monotonic in chip class or
core count. The four GPU regimes measured behind this table (workbook #356,
anemll-forge v0.2.5 / qwen4-35B-v026 audits):

  * M1/M2 (G13/G14): static register + threadgroup partitioning hits hard
    occupancy step-cliffs, so the GPU pays a fixed per-dispatch penalty that
    does not scale with cores.
  * M3/M4 (G15/G16): Dynamic Caching smooths occupancy, but register-fat
    kernels steal directly from L1 and threadgroup SRAM, hurting the
    quantized MoE and KV paths most.
  * Narrow NAX (H17/H18, M5 10c, M6 12c): wants tight registers and high
    per-core occupancy; a register-heavy kernel measured +2% on M6 12c.
  * Wide NAX (M5 Max 40c, M5 Ultra 80c, 48+ MiB SLC): the same kernel
    measured -2.8% on M5 Max 40c, and the 80c part pinned at 1,620 MHz /
    55.5 W is dispatch/barrier-bound, so per-core gains do not extrapolate.

On the ANE side the crossover comes from two receipts. The H14 S-row batch
receipt on J415 (README chip table) cut a row's cost 0.178 -> 0.0223 ms once
the program was resident, so ANE wins when the layer's weights stay wired
resident — and loses when they do not (the M4 24 GB `13.3 GiB` cliff drove
95 -> 20 tok/s until the >=36 GB gate was applied). And the T8152 H18 dual-ANE
receipts measure 2.31x single-engine scaling (6,563.1 calls/s aggregate) and
2.131x/2.139x on 16-program wavefront bursts, so a second engine lowers the
ANE dispatch floor for independent programs (Mode-2 ShExp alongside a
GPU-routed MoE). The original whole-layer model prices the ANE leg per GiB
of weights streamed, with no separate compute term for matvec.

`route()` is a pure function of (layer, chip, context); `plan()` walks a
stack and reports the critical path with Mode-2 overlap folded in.
`plan_split()` instead simulates a single FP16 projection, including the
compute cost of batched rows and concurrent output-column partitions.
For example: --projection 2048 2048 --batch 2 --prefill 128 --table.
These are scheduling estimates, not measured latencies or hardware support
claims.
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass, replace
from enum import Enum

# ---------------------------------------------------------------------------
# Hardware table
# ---------------------------------------------------------------------------

class GpuRegime(Enum):
    """WB #356 four-regime taxonomy; NAX_WIDE is not "big STATIC"."""

    STATIC = "static-partition"      # G13/G14: occupancy step-cliffs
    DYNAMIC_CACHE = "dynamic-cache"  # G15/G16: regs steal L1/TG SRAM
    NAX_NARROW = "nax-narrow"        # H17/H18 10-12c: tight regs, high per-core occupancy
    NAX_WIDE = "nax-wide"            # M5 Max/Ultra 40-80c: spread wins, barrier-bound


@dataclass(frozen=True)
class Chip:
    name: str
    soc: str
    ane_gen: int          # H13..H18; 0 means no ANE data recorded
    ane_engines: int
    gpu_cores: int
    regime: GpuRegime
    slc_mib: int
    wired_gib: float      # ANE-resident weight budget before the residency cliff
    lp_cap: bool = False  # pinned clock/power regime where dispatch dominates


# GPU core counts are the public SKUs; wired_gib is the residency budget the
# host leaves the ANE, grounded in the M4 24 GB -> >=36 GB gate receipt.
CHIPS: dict[str, Chip] = {
    c.soc: c for c in (
        Chip("M1", "t8103", 13, 1, 8, GpuRegime.STATIC, 24, 8.0),
        Chip("M1 Pro", "t6000", 13, 1, 16, GpuRegime.STATIC, 24, 10.0),
        Chip("M1 Max", "t6001", 13, 1, 32, GpuRegime.STATIC, 48, 20.0),
        Chip("M1 Ultra", "t6002", 13, 2, 64, GpuRegime.STATIC, 96, 40.0),
        Chip("M2", "t8112", 14, 1, 10, GpuRegime.STATIC, 24, 8.0),
        Chip("M2 Pro", "t6020", 14, 1, 19, GpuRegime.STATIC, 32, 10.0),
        Chip("M2 Max", "t6021", 14, 1, 38, GpuRegime.STATIC, 48, 20.0),
        Chip("M2 Ultra", "t6022", 14, 2, 76, GpuRegime.STATIC, 96, 40.0),
        Chip("M3", "t8122", 15, 1, 10, GpuRegime.DYNAMIC_CACHE, 24, 10.0),
        Chip("M3 Pro", "t6030", 15, 1, 18, GpuRegime.DYNAMIC_CACHE, 32, 12.0),
        Chip("M3 Max", "t6031", 15, 1, 40, GpuRegime.DYNAMIC_CACHE, 48, 24.0),
        Chip("M4", "t8132", 16, 1, 10, GpuRegime.DYNAMIC_CACHE, 24, 13.3),
        Chip("M4 Pro", "t6040", 16, 1, 20, GpuRegime.DYNAMIC_CACHE, 32, 16.0),
        Chip("M4 Max", "t6041", 16, 1, 40, GpuRegime.DYNAMIC_CACHE, 48, 24.0),
        Chip("M5", "t8142", 17, 1, 10, GpuRegime.NAX_NARROW, 48, 16.0),
        Chip("M5 Max", "t6050", 17, 1, 40, GpuRegime.NAX_WIDE, 96, 36.0),
        # M5 Ultra SoC naming is unconfirmed; the 80c/48+ MiB SLC envelope is
        # the measured part (1,620 MHz / 55.5 W = dispatch/barrier-bound).
        Chip("M5 Ultra", "t6051", 17, 2, 80, GpuRegime.NAX_WIDE, 192, 72.0, lp_cap=True),
        Chip("M6", "t8152", 18, 2, 12, GpuRegime.NAX_NARROW, 48, 20.0),
    )
}


# ---------------------------------------------------------------------------
# Cost model constants (schedule estimates; each cites its receipt)
# ---------------------------------------------------------------------------

# Per-gen one-shot dispatch floor in µs before any work: mailbox + doorbell +
# program-check path. Falls monotonically by generation only because the H15+
# preload path removed per-call setup; not a measured curve.
ANE_DISPATCH_US = {13: 320.0, 14: 260.0, 15: 210.0, 16: 190.0, 17: 150.0, 18: 140.0}

# µs per GiB of layer weights streamed through one ANE engine. The H14 S-row
# receipt (0.0223 ms/row post-residency) sits near the 38 GiB/s implied by
# this constant for small rows; treat it as the residency-amortized figure.
# That receipt is a matvec, so the price tracks weight bytes, not FLOPs:
# attention's score/pv flops carry no matching weights and do not pay here.
ANE_GIB_US = 26.0

# No general compute rate for arbitrary layer kinds. Only shaped projections
# opt into the dense-matmul estimate below.
ANE_GFLOP_US = 0.0

# Projection simulator only. The isolated [256,2048] x [4096,2048]^T row
# in receipts/2026-12-06-m1-ultra-t6002-dual-ane-dvfs measured 6.25 TFLOP/s
# per engine. Use it as a shared proxy, not a calibration of other SoCs.
PROJECTION_US_PER_GFLOP = 1000.0 / 6.25
# Same 64-byte channel alignment as the FP16 grid in ane_qkv_projection.
FP16_COLUMNS = 32

# Second ANE engine: T8152 dual receipts measured 2.31x aggregate on
# interleaved calls and 2.131x/2.139x on wavefront bursts. Mode-2 dispatch
# splits independent programs across engines, so the dispatch floor sees the
# wavefront figure; the busier interleave number stays a bound.
DUAL_ANE_DISPATCH_SPEEDUP = 2.13

# µs of GPU work per GFLOP of layer work at one core, by regime. Narrow NAX
# wins the per-core figure (tight regs, high occupancy); wide is more total
# but each core is slower on register-fat work and the regime constants
# below carry that.
GPU_US_PER_GFLOP_CORE = {
    GpuRegime.STATIC: 295.0,
    GpuRegime.DYNAMIC_CACHE: 256.0,
    GpuRegime.NAX_NARROW: 218.0,
    GpuRegime.NAX_WIDE: 262.0,
}

# STATIC partitioning reaches a hard occupancy cliff: past this many resident
# threads per core the second step costs double. Simplified to a layer-size
# step, since occupancy is a function of live registers, not tokens.
STATIC_STEP_GFLOP = 8.0
STATIC_STEP_PENALTY = 2.0

# DYNAMIC_CACHE: register-heavy (mhc-style) kernels steal L1/TG SRAM; the
# weight stream pays extra per GiB on MoE/KV-shaped layers.
DYNAMIC_REG_TAX_US_PER_GIB = 6.0

# Measured sign-flip (WB #356): the same register-heavy kernel was +2% on
# M6 12c and -2.8% on M5 Max 40c. Encoded as a multiplier on the GPU cost.
REG_HEAVY_NARROW_GAIN = 0.98
REG_HEAVY_WIDE_LOSS = 1.028

# CPU<->GPU handoff bubble per layer crossing: ~290-314 µs before the
# GPU-chained verify path (Q4H_GPU_CHAIN=1) removed it. On a narrow chip that
# bubble is a larger share of the layer (+5.74% c11 / +9.07% tetris on M5 10c
# measured); on wide it is comparatively small. Modelled as a base figure plus
# a narrow-only bonus term.
HANDOFF_US = 300.0
HANDOFF_NARROW_US = 120.0

# Low-power / barrier-bound wide dispatch: the 80c part pinned at 1,620 MHz
# (~64% of the 2.5 GHz class clock) makes dispatch, not compute, the floor.
LP_DISPATCH_US = 200.0
LP_CLOCK_FRACTION = 0.64


class LayerKind(Enum):
    SHEXP = "shexp"          # shared expert / dense matvec: ANE's strength
    ROUTED_MOE = "routed-moe"  # routed expert gather: GPU's strength
    ATTENTION = "attention"
    KV = "kv"                # KV-cache update: register theft hurts on G15/16


# Layer kinds the ANE can run at all; routed MoE and KV stay GPU on every chip
# (the gather is the GPU's strong case, and Mode-2 exists precisely to overlap
# the two).
ANE_CAPABLE = frozenset({LayerKind.SHEXP, LayerKind.ATTENTION})


@dataclass(frozen=True)
class Layer:
    """One layer of the model stack.

    weight_gib is the resident weight working set that must stay wired for the
    ANE path; work_gflops is the compute; reg_heavy marks an mhc-mask-style
    kernel (register-fat — the narrow/wide sign-flip case); chainable marks a
    layer the GPU-chained verify path can fuse past its handoff bubble.
    """

    kind: LayerKind
    name: str
    weight_gib: float
    work_gflops: float
    reg_heavy: bool = False
    chainable: bool = True

    def __post_init__(self):
        # the CLI parses --weight-gib/--gflops as plain floats, and a NaN slips
        # every comparison downstream: nan > wired_gib is False, so the residency
        # gate passes it, and ane <= gpu is False, so route() hands back a GPU
        # Route whose cost is nan without a word. Negative sizes invent negative
        # costs and a backwards crossover table. Both are refuse-by-name.
        for field_name, value in (("weight_gib", self.weight_gib), ("work_gflops", self.work_gflops)):
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value < 0:
                raise ValueError(f"{field_name} must be a finite non-negative number, got {value!r}")


@dataclass(frozen=True)
class Context:
    """Dispatch context that is not a property of the layer itself."""

    gpu_chain: bool = False  # Q4H_GPU_CHAIN=1: handoff bubble removed
    lpm: bool = False        # low-power / pinned-clock run (dispatch-bound)
    overlap_mode2: bool = True  # allow Mode-2 pairs or concurrent projection shards


@dataclass(frozen=True)
class Route:
    backend: str             # "ane" | "gpu"
    cost_us: float
    overlapped: bool         # Mode-2: this leg hides under the other backend
    reason: str
    engine_count: int = 1


class Ineligible(Exception):
    pass


def chip(name_or_soc: str) -> Chip:
    """Look up by marketing name ('M5 Max') or SoC ('t6050'), case-insensitive."""
    key = name_or_soc.strip().lower()
    for c in CHIPS.values():
        if key in (c.soc, c.name.lower()):
            return c
    raise KeyError(f"no chip row for {name_or_soc!r}")


def ane_cost_us(layer: Layer, c: Chip, ctx: Context, *,
                compute_us_per_gflop: float = ANE_GFLOP_US) -> float:
    """µs for one ANE leg, or Ineligible when the layer cannot be resident."""
    if c.ane_gen == 0 or c.ane_engines < 1 or layer.kind not in ANE_CAPABLE:
        raise Ineligible(f"{layer.kind.value} layers do not run on the ANE")
    if layer.weight_gib > c.wired_gib:
        raise Ineligible(
            f"{layer.name} wants {layer.weight_gib:.1f} GiB wired but {c.name} "
            f"keeps only {c.wired_gib:.1f} GiB resident (the M4 13.3 GiB cliff)"
        )
    engines = c.ane_engines
    dispatch = ANE_DISPATCH_US[c.ane_gen]
    if engines == 2:
        # Mode-2: independent programs interleave across both engines; the
        # dispatch floor sees the wavefront-measured scaling.
        dispatch /= DUAL_ANE_DISPATCH_SPEEDUP
    return (dispatch
            + layer.weight_gib * ANE_GIB_US
            + layer.work_gflops * compute_us_per_gflop)


def _gpu_compute_us(layer: Layer, c: Chip, ctx: Context) -> float:
    cores = c.gpu_cores
    per_core = GPU_US_PER_GFLOP_CORE[c.regime]
    compute = layer.work_gflops * per_core / cores
    if c.regime == GpuRegime.STATIC and layer.work_gflops > STATIC_STEP_GFLOP:
        compute += ((layer.work_gflops - STATIC_STEP_GFLOP)
                    * (STATIC_STEP_PENALTY - 1.0) * per_core / cores)
    if c.regime == GpuRegime.DYNAMIC_CACHE and (layer.reg_heavy or layer.kind is LayerKind.KV):
        compute += layer.weight_gib * DYNAMIC_REG_TAX_US_PER_GIB
    if layer.reg_heavy:
        if c.regime == GpuRegime.NAX_NARROW:
            compute *= REG_HEAVY_NARROW_GAIN
        elif c.regime == GpuRegime.NAX_WIDE:
            compute *= REG_HEAVY_WIDE_LOSS
    if ctx.lpm and c.lp_cap:
        # Pinned at ~64% clock (1,620 MHz vs the ~2.5 GHz class): compute
        # stretches, and dispatch/barrier cost becomes the floor.
        compute = max(compute / LP_CLOCK_FRACTION, LP_DISPATCH_US)
    return compute


def _gpu_handoff_us(layer: Layer, c: Chip, ctx: Context) -> float:
    if ctx.gpu_chain and layer.chainable:
        return 0.0
    return HANDOFF_US + (HANDOFF_NARROW_US if c.regime == GpuRegime.NAX_NARROW else 0.0)


def gpu_cost_us(layer: Layer, c: Chip, ctx: Context) -> float:
    """µs for one GPU leg under this regime."""
    return _gpu_compute_us(layer, c, ctx) + _gpu_handoff_us(layer, c, ctx)


def route(layer: Layer, c: Chip, ctx: Context = Context()) -> Route:
    """Price one layer, assuming a MoE partner for Mode-2 ShExp candidates.

    Use plan() to check the actual partner and compare against serial work.
    """
    gpu = gpu_cost_us(layer, c, ctx)
    try:
        ane = ane_cost_us(layer, c, ctx)
    except Ineligible as exc:
        return Route("gpu", gpu, False, str(exc))
    if layer.kind is LayerKind.SHEXP and ctx.overlap_mode2 and c.ane_engines == 2:
        # Mode-2: the shared-expert leg on the ANE pair runs beside the GPU's
        # routed-MoE leg; the plan charges max(pair), not the sum.
        return Route("ane", ane, True,
                     f"dual-ANE Mode-2 overlap: {ane:.0f} µs ShExp leg runs beside the GPU MoE leg",
                     engine_count=2)
    if ane <= gpu:
        return Route("ane", ane, False, f"ANE leg {ane:.0f} µs under GPU {gpu:.0f} µs",
                     engine_count=c.ane_engines)
    return Route("gpu", gpu, False, f"GPU leg {gpu:.0f} µs under ANE {ane:.0f} µs")


def crossover(layer: Layer, a: Chip, b: Chip, ctx: Context = Context()) -> dict:
    """Where the same layer routes on two chips, and whether that flips."""
    ra, rb = route(layer, a, ctx), route(layer, b, ctx)
    return {
        "layer": layer.name,
        a.name: ra.backend,
        b.name: rb.backend,
        "flip": ra.backend != rb.backend,
        "reasons": [ra.reason, rb.reason],
    }


@dataclass(frozen=True)
class PlanRow:
    layer: str
    backend: str
    cost_us: float
    overlapped: bool
    reason: str


def plan(layers: list[Layer], c: Chip, ctx: Context = Context()) -> dict:
    """Route a stack and report the critical path.

    Only a contiguous suffix of eligible ShExp legs immediately before a
    routed MoE can run alongside it. Preserve stack order: all other legs
    are barriers. Compare every such suffix with the serial plan in linear
    time, preferring less overlap on ties.
    """
    rows: list[PlanRow] = []
    serial = replace(ctx, overlap_mode2=False)
    pending: list[tuple[float, PlanRow]] = []
    total = 0.0
    for layer in layers:
        candidate = route(layer, c, ctx)
        if candidate.overlapped:
            # Keep the serial winner in rows until a MoE justifies offload.
            # Save the cost *before* this leg for each possible suffix start.
            pending.append((total, PlanRow(layer.name, candidate.backend, candidate.cost_us,
                                           True, candidate.reason)))
            r = route(layer, c, serial)
        else:
            r = candidate

        total += r.cost_us
        if pending and layer.kind is LayerKind.ROUTED_MOE:
            count = 0
            ane = 0.0
            for n, (prefix, row) in enumerate(reversed(pending), 1):
                ane += row.cost_us  # ShExp legs serialize on the pair
                cost = prefix + max(ane, r.cost_us)
                if cost < total:
                    total, count = cost, n
            if count:
                rows[-count:] = [row for _, row in pending[-count:]]
        if not candidate.overlapped:
            pending.clear()
        rows.append(PlanRow(layer.name, r.backend, r.cost_us, r.overlapped, r.reason))
    return {"chip": c.name, "soc": c.soc, "critical_path_us": total,
            "rows": [vars(row) for row in rows]}


@dataclass(frozen=True)
class Projection:
    """FP16 [batch * prefill, in_dim] @ [in_dim, out_dim] projection."""

    in_dim: int
    out_dim: int
    batch: int = 1
    prefill: int = 1
    kind: LayerKind = LayerKind.SHEXP
    reg_heavy: bool = False

    def __post_init__(self):
        for field in ("in_dim", "out_dim", "batch", "prefill"):
            value = getattr(self, field)
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise ValueError(f"{field} must be a positive integer")

    def layer(self, columns: int) -> Layer:
        # Weights stay resident across rows. Each multiply-add is two FLOPs.
        weights = self.in_dim * columns
        return Layer(self.kind, "projection", 2 * weights / (1 << 30),
                     2 * weights * self.batch * self.prefill / 1e9, self.reg_heavy)


def plan_split(p: Projection, c: Chip, ctx: Context = Context()) -> dict:
    """Minimize simulated wall time for one projection, not a Mode-2 pair.

    Partition N, never K: the engines write disjoint outputs, with no partial
    sums to reduce. Each ANE engine gets equal, 64-byte-aligned column groups.
    Only an all-ANE plan can pad the final group. Charge the GPU handoff once
    outside concurrent work; no handoff for all-ANE or a chained GPU. With
    overlap disabled, compare only the two whole-projection alternatives.
    """
    engines = max(1, c.ane_engines)  # ane_cost_us rejects chips without an ANE
    group = FP16_COLUMNS * engines
    groups = (p.out_dim + group - 1) // group

    def legs(count: int) -> tuple[float, float]:
        ane = gpu = 0.0
        if count:
            try:
                ane = ane_cost_us(p.layer(count * group), c, ctx,
                                  compute_us_per_gflop=PROJECTION_US_PER_GFLOP / engines)
            except Ineligible:
                ane = math.inf
        if count < groups:
            gpu = _gpu_compute_us(p.layer(p.out_dim - count * group), c, ctx)
        return ane, gpu

    handoff = _gpu_handoff_us(p.layer(p.out_dim), c, ctx)

    def cost(count: int) -> float:
        return max(legs(count)) + (handoff if count < groups else 0.0)

    # While the GPU is active its time falls to a possible LP floor, and
    # ANE time rises to infinity past residency. Their max is unimodal:
    # find its first minimum so a flat floor doesn't waste wired weights.
    # Check all-ANE separately because it drops the fixed GPU handoff.
    lo, hi = 0, groups - 1
    if ctx.overlap_mode2:
        while lo < hi:
            mid = (lo + hi) // 2
            if cost(mid) <= cost(mid + 1):
                hi = mid
            else:
                lo = mid + 1

    # Prefer a single device on a tie.
    best = min((0, groups, lo), key=cost)
    ane, gpu = legs(best)
    ane_cols = min(best * group, p.out_dim)
    ane_only = cost(groups)
    return {
        "chip": c.name, "soc": c.soc,
        "backend": "gpu" if not best else "ane" if best == groups else "split",
        "ane_cols": ane_cols, "gpu_cols": p.out_dim - ane_cols,
        "ane_us": ane, "gpu_compute_us": gpu,
        "handoff_us": handoff if best < groups else 0.0,
        "cost_us": cost(best), "gpu_only_us": cost(0),
        "ane_only_us": ane_only if math.isfinite(ane_only) else None,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--chip", default="t8152", help="marketing name or SoC (default t8152)")
    ap.add_argument("--kind", default="shexp", choices=[k.value for k in LayerKind])
    ap.add_argument("--weight-gib", type=float, help="whole-layer weights (default 2 GiB)")
    ap.add_argument("--gflops", type=float, help="whole-layer work (default 4 GFLOP)")
    ap.add_argument("--projection", nargs=2, type=int, metavar=("IN", "OUT"),
                    help="simulate an FP16 output-column split instead of a whole-layer route")
    ap.add_argument("--batch", type=int, help="batch size for --projection (default 1)")
    ap.add_argument("--prefill", type=int, help="tokens per sequence for --projection (default 1)")
    ap.add_argument("--reg-heavy", action="store_true")
    ap.add_argument("--lpm", action="store_true")
    ap.add_argument("--gpu-chain", action="store_true")
    ap.add_argument("--no-overlap", action="store_true")
    ap.add_argument("--table", action="store_true",
                    help="route this layer on every chip row and print the crossover table")
    args = ap.parse_args()
    ctx = Context(gpu_chain=args.gpu_chain, lpm=args.lpm,
                  overlap_mode2=not args.no_overlap)
    try:
        chips = list(CHIPS.values()) if args.table else [chip(args.chip)]
        if args.projection:
            if args.weight_gib is not None or args.gflops is not None:
                ap.error("--projection derives --weight-gib and --gflops; do not specify both")
            p = Projection(*args.projection,
                           batch=1 if args.batch is None else args.batch,
                           prefill=1 if args.prefill is None else args.prefill,
                           kind=LayerKind(args.kind), reg_heavy=args.reg_heavy)
            rows = [plan_split(p, c, ctx) for c in chips]
        else:
            if args.batch is not None or args.prefill is not None:
                ap.error("--batch and --prefill require --projection IN OUT")
            layer = Layer(LayerKind(args.kind), "layer",
                          2.0 if args.weight_gib is None else args.weight_gib,
                          4.0 if args.gflops is None else args.gflops, args.reg_heavy)
            rows = [vars(route(layer, c, ctx)) | ({"chip": c.name} if args.table else {})
                    for c in chips]
    except (ValueError, KeyError) as exc:
        ap.error(str(exc))
    print(json.dumps(rows if args.table else rows[0], indent=2))


if __name__ == "__main__":
    main()
