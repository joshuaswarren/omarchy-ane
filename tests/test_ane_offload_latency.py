#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Host tests for tools/ane_offload_latency.py. No ANE device needed."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_offload_latency as bench


class FakeProg:
    def __init__(self, src_sizes=(64, 32), dst_sizes=(48,)):
        self.src_sizes = list(src_sizes)
        self.dst_sizes = list(dst_sizes)
        self.sent = []
        self.reads = []
        self.execs = 0
        self.freed = False

    def surface_sizes(self):
        return list(self.src_sizes), list(self.dst_sizes)

    def send(self, inputs):
        self.sent.append([bytes(tensor) for tensor in inputs])

    def exec_blocking(self):
        self.execs += 1

    def read(self, outputs):
        self.reads.append([tensor.nbytes for tensor in outputs])

    def free(self):
        self.freed = True


def test_measure_starts_before_input_allocation_and_stops_at_completion():
    times = iter([1.0, 1.002, 1.005, 1.013, 1.017])
    prog = FakeProg(src_sizes=(4,), dst_sizes=(8,))

    sample = bench.measure_offload(prog, [4], [8], clock=lambda: next(times))

    assert sample["input_allocation_ms"] == pytest.approx(2.0)
    assert sample["input_staging_ms"] == pytest.approx(3.0)
    assert sample["exec_wait_ms"] == pytest.approx(8.0)
    assert sample["wall_clock_output_completion_ms"] == pytest.approx(13.0)
    assert sample["output_allocation_readback_ms"] == pytest.approx(4.0)
    assert sample["host_roundtrip_ms"] == pytest.approx(17.0)
    assert prog.sent == [[b"\0" * 4]]
    assert prog.execs == 1
    assert prog.reads == [[8]]


def test_run_benchmark_warms_outside_the_measured_samples():
    prog = FakeProg()

    samples = bench.run_benchmark(prog, prog.src_sizes, prog.dst_sizes,
                                  rounds=2, warmup=3)

    assert len(samples) == 2
    assert prog.execs == 5
    assert len(prog.sent) == 5


def test_surface_validation_requires_input_and_output_tensors():
    with pytest.raises(ValueError, match="no input surfaces"):
        bench.validate_surface_sizes([], [1])
    with pytest.raises(ValueError, match="no output surfaces"):
        bench.validate_surface_sizes([1], [])
    with pytest.raises(ValueError, match="positive"):
        bench.validate_surface_sizes([1, 0], [1])


def test_report_prints_millisecond_latency_to_stdout(tmp_path, monkeypatch, capsys):
    prog = FakeProg()
    made = []

    class Binding:
        @staticmethod
        def Prog(path, **kwargs):
            assert str(path) == "model.anec"
            assert kwargs == {"dev": 0}
            made.append(prog)
            return prog

    out = tmp_path / "latency.json"
    monkeypatch.setattr(bench, "load_direct_binding", lambda libane: Binding)
    rc = bench.main(["model.anec", "--rounds", "2", "--warmup", "1",
                     "--no-lock", "--json", str(out)])

    assert rc == 0
    stdout = capsys.readouterr().out
    assert "wall_clock_output_completion_ms=" in stdout
    assert "ANE offload latency (input tensor allocation to output completion): median" in stdout
    assert " ms" in stdout
    assert "wall_clock_output_completion_ms: median=" in stdout
    assert "host_roundtrip_ms: median=" in stdout
    assert prog.execs == 3
    assert prog.freed

    payload = json.loads(out.read_text())
    assert payload["unit"] == "milliseconds"
    assert payload["timed_span"] == (
        "input tensor allocation to ANE output completion")
    assert payload["rounds"] == 2
    assert payload["src_surface_bytes"] == [64, 32]
    assert payload["dst_surface_bytes"] == [48]
    assert len(payload["samples_ms"]) == 2
    assert "median" in payload["wall_clock_output_completion_ms"]
