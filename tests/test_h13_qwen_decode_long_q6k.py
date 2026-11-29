#!/usr/bin/env python3
"""Host checks for tools/h13_qwen_decode_long_q6k.py: the per-prompt record
loop. The decoder, head loader and rope tables are stubbed; under test is
the loop contract itself: logits file per prompt, records.json rewritten
after every prompt, forced-id lookup per prompt id, and decoder.close()
running in finally even on a mid-loop failure."""

import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import h13_qwen_decode_long_q6k as long_q6k


@pytest.fixture
def staged(tmp_path, monkeypatch):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"programs": []}))
    ref = tmp_path / "ref.json"
    prompts = [{"id": f"p{i}", "prompt_token_ids": [1, 2 + i]} for i in range(3)]
    ref.write_text(json.dumps({"prompts": prompts}))
    forced = tmp_path / "forced.json"
    forced.write_text(json.dumps({"p1": [9, 9, 9]}))
    out = tmp_path / "out"

    closed = []

    class FakeDecoder:
        max_len = 512
        prepared = [object(), object()]

        def __init__(self, a, man, pkg_path, lib):
            self.closed = False

        def close(self):
            self.closed = True
            closed.append(True)

    def fake_decode(decoder, prompt, tokens, cos, sin, embed, head, forced_ids):
        return {
            "tokens": tokens,
            "forced": forced_ids,
            "logits": np.arange(6, dtype=np.float32).reshape(2, 3),
            "walls": [0.2, 0.1, 0.3],
            "exec_ms": [1.5, 1.1],
        }

    monkeypatch.setattr(long_q6k.base, "H13Decoder", FakeDecoder)
    monkeypatch.setattr(long_q6k.base, "decode_prompt", fake_decode)
    monkeypatch.setattr(long_q6k.dec, "load_head",
                        lambda gguf, q6k=True: ("embed", "head", (4, True, 10000.0)))
    monkeypatch.setattr(long_q6k.dec, "rope_tables",
                        lambda ml, dh, rot, base: ("cos", "sin"))

    return {
        "pkg": pkg, "manifest": manifest, "ref": ref, "forced": forced,
        "out": out, "closed": closed,
    }


def argv(s, *extra):
    return ["--pkg", str(s["pkg"]), "--lib", "lib", "--manifest",
            str(s["manifest"]), "--ref", str(s["ref"]), "--out", str(s["out"]),
            *extra]


def test_records_written_after_every_prompt(staged):
    assert long_q6k.main(argv(staged)) == 0
    recs = json.loads((staged["out"] / "records.json").read_text())["records"]
    assert [r["prompt"] for r in recs] == ["p0", "p1", "p2"]
    for r in recs:
        assert r["finite"] is True
        assert len(r["logits_sha256"]) == 64
        assert r["walls_s"] == [0.2, 0.1, 0.3]
        assert r["exec_ms"] == [1.5, 1.1]
        logits = np.fromfile(staged["out"] / f"logits-{r['prompt']}.f32",
                             dtype=np.float32)
        assert np.array_equal(logits, np.arange(6, dtype=np.float32))
    assert staged["closed"] == [True]


def test_forced_ids_looked_up_per_prompt(staged, monkeypatch):
    seen = {}

    def spy(decoder, prompt, tokens, cos, sin, embed, head, forced_ids):
        seen[prompt["id"]] = forced_ids
        return {"tokens": tokens, "logits": np.zeros((1, 4), dtype=np.float32),
                "walls": [0.1], "exec_ms": [0.5]}

    monkeypatch.setattr(long_q6k.base, "decode_prompt", spy)
    assert long_q6k.main(argv(staged, "--forced-ids", str(staged["forced"]))) == 0
    assert seen == {"p0": None, "p1": [9, 9, 9], "p2": None}


def test_close_runs_on_mid_loop_failure(staged, monkeypatch):
    calls = []

    def boom(decoder, prompt, tokens, cos, sin, embed, head, forced_ids):
        calls.append(prompt["id"])
        if len(calls) == 2:
            raise RuntimeError("device wedge")
        return {"tokens": tokens, "logits": np.zeros((1, 4), dtype=np.float32),
                "walls": [0.1], "exec_ms": [0.5]}

    monkeypatch.setattr(long_q6k.base, "decode_prompt", boom)
    with pytest.raises(RuntimeError):
        long_q6k.main(argv(staged))
    assert staged["closed"] == [True]
    # the first prompt's record survived the abort
    recs = json.loads((staged["out"] / "records.json").read_text())["records"]
    assert [r["prompt"] for r in recs] == ["p0"]


def test_start_and_prompts_slice(staged):
    assert long_q6k.main(argv(staged, "--start", "1", "--prompts", "1")) == 0
    recs = json.loads((staged["out"] / "records.json").read_text())["records"]
    assert [r["prompt"] for r in recs] == ["p1"]
