"""A truncated anec output is a named parity failure, not a broadcast crash.

verify_mlp_parity strides each fp16 surface (`out[::STRIDE]`) and diffs the
lanes against the fp64 oracle. A short output — a killed exec, a half-written
chain.out — used to reach `np.abs(got - ref)` with mismatched shapes and die
on a bare "operands could not be broadcast" ValueError instead of landing in
PARITY-FAIL. The stage loop and the end-to-end chain check now name a
wrong-lane-count run like they already name a non-finite one.
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "qwen4"))
import verify_mlp_parity as vmp  # noqa: E402


def _weights(tmp_path):
    wdir = tmp_path / "w"
    wdir.mkdir()
    np.save(wdir / "x.npy", np.zeros(2048, dtype="<f2"))
    np.save(wdir / "gate.npy", np.zeros((512, 2048), dtype="<f2"))
    np.save(wdir / "up.npy", np.zeros((512, 2048), dtype="<f2"))
    np.save(wdir / "down.npy", np.zeros((2048, 512), dtype="<f2"))
    return wdir


def test_short_stage_output_is_a_named_failure(tmp_path, monkeypatch, capsys):
    wdir = _weights(tmp_path)
    # ane-run returns a 5-element surface for every stage: every anec's
    # verdict must be a named -shape failure, not a broadcast crash.
    monkeypatch.setattr(vmp, "run", lambda *a, **k: np.zeros(5 * vmp.STRIDE, "<f2").tobytes())
    monkeypatch.setattr(sys, "argv", ["vmp", str(tmp_path), str(wdir), "ane-run"])
    with pytest.raises(SystemExit) as done:
        vmp.main()
    assert done.value.code == 1
    out = capsys.readouterr().out
    assert "PARITY-FAIL" in out and "-shape" in out
    assert "broadcast" not in out


def test_short_chain_output_is_a_named_failure(tmp_path, monkeypatch, capsys):
    wdir = _weights(tmp_path)
    # Full-size stage surfaces keep the stage loop clean so the chain check
    # is what the test pins.
    monkeypatch.setattr(vmp, "run",
                        lambda *a, **k: np.zeros(512 * vmp.STRIDE, "<f2").tobytes())

    def chain_run(cmd, **kw):
        out = Path(cmd[cmd.index("--save-out") + 1])
        out.write_bytes(np.zeros(64 * vmp.STRIDE, "<f2").tobytes())
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(vmp.subprocess, "run", chain_run)
    monkeypatch.setattr(sys, "argv",
                        ["vmp", str(tmp_path), str(wdir), "ane-run", "sml.py", "bin"])
    with pytest.raises(SystemExit) as done:
        vmp.main()
    assert done.value.code == 1
    out = capsys.readouterr().out
    assert "chain-shape" in out and "broadcast" not in out


def test_full_size_surfaces_still_pass(tmp_path, monkeypatch, capsys):
    wdir = _weights(tmp_path)
    monkeypatch.setattr(vmp, "run",
                        lambda *a, **k: np.zeros(512 * vmp.STRIDE, "<f2").tobytes())
    monkeypatch.setattr(sys, "argv", ["vmp", str(tmp_path), str(wdir), "ane-run"])
    vmp.main()
    assert "PARITY-OK" in capsys.readouterr().out
