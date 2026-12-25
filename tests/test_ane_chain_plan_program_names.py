"""Offline checks for lossless program names in the ANCP wire image."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import ane_chain_plan as planner  # noqa: E402

PACK = ROOT / "tests" / "fixtures" / "h18-relu" / "pack-plain.anep"


def spec_for(name):
    return {
        "programs": {name: {"file": str(PACK)}},
        "data": {"x": {"hex": "0000"}},
        "steps": [{"program": name, "inputs": {"5": "x"}, "outputs": {"4": "y"}}],
        "emit": {"y": "y.bin"},
    }


@pytest.mark.parametrize("name", ["relu", "0123456789abcde", "0123456789abcé"])
def test_program_name_written_without_loss(name):
    plan, image = planner.build_plan(spec_for(name))
    assert plan["programs"][0]["name"] == name
    start = planner.PROG_OFF + 8
    assert image[start:start + 16] == name.encode("utf-8").ljust(16, b"\0")


@pytest.mark.parametrize("name", ["0123456789abcdef", "0123456789abcdé"])
def test_refuse_names_over_wire_byte_limit(name):
    with pytest.raises(planner.PlanError, match="program name.*15 UTF-8 bytes"):
        planner.build_plan(spec_for(name))


@pytest.mark.parametrize("name", ["", "relu\0stage"])
def test_refuse_names_that_do_not_round_trip_as_c_strings(name):
    with pytest.raises(planner.PlanError, match="program name.*empty or contain NUL"):
        planner.build_plan(spec_for(name))


def test_cli_does_not_emit_a_plan_with_a_shortened_program_name(tmp_path, capsys, monkeypatch):
    name = "0123456789abcdef"
    spec = tmp_path / "chain.json"
    spec.write_text(json.dumps(spec_for(name)), encoding="utf-8")
    image = tmp_path / "chain.bin"
    summary = tmp_path / "summary.json"
    monkeypatch.setattr(sys, "argv", ["ane_chain_plan.py", str(spec),
                                      "-o", str(image), "--json", str(summary)])

    assert planner.main() == 2
    out = capsys.readouterr()
    assert out.out == ""
    assert name in out.err and "15 UTF-8 bytes" in out.err
    assert not image.exists()
    assert not summary.exists()
