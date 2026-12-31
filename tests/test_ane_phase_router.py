"""Host-only phase decisions and queue ordering; no model or device needed."""

import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import ane_gpu_crossover as model
import ane_phase_router as phases

QKV = model.Layer(model.LayerKind.ATTENTION, "next-qkv", 2.0, 4.0)
MOE = model.Layer(model.LayerKind.ROUTED_MOE, "moe", 2.0, 8.0)
KV = model.Layer(model.LayerKind.KV, "kv", 0.5, 1.0)
PAIR = phases.Stage(MOE, QKV)


@pytest.mark.parametrize("soc", ["t8142", "t8152"])
@pytest.mark.parametrize("tokens", [0, 1, 2047, 2048, 4096, 8192, 32768])
def test_narrow_prompt_boundary(soc, tokens):
    c = model.chip(soc)
    ctx = model.Context(gpu_chain=True)
    r = phases.PhaseRouter(c, "prefill", tokens, context=ctx).route(PAIR)
    gpu = model.gpu_cost_us(MOE, c, ctx)
    if tokens >= 2048:
        assert r.backend == "ane+gpu" and r.overlapped
        assert r.engine_count == c.ane_engines
        assert r.cost_us == pytest.approx(max(gpu, model.ane_cost_us(QKV, c, ctx)))
    else:
        assert r.backend == "gpu" and not r.overlapped
        assert r.cost_us == pytest.approx(gpu + model.gpu_cost_us(QKV, c, ctx))


@pytest.mark.parametrize("timing", [
    None, ("t8142", 4096, 10, 9), ("t6050", 2048, 10, 9),
    ("t6050", 4096, 10, 10), ("t6050", 4096, 10, 11),
    ("t6050", 4096, 10, 0), ("t6050", 4096, 10, -1),
    ("t6050", 4096, float("inf"), 9), ("t6050", 4096, 10, float("nan")),
    ("t6050", 4096, 10, True),
])
def test_wide_needs_a_valid_matched_win(timing):
    sample = phases.PrefillTiming(*timing) if timing else None
    for soc in ("t6050", "t6051"):
        r = phases.PhaseRouter(model.chip(soc), "prefill", 4096, sample).route(PAIR)
        assert r.backend == "gpu" and not r.overlapped


def test_wide_win_does_not_override_prompt_floor_or_wired_budget():
    c = model.chip("M5 Max")
    for n in (2047, 2048, 8192):
        router = phases.PhaseRouter(c, "prefill", n, phases.PrefillTiming(c.soc, n, 100, 99))
        assert router.route(PAIR).overlapped is (n >= 2048)
        assert router.route(phases.Stage(MOE, replace(QKV, weight_gib=37))).backend == "gpu"


def test_no_accidental_overlap_or_bypass_of_crossover_guards():
    c = model.chip("M6")
    router = phases.PhaseRouter(c, "prefill", 4096)
    for stage in (phases.Stage(QKV), phases.Stage(KV, QKV), phases.Stage(MOE, KV),
                  phases.Stage(MOE, MOE)):
        assert router.route(stage).backend == "gpu"
    for chip in (model.chip("M4"), replace(c, gpu_cores=14), replace(c, ane_engines=0)):
        assert replace(router, chip=chip).route(PAIR).backend == "gpu"
    assert replace(router, context=model.Context(overlap_mode2=False)).route(PAIR).backend == "gpu"


def test_decode_never_considers_ane_even_on_dual_engine_or_with_winning_timing(monkeypatch):
    monkeypatch.setattr(model, "ane_cost_us", lambda *_: pytest.fail("priced ANE during decode"))
    for c in model.CHIPS.values():
        router = phases.PhaseRouter(c, "decode", 8192, phases.PrefillTiming(c.soc, 8192, 100, 1))
        for kind in model.LayerKind:
            r = router.route(phases.Stage(MOE, replace(QKV, kind=kind)))
            assert r.backend == "gpu" and not r.overlapped


def test_dispatch_fences_prefill_pair_then_drains_before_first_decode_read():
    events = []
    ops = {"submit_ane": lambda leg: events.append("ane:" + leg.name),
           "run_gpu": lambda leg: events.append("gpu:" + leg.name),
           "drain_ane": lambda: events.append("drain")}
    router = phases.PhaseRouter(model.chip("M6"), "prefill", 4096)
    router.dispatch([PAIR, phases.Stage(KV)], **ops)
    replace(router, phase="decode").dispatch([PAIR, phases.Stage(KV)], **ops)
    assert events == ["ane:next-qkv", "gpu:moe", "drain", "gpu:kv",
                      "drain", "gpu:next-qkv", "gpu:moe", "gpu:kv"]


def test_failed_fence_stops_decode():
    def fail():
        raise RuntimeError("fence failed")

    with pytest.raises(RuntimeError, match="fence failed"):
        phases.PhaseRouter(model.chip("M5"), "decode").dispatch(
            [PAIR], submit_ane=pytest.fail, run_gpu=pytest.fail, drain_ane=fail)


def test_prefill_error_still_drains():
    events = []

    def fail(leg):
        raise RuntimeError(leg.name)

    with pytest.raises(RuntimeError, match="moe"):
        phases.PhaseRouter(model.chip("M5"), "prefill", 2048).dispatch(
            [PAIR], submit_ane=lambda leg: events.append(leg.name), run_gpu=fail,
            drain_ane=lambda: events.append("drain"))
    assert events == ["next-qkv", "drain"]


@pytest.mark.parametrize(("phase", "tokens"), [("decdoe", 8192), ("prefill", -1),
                                                ("prefill", True), ("prefill", 2048.0)])
def test_invalid_inputs(phase, tokens):
    with pytest.raises(ValueError):
        phases.PhaseRouter(model.chip("M5"), phase, tokens)


def test_cli_wide_crossover(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["router", "--chip", "M5 Max", "--phase", "prefill",
                                     "--prompt-tokens", "4096", "--prefill-us", "200", "180"])
    phases.main()
    assert json.loads(capsys.readouterr().out)["backend"] == "ane+gpu"
