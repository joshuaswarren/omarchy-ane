"""A VQ3 parity verdict requires exactly one value per reference lane."""

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import vq3_ane_verify as verifier


@pytest.mark.parametrize("got", [np.array(3.0), np.array([3.0]), np.full((3, 1), 3.0)])
def test_output_shape_cannot_broadcast_over_reference_lanes(got):
    with pytest.raises(ValueError, match="ANE output shape"):
        verifier.compare(got, np.array([1.0, 2.0]), np.ones((3, 2)))


@pytest.mark.parametrize("x", [np.array([3.0]), np.array([[1.0, 2.0]])])
def test_activation_must_match_the_weight_rows_without_broadcasting(x):
    with pytest.raises(ValueError, match="activation shape"):
        verifier.compare(np.full(3, 3.0), x, np.ones((3, 2)))


@pytest.mark.parametrize("w", [np.ones(2), np.zeros((3, 0))])
def test_oracle_needs_a_nonempty_weight_matrix(w):
    with pytest.raises(ValueError, match="weight matrix"):
        verifier.compare(np.zeros(3), np.zeros(w.shape[-1]), w)


def test_a_zero_lane_surface_is_refused_by_name_not_generic_shape():
    # (0, 2) is nonempty-and-2-D shaped but carries no lanes: the specific
    # laneless refusal fires ahead of the generic weight-matrix message.
    with pytest.raises(ValueError, match="no lanes"):
        verifier.compare(np.zeros(0), np.zeros(0), np.zeros((0, 2)))


def test_valid_shapes_still_measure_parity_and_mismatches():
    x = np.array([1.0, 2.0])
    w = np.array([[1.0, 1.0], [2.0, 1.0]])
    assert verifier.compare(np.array([3.0, 4.0]), x, w) == {
        "pass": True, "lanes_in_band": 2, "lanes": 2, "max_abs_error": 0.0,
    }
    report = verifier.compare(np.array([3.0, 0.0]), x, w)
    assert not report["pass"]
    assert (report["lanes_in_band"], report["lanes"]) == (1, 2)


def test_cli_emits_ane_fail_for_a_truncated_output(tmp_path, monkeypatch, capsys):
    activation = tmp_path / "x.npy"
    weights = tmp_path / "w.npy"
    np.save(activation, [1.0, 2.0])
    np.save(weights, np.ones((3, 2)))
    monkeypatch.setattr(verifier, "run_case", lambda *_: np.array([3.0]))
    # Keep the CLI's lock local to the fixture; the runner above does no ANE work.
    monkeypatch.setattr(verifier, "os", SimpleNamespace(
        open=lambda _, flags: os.open(tmp_path / "test.lock", flags),
        close=os.close, O_CREAT=os.O_CREAT, O_RDWR=os.O_RDWR,
    ))
    assert verifier.main(["--exec", str(tmp_path), str(activation), "--w", str(weights)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["verdict"] == "ANE-FAIL" and not report["pass"]
    assert "ANE output shape" in report["error"]


def test_cli_refuses_a_short_activation_before_dispatch(tmp_path, monkeypatch, capsys):
    activation = tmp_path / "x.npy"
    weights = tmp_path / "w.npy"
    np.save(activation, [3.0])
    np.save(weights, np.ones((3, 2)))
    monkeypatch.setattr(verifier, "run_case", lambda *_: pytest.fail("dispatched an invalid oracle"))
    monkeypatch.setattr(verifier, "os", SimpleNamespace(
        open=lambda *_: pytest.fail("locked the ANE for an invalid oracle"),
        O_CREAT=os.O_CREAT, O_RDWR=os.O_RDWR,
    ))
    assert verifier.main(["--exec", str(tmp_path), str(activation), "--w", str(weights)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["verdict"] == "ANE-FAIL" and not report["pass"]
    assert "activation shape" in report["error"]
