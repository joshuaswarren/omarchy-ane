"""Phase-aware dispatch on top of ane_gpu_crossover's chip and layer model.

The M5 Air measurements cover 2K, 4K and 8K prompts. Longer prompts and
narrow M6 are policy transfers, not additional measurements. The crossover
model's matvec estimates are not evidence that joint prefill wins on Max.
https://artus.ai/2026/12/27/m5-air-neural-engine.html
"""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

if __package__:
    from . import ane_gpu_crossover as model
else:
    import ane_gpu_crossover as model

MIN_JOINT_TOKENS = 2048


@dataclass(frozen=True)
class PrefillTiming:
    """Paired whole-prompt timings for the current model and configuration."""

    soc: str
    tokens: int
    gpu_us: float
    joint_us: float

    def wins(self, chip: model.Chip, tokens: int) -> bool:
        return (self.soc == chip.soc and type(self.tokens) is int and self.tokens == tokens
                and all(type(t) in (int, float) for t in (self.joint_us, self.gpu_us))
                and 0 < self.joint_us < self.gpu_us < math.inf)


@dataclass(frozen=True)
class Stage:
    """A GPU leg and, optionally, an independent projection ready to run beside it.

    For causal prefill, supply only the next chunk's input projection here,
    never its attention tail or cache update. Unpaired work stays on GPU.
    """

    gpu: model.Layer
    projection: model.Layer | None = None


@dataclass(frozen=True)
class PhaseRouter:
    chip: model.Chip
    phase: str
    prompt_tokens: int = 0  # uncached tokens, not KV depth or per-tile length
    timing: PrefillTiming | None = None
    context: model.Context = field(default_factory=model.Context)

    def __post_init__(self):
        if self.phase not in ("prefill", "decode"):
            raise ValueError("phase must be prefill or decode")
        if type(self.prompt_tokens) is not int or self.prompt_tokens < 0:
            raise ValueError("prompt_tokens must be a non-negative integer")

    def route(self, stage: Stage) -> model.Route:
        """Route a stage, including both legs in its critical-path estimate."""
        c, ctx, projection = self.chip, self.context, stage.projection
        gpu = model.gpu_cost_us(stage.gpu, c, ctx)

        def gpu_only(reason: str) -> model.Route:
            cost = gpu + (model.gpu_cost_us(projection, c, ctx) if projection else 0.0)
            return model.Route("gpu", cost, False, reason)

        if self.phase == "decode":
            return gpu_only("decode: drain ANE and keep it idle")
        if projection is None or not ctx.overlap_mode2:
            return gpu_only("no independent projection or overlap disabled")
        if stage.gpu.kind not in (model.LayerKind.ROUTED_MOE, model.LayerKind.ATTENTION):
            return gpu_only("only GPU attention tails and MoE can hide projections")
        if self.prompt_tokens < MIN_JOINT_TOKENS:
            return gpu_only("short prompt")
        if c.regime == model.GpuRegime.NAX_WIDE:
            if self.timing is None or not self.timing.wins(c, self.prompt_tokens):
                return gpu_only("wide prefill: no matched win over GPU-only")
        elif c.regime != model.GpuRegime.NAX_NARROW or not 10 <= c.gpu_cores <= 12:
            return gpu_only("outside the narrow NAX envelope")
        if c.ane_engines < 1:
            return gpu_only("no ANE")
        try:
            ane = model.ane_cost_us(projection, c, ctx)
        except model.Ineligible as exc:
            return gpu_only(str(exc))
        return model.Route("ane+gpu", max(ane, gpu), True,
                           "prefill: ANE projection beside GPU work", c.ane_engines)

    def dispatch(self, stages: Iterable[Stage], *, submit_ane: Callable[[model.Layer], None],
                 run_gpu: Callable[[model.Layer], None], drain_ane: Callable[[], None]) -> None:
        """Dispatch on an exclusively owned queue. GPU and drain block or raise.

        ANE submission is asynchronous. Drain even on a failed pair and
        fence prior work before the first decode read. Never enqueue decode
        work on the ANE, including on dual-engine chips.
        """
        if self.phase == "decode":
            drain_ane()
        for stage in stages:
            route = self.route(stage)
            if route.overlapped and stage.projection is not None:
                try:
                    submit_ane(stage.projection)
                    run_gpu(stage.gpu)
                finally:
                    drain_ane()
            else:
                if stage.projection is not None:
                    run_gpu(stage.projection)
                run_gpu(stage.gpu)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chip", required=True, help="chip name or SoC from ane_gpu_crossover")
    parser.add_argument("--phase", required=True, choices=["prefill", "decode"])
    parser.add_argument("--prompt-tokens", type=int, default=0)
    parser.add_argument("--prefill-us", type=float, nargs=2, metavar=("GPU", "JOINT"),
                        help="matched timings for this chip and uncached prompt length")
    parser.add_argument("--weight-gib", type=float, default=2.0, help="projection working set")
    args = parser.parse_args()
    try:
        chip = model.chip(args.chip)
        timing = (PrefillTiming(chip.soc, args.prompt_tokens, *args.prefill_us)
                  if args.prefill_us else None)
        router = PhaseRouter(chip, args.phase, args.prompt_tokens, timing)
        stage = Stage(model.Layer(model.LayerKind.ROUTED_MOE, "moe", 2.0, 8.0),
                      model.Layer(model.LayerKind.ATTENTION, "qkv", args.weight_gib, 4.0))
    except (KeyError, ValueError) as exc:
        parser.error(str(exc))
    route = router.route(stage)
    print(json.dumps({"chip": chip.name, "phase": router.phase, "backend": route.backend,
                      "overlapped": route.overlapped, "reason": route.reason}, indent=2))


if __name__ == "__main__":
    main()
