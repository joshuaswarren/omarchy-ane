"""Exercise Gemma prefill orchestration without a device or model artifacts."""

import hashlib
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from ane_blocked_attention import DeviceProfile, Tile, Workload, plan_attention
import gemma4_prefill_bench as bench
from kv_handoff_descriptor import KvHandoffDescriptor, KvLayout, KvRegion


class FakeAdapter:
    def __init__(self, events, attention_layers=35, drift=0):
        self.metadata = {"model": bench.MODEL, "checkpoint": "gemma-revision", "runtime": "test"}
        self.events = events
        self.attention_layers = attention_layers
        self.drift = drift
        self.surface = np.zeros((2, bench.VOCAB_SIZE), dtype=np.float32)

    def reset(self):
        self.events.append("reset")
        self.cursor = 0

    def prefill_block(self, ids, *, start, logit_positions):
        assert start == self.cursor
        self.cursor += len(ids)
        self.events.append((start, len(ids), logit_positions))
        np.testing.assert_array_equal(ids, np.arange(start, self.cursor))
        # Model output surfaces can be reused/overwritten by the next submit.
        self.surface.fill(0)
        for row, pos in enumerate(logit_positions):
            self.surface[row, pos] = 1 + self.drift
        return self.surface[:len(logit_positions)], self.attention_layers

    def close(self):
        self.events.append("close")


def reference(n=5, block_size=2):
    positions = np.unique([block_size - 1, block_size, n - 1] +
                          ([511, 512] if n > 512 else []))
    logits = np.zeros((positions.size, bench.VOCAB_SIZE), dtype=np.float32)
    logits[np.arange(positions.size), positions] = 1
    return bench.Reference(np.arange(n), positions, logits, "gemma-revision", "test Core AI capture")


def test_time_only_clean_prefills_and_sample_logits_across_seams():
    events = []
    ticks = iter((1, 2_000_000_001, 3_000_000_001, 4_000_000_001))

    def clock():
        events.append("clock")
        return next(ticks)

    result = bench.benchmark(FakeAdapter(events), reference(), block_size=2,
                             warmup=1, rounds=2, atol=0, rtol=0, clock=clock)
    no_taps = [(0, 2, ()), (2, 2, ()), (4, 1, ())]
    assert events == (["reset", *no_taps] + ["reset", "clock", *no_taps, "clock"] * 2
                      + ["reset", (0, 2, (1,)), (2, 2, (2,)), (4, 1, (4,))])
    assert result["prefill_wall_s"] == [2, 1]
    assert result["prefill_tok_s"] == [2.5, 5]
    assert result["median_prefill_tok_s"] == 3.75
    assert result["fraction_of_coreai_4k_reference"] is None
    assert result["blocks_per_prefill"] == 3
    assert result["parity"]["passed"]
    assert [r["candidate_top1"] for r in result["parity"]["rows"]] == [1, 2, 4]


def test_public_4k_ceiling_uses_actual_tokens_not_padding():
    n = 4085
    block_size = 128
    events = []
    result = bench.benchmark(FakeAdapter(events), reference(n, block_size),
                             block_size=block_size, warmup=1, rounds=1, atol=0, rtol=0,
                             clock=iter((0, 500_000_000)).__next__)
    assert result["input"]["tokens"] == 4085
    assert result["prefill_tok_s"] == [8170]
    assert result["fraction_of_coreai_4k_reference"] == pytest.approx(8170 / 7307.97)
    assert events[-1] == (3968, 117, (4084,))


def test_numerical_parity_checks_more_than_top1():
    reference_logits = np.array([[3.0, 1.0], [3.0, 2.99], [0.0, 4.0]])
    candidate = np.array([[3.0, 1.2], [2.99, 3.0], [0.0, 4.375]])
    report = bench.compare_logits(candidate, reference_logits, [1, 2, 4], atol=0, rtol=0.1)
    assert not report["passed"]
    numerical, ranking, correct = report["rows"]
    assert numerical["candidate_top1"] == numerical["coreai_top1"]
    assert numerical["outside_tolerance"] == 1
    assert numerical["max_abs"] == pytest.approx(0.2)
    assert ranking["outside_tolerance"] == 0
    assert not ranking["passed"]
    assert correct["passed"]


def test_no_native_throughput_receipt_for_partial_ane_attention():
    with pytest.raises(RuntimeError, match="34/35 attention layers executed on ANE"):
        bench.benchmark(FakeAdapter([], attention_layers=34), reference(),
                        block_size=2, warmup=1, rounds=1, atol=0, rtol=0)


def test_cli_uses_local_capture_and_returns_failing_parity_receipt(tmp_path, monkeypatch, capsys):
    capture = tmp_path / "coreai.npz"
    ref = reference()
    np.savez(capture, token_ids=ref.token_ids, positions=ref.positions, logits=ref.logits,
             checkpoint=ref.checkpoint, source=ref.source)
    events = []

    def load(config, *, block_size):
        assert config == tmp_path / "model.json" and block_size == 2
        return FakeAdapter(events, drift=0.25)

    monkeypatch.setitem(sys.modules, "test_gemma_adapter", SimpleNamespace(load=load))
    code = bench.main(["--adapter", "test_gemma_adapter:load", "--config", str(tmp_path / "model.json"),
                       "--reference", str(capture), "--block-size", "2", "--atol", "0.1", "--rtol", "0"])
    result = json.loads(capsys.readouterr().out)
    assert code == 1
    assert events[-1] == "close"
    assert result["rounds"] == 3
    assert result["coreai_capture_source"] == ref.source
    assert not result["parity"]["passed"]
    assert result["parity"]["rows"][-1]["max_abs"] == 0.25


def test_cli_passes_attention_plans_to_adapter_and_records_requested_digests(tmp_path, monkeypatch, capsys):
    capture = tmp_path / "coreai.npz"
    ref = reference()
    np.savez(capture, token_ids=ref.token_ids, positions=ref.positions, logits=ref.logits,
             checkpoint=ref.checkpoint, source=ref.source)
    profile = DeviceProfile("H18", "synthetic", 4096, 64, 16, 1e9, 1e12, 0, 0)
    plans = [plan_attention(Workload(5, 2, 4, 2, 8, window), profile, [Tile(2, 4, 1)])
             for window in (None, 4)]
    paths = [tmp_path / f"plan-{i}.json" for i in range(len(plans))]
    for path, plan in zip(paths, plans, strict=True):
        path.write_text(json.dumps(plan))
    events = []

    def load(config, *, block_size, attention_plans):
        assert block_size == 2
        assert attention_plans == tuple(plans)
        return FakeAdapter(events)

    monkeypatch.setitem(sys.modules, "test_gemma_attention_adapter", SimpleNamespace(load=load))
    argv = ["--adapter", "test_gemma_attention_adapter:load", "--config", "unused.json",
            "--reference", str(capture), "--block-size", "2", "--atol", "0", "--rtol", "0"]
    for path in paths:
        argv.extend(("--attention-plan", str(path)))
    assert bench.main(argv) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["parity"]["passed"]
    assert result["requested_attention_plan_sha256"] == [hashlib.sha256(p.read_bytes()).hexdigest() for p in paths]
    assert events[-1] == "close"


@pytest.mark.parametrize("control_drift", [0, 0.25])
def test_matched_abba_pairs_same_prompt_and_checks_both_arms(control_drift):
    class MatchedAdapter(FakeAdapter):
        def select_attention_arm(self, arm):
            self.events.append(arm)
            self.drift = control_drift if arm == "control" else 0

    events = []
    # Individual A/B and B/A ratios differ from a ratio of unpaired medians.
    clock = iter((0, 12, 12, 15, 15, 24, 24, 42)).__next__
    report = bench.benchmark(MatchedAdapter(events), reference(), block_size=2,
                             warmup=1, rounds=1, atol=0, rtol=0, matched=True, clock=clock)
    matched = report["matched"]
    assert [e for e in events if e in ("control", "candidate")] == [
        "control", "candidate", "control", "candidate", "candidate", "control", "control", "candidate",
    ]
    assert report["prefill_wall_s"] == pytest.approx([3e-9, 9e-9])
    assert matched["control_prefill_wall_s"] == pytest.approx([12e-9, 18e-9])
    assert matched["control_parity"]["passed"] == (control_drift == 0)
    assert matched["candidate_speedup"] == (pytest.approx(3) if control_drift == 0 else None)


def test_capture_crosses_sliding_window_rollover():
    ref = reference(514)
    keep = [0, 1, 4]
    with pytest.raises(ValueError, match=r"511, 512"):
        bench.Reference(ref.token_ids, ref.positions[keep], ref.logits[keep],
                        ref.checkpoint, ref.source).validate(2)


def test_gpu_step_borrows_the_verified_candidate_cache(tmp_path):
    events = []
    data = tmp_path / "device-surface"
    data.write_bytes(bytes(range(64)))

    class PrefillAdapter(FakeAdapter):
        def kv_descriptor(self):
            assert self.cursor == 5 and events[-1] == (4, 1, (4,))
            physical = tuple(KvRegion(0, role, 1, 0, 64, offset, 5, 1, "fp16", KvLayout("dense"))
                             for role, offset in (("K", 0), ("V", 32)))
            return KvHandoffDescriptor(bench.MODEL, 35, 1, "fp16", 5, physical, (0,) * 35)

        def export_kv_surface(self, direction, index):
            assert (direction, index) == (1, 0)
            events.append("export")
            return os.open(data, os.O_RDONLY)

    class Decoder:
        @contextmanager
        def bind_kv(self, descriptor, surfaces):
            self.fd = surfaces[1, 0].fd
            assert descriptor.layer_sources[34] == 0
            assert os.fstat(self.fd).st_ino == data.stat().st_ino
            events.append("bind")
            yield self
            assert os.pread(self.fd, 1, 32) == b"\x20"
            events.append("unbind")

        def step(self, token, *, position):
            events.append(("step", token, position))
            return 17

    decoder = Decoder()
    report = bench.benchmark(PrefillAdapter(events), reference(), block_size=2, warmup=1, rounds=1,
                             atol=0, rtol=0, decoder=decoder, clock=iter((0, 1)).__next__)
    assert report["gpu_decode"] == {"seed_token": 4, "position": 5, "next_token": 17}
    assert events[-4:] == ["export", "bind", ("step", 4, 5), "unbind"]
    with pytest.raises(OSError):
        os.fstat(decoder.fd)
