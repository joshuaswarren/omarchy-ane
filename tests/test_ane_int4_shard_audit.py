"""Core ML plan/MIL adapters exercised without macOS, weights or hardware."""

import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import ane_int4_shard_audit as audit


class FakeCompiledMLModel:
    built = []

    def __init__(self, path, *, compute_units):
        self.path = Path(path)
        self.compute_units = compute_units
        FakeCompiledMLModel.built.append(self)


@pytest.fixture(autouse=True)
def _reset_fake_models():
    FakeCompiledMLModel.built = []
    yield
    FakeCompiledMLModel.built = []


def _install_coreml_bridge(monkeypatch, plan_factory, *, cpu_and_ne=None):
    """Fake the Core ML bridge, recording every compile/plan/model construction."""
    cpu_and_ne = cpu_and_ne or object()
    events = []

    def compile_model(path, *, destination_path):
        events.append(("compile", Path(path), Path(destination_path)))
        Path(destination_path).mkdir(parents=True)
        return destination_path

    def load_from_path(path, *, compute_units):
        assert compute_units is cpu_and_ne
        events.append(("plan", Path(path), None))
        return plan_factory()

    models = ModuleType("coremltools.models")
    vars(models).update({"CompiledMLModel": FakeCompiledMLModel})
    for module, attrs in {
        "coremltools": {"ComputeUnit": NS(CPU_AND_NE=cpu_and_ne)},
        "coremltools.models": vars(models),
        "coremltools.models.utils": {"compile_model": compile_model},
        "coremltools.models.compute_plan": {"MLComputePlan": NS(load_from_path=load_from_path)},
    }.items():
        fake = ModuleType(module)
        vars(fake).update(attrs)
        monkeypatch.setitem(sys.modules, module, fake)
    monkeypatch.setattr(audit, "sys", NS(platform="darwin"))
    return events, cpu_and_ne



INT4, UINT4, INT8, FP16 = 25, 35, 21, 10
FOUR_BIT = {INT4: "INT4", UINT4: "UINT4"}


def _tensor(dtype):
    return NS(tensorType=NS(dataType=dtype), HasField=lambda name: name == "tensorType")


def _value(name, dtype=FP16):
    return NS(name=name, type=_tensor(dtype))


def _arg(*, name=None, dtype=None):
    binding = NS(name=name, value=NS(type=_tensor(dtype)), WhichOneof=lambda _: "name" if name else "value")
    return NS(arguments=[binding])


def _milop(kind, out, *, dtype=FP16, blocks=(), **inputs):
    return NS(type=kind, inputs=inputs, outputs=[_value(out, dtype)], blocks=blocks)


def _block(*ops, inputs=()):
    return NS(operations=ops, inputs=inputs)


def _program(*ops, inactive=()):
    fn = NS(opset="CoreML8", inputs=(), block_specializations={"CoreML8": _block(*ops), "old": _block(*inactive)})
    return NS(functions={"decode": fn})


def _conv(weight="weight", activation="activation"):
    return _milop("ios18.conv", "projection", x=_arg(name=activation), weight=_arg(name=weight))


@pytest.mark.parametrize("dtype,name", [(INT4, "INT4"), (UINT4, "UINT4")])
def test_static_mil_flags_typed_blockwise_conv_weight(dtype, name):
    prog = _program(_milop(audit.BLOCKWISE, "weight", data=_arg(dtype=dtype)), _conv())
    assert audit.static_risks(prog, FOUR_BIT) == [
        f"decode/1:conv(projection): weight weight from decode/0:{audit.BLOCKWISE}(weight) ({name})"
    ]


def test_static_mil_follows_named_data_and_weight_layout_across_nested_scope():
    decode = _milop(audit.BLOCKWISE, "dense", data=_arg(name="packed"))
    unpacked = _milop("transpose", "transposed", x=_arg(name="dense"))
    # The second branch shadows the captured name: its conv is not affected.
    cond = _milop("cond", "result", blocks=(
        _block(_conv("transposed")), _block(_conv("transposed"), inputs=[_value("transposed")]),
    ))
    prog = _program(_milop("const", "packed", dtype=UINT4), decode, unpacked, cond)
    assert audit.static_risks(prog, FOUR_BIT) == [
        f"decode/3:cond(result)/block[0]/0:conv(projection): weight transposed from decode/1:{audit.BLOCKWISE}(dense) (UINT4)"
    ]


@pytest.mark.parametrize("kind,dtype", [(audit.BLOCKWISE, INT8), ("constexpr_lut_to_dense", UINT4)])
def test_static_mil_does_not_confuse_int8_or_palettization_with_int4(kind, dtype):
    prog = _program(_milop(kind, "weight", data=_arg(dtype=dtype)), _conv())
    assert audit.static_risks(prog, FOUR_BIT) == []


def test_static_mil_ignores_activation_and_inactive_specialization():
    decode = _milop(audit.BLOCKWISE, "nibble", data=_arg(dtype=INT4))
    prog = _program(decode, _conv(activation="nibble"), inactive=(decode, _conv("nibble")))
    assert audit.static_risks(prog, FOUR_BIT) == []


class MLCPUComputeDevice:
    pass


class MLNeuralEngineComputeDevice:
    pass


class MLGPUComputeDevice:
    pass


CPU, ANE, GPU = MLCPUComputeDevice(), MLNeuralEngineComputeDevice(), MLGPUComputeDevice()


def _planop(kind, name, preferred=None, *, blocks=()):
    usage = NS(preferred_compute_device=preferred, supported_compute_devices=[CPU, ANE]) if preferred else None
    return NS(operator_name=kind, outputs=[_value(name)], blocks=blocks, usage=usage)


class Plan:
    def __init__(self, **functions):
        self.model_structure = NS(program=NS(functions={name: NS(block=_block(*ops)) for name, ops in functions.items()}))
        self.queried = []

    def get_compute_device_usage_for_mlprogram_operation(self, op):
        self.queried.append(op.outputs[0].name)
        return op.usage


def test_plan_finds_mixed_fallback_across_functions_and_nested_blocks():
    plan = Plan(encode=[_planop("conv", "early", ANE)], decode=[
        _planop("relu", "activation", CPU),
        _planop("cond", "result", blocks=[_block(_planop("ios18.conv", "late", CPU))]),
    ])
    assert audit.projection_placements(plan) == [
        audit.Placement("decode/1:cond(result)/block[0]/0:conv(late)", "CPU", ("ANE", "CPU")),
        audit.Placement("encode/0:conv(early)", "ANE", ("ANE", "CPU")),
    ]
    assert plan.queried == ["late", "early"]  # Unrelated CPU work does not fail this gate.


@pytest.mark.parametrize("device,exit_code,message", [
    (ANE, 0, "PASS: all 1 conv(s) prefer ANE"),
    (CPU, 1, "preferred=CPU; supported=ANE,CPU"),
    (GPU, 1, "preferred=GPU; supported=ANE,CPU"),
    (None, 2, "no known preferred device"),
    (object(), 2, "no known preferred device"),
])
def test_cli_gates_on_preferred_device(tmp_path, monkeypatch, capsys, device, exit_code, message):
    shard = tmp_path / "projection.mlmodelc"
    shard.mkdir()
    plan = Plan(decode=[_planop("ios18.conv", "projection", device)])
    monkeypatch.setattr(audit, "inspect_compute_plan", lambda _: audit.projection_placements(plan))
    assert audit.main([str(shard)]) == exit_code
    out = capsys.readouterr().out
    assert message in out
    if exit_code == 1:
        assert "REFUSED" in out and "INT8 per-tensor" in out
    if exit_code:
        assert "PASS" not in out


@pytest.mark.parametrize("program,message", [(None, "not an ML Program"),
                                              (Plan(decode=[_planop("relu", "activation", CPU)]).model_structure.program,
                                               "no conv ops")])
def test_cli_cannot_vacuously_clear_missing_placement(tmp_path, monkeypatch, capsys, program, message):
    shard = tmp_path / "missing.mlmodelc"
    shard.mkdir()
    plan = NS(model_structure=NS(program=program))
    monkeypatch.setattr(audit, "inspect_compute_plan", lambda _: audit.projection_placements(plan))
    assert audit.main([str(shard)]) == 2
    assert message in capsys.readouterr().err


def test_static_only_refuses_risk_but_a_current_ane_plan_can_clear_it(tmp_path, monkeypatch, capsys):
    shard = tmp_path / "linear.mlpackage"
    shard.mkdir()
    monkeypatch.setattr(audit, "inspect_package", lambda _: ["decode: INT4 weight"])
    consulted = []

    def placement(path):
        consulted.append(path)
        return [audit.Placement("decode/0:conv(projection)", "ANE", ("ANE", "CPU"))]

    monkeypatch.setattr(audit, "inspect_compute_plan", placement)
    assert audit.main(["--static-only", str(shard)]) == 1
    assert consulted == []
    assert "MIL RISK" in capsys.readouterr().out
    assert audit.main([str(shard)]) == 0
    assert consulted == [shard]
    assert "compute plan, not a runtime trace" in capsys.readouterr().out


def test_no_static_match_does_not_bypass_placement_gate(tmp_path, monkeypatch, capsys):
    shard = tmp_path / "not-blockwise.mlpackage"
    shard.mkdir()
    monkeypatch.setattr(audit, "inspect_package", lambda _: [])
    monkeypatch.setattr(audit, "inspect_compute_plan", lambda _: [
        audit.Placement("decode/0:conv(projection)", "CPU", ("ANE", "CPU"))
    ])
    assert audit.main(["--static-only", str(shard)]) == 0
    assert "placement NOT checked" in capsys.readouterr().out
    assert audit.main([str(shard)]) == 1
    assert "REFUSED" in capsys.readouterr().out


def test_multiple_shards_refuse_if_one_falls_back(tmp_path, monkeypatch, capsys):
    shards = [tmp_path / name for name in ("bad.mlmodelc", "good.mlmodelc")]
    for shard in shards:
        shard.mkdir()
    monkeypatch.setattr(audit, "inspect_compute_plan", lambda path: [
        audit.Placement("main/0:conv(projection)", "CPU" if path == shards[0] else "ANE", ("ANE", "CPU"))
    ])
    assert audit.main([*map(str, shards)]) == 1
    out = capsys.readouterr().out
    assert f"{shards[0]}: REFUSED" in out
    assert f"{shards[1]}: PASS" in out


@pytest.mark.parametrize("suffix", [".mlmodelc", ".mlpackage"])
def test_coreml_bridge_requests_cpu_and_ne_and_cleans_temporary_compile(tmp_path, monkeypatch, suffix):
    artifact = tmp_path / f"shard{suffix}"
    artifact.mkdir()
    calls = []
    cpu_and_ne = object()

    def compile_model(path, *, destination_path):
        assert Path(path) == artifact
        Path(destination_path).mkdir()
        calls.append(("compile", Path(destination_path)))
        return destination_path

    def load_from_path(path, *, compute_units):
        assert Path(path).is_dir() and compute_units is cpu_and_ne
        calls.append(("plan", Path(path)))
        return Plan(main=[_planop("conv", "projection", ANE)])

    for module, attrs in {
        "coremltools": {"ComputeUnit": NS(CPU_AND_NE=cpu_and_ne)},
        "coremltools.models": {},
        "coremltools.models.utils": {"compile_model": compile_model},
        "coremltools.models.compute_plan": {"MLComputePlan": NS(load_from_path=load_from_path)},
    }.items():
        fake = ModuleType(module)
        vars(fake).update(attrs)
        monkeypatch.setitem(sys.modules, module, fake)
    monkeypatch.setattr(audit, "sys", NS(platform="darwin"))
    assert audit.inspect_compute_plan(artifact)[0].preferred == "ANE"
    if suffix == ".mlpackage":
        assert [call for call, _ in calls] == ["compile", "plan"]
        assert calls[0][1] == calls[1][1] and not calls[1][1].parent.exists()
    else:
        assert calls == [("plan", artifact)]
def test_loader_fails_closed_without_constructing_any_model(tmp_path, monkeypatch, capsys):
    shard = tmp_path / "fallback.mlpackage"
    shard.mkdir()
    plan = Plan(main=[_planop("conv", "projection", CPU)])
    events, _ = _install_coreml_bridge(monkeypatch, lambda: plan)
    with pytest.raises(audit.ShardLoadError, match="placement gate did not pass"):
        with audit.load_ane_shards([shard]):
            pass
    assert not FakeCompiledMLModel.built  # never constructed under a failing gate
    assert "REFUSED" in capsys.readouterr().out
    assert [call for call, _, _ in events] == ["compile", "plan"]


def test_loader_fails_closed_on_bridge_error_without_retry(tmp_path, monkeypatch):
    shard = tmp_path / "bridge.mlpackage"
    shard.mkdir()
    attempts = []

    def plan_factory():
        attempts.append(1)
        raise RuntimeError("compute plan unavailable")

    events, _ = _install_coreml_bridge(monkeypatch, plan_factory)
    with pytest.raises(RuntimeError):  # bridge failures are not masked or retried
        with audit.load_ane_shards([shard]):
            pass
    assert not FakeCompiledMLModel.built
    assert len(attempts) == 1  # one attempt, no retry


def test_loader_fails_closed_on_unknown_preferred_device(tmp_path, monkeypatch, capsys):
    shard = tmp_path / "unknown.mlmodelc"
    shard.mkdir()
    plan = Plan(main=[_planop("conv", "projection", None)])
    events, _ = _install_coreml_bridge(monkeypatch, lambda: plan)
    with pytest.raises(audit.ShardLoadError):
        with audit.load_ane_shards([shard]):
            pass
    assert not FakeCompiledMLModel.built
    assert events == [("plan", shard, None)]  # no compile of an already-compiled artifact
    assert "UNVERIFIED" in capsys.readouterr().out


@pytest.mark.parametrize("device", [CPU, None])
def test_loader_never_opens_partial_and_cleans_temp_on_failure(tmp_path, monkeypatch, device):
    shard = tmp_path / "partial.mlpackage"
    shard.mkdir()
    plan = Plan(main=[_planop("conv", "projection", device)])
    events, _ = _install_coreml_bridge(monkeypatch, lambda: plan)
    context = audit.load_ane_shards([shard])
    with pytest.raises(audit.ShardLoadError):
        context.__enter__()  # compilation, plan and gate all happen before any model opens
    assert not FakeCompiledMLModel.built
    assert not events[0][2].parent.exists()  # temp compiled package removed on failure


def test_loader_yields_all_models_after_every_plan_passes(tmp_path, monkeypatch, capsys):
    shards = [tmp_path / "first.mlpackage", tmp_path / "second.mlpackage"]
    for shard in shards:
        shard.mkdir()
    first = Plan(main=[_planop("conv", "early", ANE), _planop("conv", "late", ANE)])
    second = Plan(main=[_planop("conv", "only", ANE)])
    plans = [first, second, first]
    events, cpu_and_ne = _install_coreml_bridge(monkeypatch, lambda: plans.pop(0))
    with audit.load_ane_shards([*shards, shards[0]]) as models:
        assert len(models) == 3  # third entry reuses the first compiled artifact
        assert all(isinstance(model, FakeCompiledMLModel) for model in models)
        assert all(model.path.parent.parent.exists() for model in models)  # temp dirs alive through yield
    compiles = [event for event in events if event[0] == "compile"]
    plan_events = [event for event in events if event[0] == "plan"]
    assert len(compiles) == 2  # each source compiled exactly once
    assert len(plan_events) == 3
    assert [event[1] for event in plan_events] == [compiles[0][2], compiles[1][2], compiles[0][2]]
    assert all(model.path == plan_events[0][1] for model in (models[0], models[2]))
    assert models[1].path == plan_events[1][1]
    assert all(model.compute_units is cpu_and_ne for model in FakeCompiledMLModel.built)
    assert "PASS: all 2 conv(s) prefer ANE" in capsys.readouterr().out
