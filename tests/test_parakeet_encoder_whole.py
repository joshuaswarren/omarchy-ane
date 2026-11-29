#!/usr/bin/env python3
"""Host checks for tools/parakeet_encoder_whole.py: the report assembly and
verdict code. The TDT decoder, detokenizer and tokenizer loader are stubbed;
under test is the tool's own logic: the non-finite guard, the golden mask
compare, the token-equality return code, and the report file contents."""

import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import parakeet_encoder_whole as whole


@pytest.fixture
def staged(tmp_path, monkeypatch):
    hidden = np.arange(375 * 640, dtype=np.float32).reshape(1, 375, 640) / 1e5
    mask = np.ones(300, dtype=np.float32)
    cap = tmp_path / "cap"
    cap.mkdir()
    np.save(cap / "encoder_hidden.npy", hidden)
    np.save(cap / "encoder_mask.npy", mask)
    (cap / "token_ids.json").write_text(json.dumps({"token_ids": [5, 6]}))
    (cap / "transcript.txt").write_text("golden words\n")
    baseline = tmp_path / "baseline.npy"
    np.save(baseline, hidden + 1)
    hid = tmp_path / "hidden.npy"
    msk = tmp_path / "mask.npy"
    np.save(hid, hidden)
    np.save(msk, mask)
    out = tmp_path / "report.json"

    class FakeTdt:
        def __init__(self, *a):
            pass

        def decode(self, h, n):
            return [5, 6]

    monkeypatch.setattr(whole, "GreedyTdt", FakeTdt)
    monkeypatch.setattr(whole, "detokenize", lambda toks, tok: "golden words")
    monkeypatch.setattr(whole, "load_tokenizer", lambda p: object())

    return {"hidden": hid, "mask": msk, "baseline": baseline,
            "capture": cap, "out": out,
            "args": ["--hidden", str(hid), "--mask", str(msk),
                     "--baseline", str(baseline), "--capture", str(cap),
                     "--model-dir", str(tmp_path), "--lut", str(tmp_path / "lut.npz"),
                     "--out", str(out)]}


def test_matching_tokens_zero_rc(staged, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["whole"] + staged["args"])
    assert whole.main() == 0
    rep = json.loads(staged["out"].read_text())
    assert rep["tokens_equal_golden"] is True
    assert rep["token_count"] == 2
    assert rep["mask_equal_golden"] is True
    assert rep["transcript_equal_golden"] is True
    assert rep["wer_vs_golden_transcript"] == 0
    assert "hidden_vs_golden" in rep and "hidden_vs_cpu_reference" in rep


def test_different_tokens_one_rc(staged, monkeypatch):
    class OtherTdt:
        def __init__(self, *a):
            pass

        def decode(self, h, n):
            return [7, 8, 9]

    monkeypatch.setattr(whole, "GreedyTdt", OtherTdt)
    monkeypatch.setattr(whole, "detokenize", lambda toks, tok: "other words")
    monkeypatch.setattr(sys, "argv", ["whole"] + staged["args"])
    assert whole.main() == 1
    rep = json.loads(staged["out"].read_text())
    assert rep["tokens_equal_golden"] is False
    assert rep["token_count"] == 3


def test_nonfinite_hidden_refuses(staged, monkeypatch):
    bad = np.full((375, 640), np.nan, dtype=np.float32)
    np.save(staged["hidden"], bad)
    monkeypatch.setattr(sys, "argv", ["whole"] + staged["args"])
    with pytest.raises(SystemExit, match="non-finite"):
        whole.main()
