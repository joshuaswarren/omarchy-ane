#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""tools/ane_engine_pool.py: the work-conserving pull scheduler - jobs
run exactly once on whichever engine comes free, results come back in
job order, retains happen once per engine, and a failing job stops the
feed with its index named."""

import json
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_chain
import ane_engine_pool
import ane_pool_bench
from ane_engine_pool import EnginePool, PoolError


class MockSession:
    """A resident-shaped session with a fixed per-call latency."""

    def __init__(self, name, latency_s=0.0, retain_error=None):
        self.name = name
        self.latency_s = latency_s
        self.retain_error = retain_error
        self.retains = []
        self.frees = []
        self.calls = []
        self.closed = False

    def retain(self, name, bufs, text, text_const, kern, kern_slot):
        self.retains.append((name, bufs, text, text_const, kern, kern_slot))
        if self.retain_error:
            raise self.retain_error
        return (id(self) & 0xFFFF) * 0x100 + len(self.retains)

    def free(self, handle):
        self.frees.append(handle)

    def call_multi(self, handle, inputs, outputs):
        self.calls.append((handle, tuple(s for s, _d in inputs),
                           tuple(s for s, _n in outputs)))
        if self.latency_s:
            time.sleep(self.latency_s)
        return self.latency_s * 1e9, 0xABCD, [b"out"]

    def close(self):
        self.closed = True


def _submit(session, _engine_idx, job):
    latency, digest, outs = session.call_multi(1, job["inputs"],
                                             job["outputs"])
    return {"ns": latency, "digest": digest, "outs": outs}


def _jobs(n):
    return [{"inputs": [(5, b"in")], "outputs": [(4, 8)]} for _ in range(n)]


def test_every_job_runs_once_and_results_keep_job_order():
    pool = EnginePool([MockSession("e0"), MockSession("e1")])
    result = pool.run(_jobs(40), _submit)
    assert len(result.results) == 40
    for entry in result.results:
        assert entry["digest"] == 0xABCD
    assert sum(n for n, _s in result.engine_calls) == 40


def test_stream_prepares_the_next_request_while_both_engines_run():
    caller = threading.get_ident()
    started = [threading.Event(), threading.Event()]
    prepared = threading.Event()
    second_done = threading.Event()

    def jobs():
        yield 0
        yield 1
        assert threading.get_ident() == caller
        assert all(event.wait(5) for event in started)
        prepared.set()
        yield from range(2, 12)

    def submit(session, engine, job):
        started[engine].set()
        assert prepared.wait(5)
        if job == 0:
            assert second_done.wait(5)
        if job == 1:
            second_done.set()
        return job * 2

    pool = EnginePool([MockSession("e0"), MockSession("e1")])
    result = pool.run(jobs(), submit)
    assert result.results == list(range(0, 24, 2))
    assert sum(n for n, _ in result.engine_calls) == 12


def test_stream_backpressure_and_failure_abandon_pending_work():
    produced, submitted = [], []
    queued = threading.Event()

    def jobs():
        for i in range(20):
            produced.append(i)
            if i == 1:
                queued.set()
            yield i

    def submit(session, engine, job):
        submitted.append(job)
        assert queued.wait(5)
        raise RuntimeError("device error")

    with pytest.raises(PoolError, match="job 0 failed: device error"):
        EnginePool([MockSession("e0")]).run(jobs(), submit)
    assert produced == [0, 1]  # one in flight and one queued
    assert submitted == [0]


def test_stream_iterator_error_joins_inflight_submit():
    started, release, done = (threading.Event() for _ in range(3))

    def jobs():
        yield 0
        assert started.wait(5)
        release.set()
        raise ValueError("bad next request")

    def submit(session, engine, job):
        started.set()
        assert release.wait(5)
        done.set()

    pool = EnginePool([MockSession("e0"), MockSession("e1")])
    with pytest.raises(ValueError, match="bad next request"):
        pool.run(jobs(), submit)
    assert done.is_set()
    assert pool.run(iter(()), submit).results == []


def test_faster_engine_takes_more_jobs():
    fast = MockSession("e0", latency_s=0.001)
    slow = MockSession("e1", latency_s=0.030)
    pool = EnginePool([fast, slow])
    result = pool.run(_jobs(40), _submit)
    fast_n = len(fast.calls)
    slow_n = len(slow.calls)
    assert fast_n + slow_n == 40
    assert fast_n > slow_n
    assert result.engine_calls[0][0] == fast_n


def test_pool_beats_static_split_under_asymmetry():
    # Static 50/50 leaves ten jobs on the slow engine; the pull queue
    # moves most of them to the fast one. Assert the split, not the
    # wall: a 30x latency margin keeps the split deterministic under
    # load where mock-sleep wall comparisons flake.
    fast = MockSession("e0", latency_s=0.001)
    slow = MockSession("e1", latency_s=0.030)
    pool = EnginePool([fast, slow])
    result = pool.run(_jobs(20), _submit)
    fast_n, slow_n = (result.engine_calls[0][0],
                      result.engine_calls[1][0])
    assert fast_n + slow_n == 20
    assert fast_n > 10 > slow_n


def test_retain_all_retains_once_per_engine():
    sessions = [MockSession("e0"), MockSession("e1"), MockSession("e2")]
    pool = EnginePool(sessions)
    handles = pool.retain_all("prog", 1, 2, 3, 4, 1)
    assert len(handles) == 3
    assert all(len(s.retains) == 1 for s in sessions)
    assert len(set(handles)) == 3


def test_retain_all_frees_earlier_handles_when_a_later_retain_fails():
    ok = MockSession("e0")
    pool = EnginePool([ok, MockSession("e1", retain_error=OSError(22))])
    with pytest.raises(OSError):
        pool.retain_all("prog", 1, 2, 3, 4, 0)
    held = (id(ok) & 0xFFFF) * 0x100 + 1
    assert ok.frees == [held]


def test_failing_job_stops_the_feed_and_names_its_index():
    submits = []

    def boom(session, _e, job):
        submits.append(job["n"])
        if job["n"] == 2:
            raise RuntimeError("boom")
        return _submit(session, _e, job)

    jobs = _jobs(8)
    for i, job in enumerate(jobs):
        job["n"] = i
    # a single worker makes the submit count deterministic: job 2's
    # failure must stop the feed after exactly three submits.
    pool = EnginePool([MockSession("e0")])
    with pytest.raises(PoolError, match="job 2 failed"):
        pool.run(jobs, boom)
    assert submits == [0, 1, 2]


def test_bench_refuses_a_self_overlapping_layout():
    # without --pack the emitter default maps text onto bufs and
    # ane_h18_res_plan_ranges would answer -EINVAL; the bench must
    # refuse first unless the caller places both ranges explicitly.
    import argparse

    bare = argparse.Namespace(pack=None, bufs=None, text=None,
                              text_const=None, kern=None, kern_slot=None)
    with pytest.raises(ane_chain.ChainError, match="--pack is required"):
        ane_pool_bench._layout(bare, [], [])

    placed = argparse.Namespace(pack=None, bufs="0x30000000",
                                text="0x30100000", text_const=None,
                                kern=None, kern_slot=None)
    layout = ane_pool_bench._layout(placed, [], [])
    assert layout["text"] == 0x30100000


def test_bench_opens_engines_through_open_resident(monkeypatch):
    """--engine paths route through open_resident so a /dev/accel
    node gets the binary-ioctl session, not the ASCII debugfs one."""
    seen, opened = [], []

    class _Session:
        def __init__(self, path):
            self.path = path

        def open(self):
            opened.append(self.path)
            return self

    monkeypatch.setattr(
        ane_chain, "open_resident",
        lambda path, dev=None: seen.append(path) or _Session(path))
    sessions = ane_pool_bench._open_sessions(
        ["/dev/accel/accel0", "res1"])
    assert seen == ["/dev/accel/accel0", "res1"]
    assert opened == seen
    assert [s.path for s in sessions] == seen


def test_bench_jobs_repeat_per_surface():
    """--in-id/--in-len and --out-id/--out-len repeat per surface so a
    multi-io program (e.g. parakeet-whole's mask+feat in, hid+mask out)
    submits every surface it declares; mismatched counts refuse."""
    import argparse

    import ane_pool_bench

    args = argparse.Namespace(in_id=[5, 6], in_len=[6000, 768000],
                              out_id=[4, 7], out_len=[480000, 750],
                              jobs=2)
    jobs = ane_pool_bench._jobs(args)
    assert len(jobs) == 2
    assert [sid for sid, _ in jobs[0]["inputs"]] == [5, 6]
    assert [len(data) for _, data in jobs[0]["inputs"]] == [6000, 768000]
    assert jobs[0]["outputs"] == [(4, 480000), (7, 750)]

    args.in_len = [6000]
    with pytest.raises(ane_chain.ChainError, match="same number"):
        ane_pool_bench._jobs(args)


def test_bench_refuses_mismatched_pairs_before_opening_engines(monkeypatch):
    """A malformed --in-id/--in-len pair must be refused before any
    engine is opened: on hardware a silently zip-truncated warm call
    can wedge a slot until reboot."""
    import sys

    import ane_pool_bench

    opened = []
    monkeypatch.setattr(
        ane_pool_bench, "_open_sessions",
        lambda paths: opened.append(paths))
    monkeypatch.setattr(sys, "argv", [
        "ane_pool_bench.py",
        "--engine", "res0", "--engine", "res1",
        "--fw", "prog.bin",
        "--bufs", "0", "--text", "0",
        "--in-id", "5", "--in-id", "6", "--in-len", "6000",
        "--out-id", "4", "--out-len", "480000",
        "--mode", "pool",
    ])
    with pytest.raises(ane_chain.ChainError, match="same number"):
        ane_pool_bench.main()
    assert opened == []


@pytest.mark.parametrize("mode", ["pool", "static"])
def test_bench_skips_output_snapshots_in_both_arms(mode, monkeypatch, capsys):
    class BenchSession(MockSession):
        def call_multi(self, handle, inputs, outputs, *, copy_outputs):
            assert copy_outputs is False
            return super().call_multi(handle, inputs, outputs)

    sessions = [BenchSession("e0"), BenchSession("e1")]
    monkeypatch.setattr(ane_pool_bench, "_open_sessions", lambda paths: sessions)
    monkeypatch.setattr(sys, "argv", [
        "ane_pool_bench.py", "--engine", "e0", "--engine", "e1",
        "--fw", "prog.bin", "--bufs", "0x30000000", "--text", "0x30100000",
        "--in-id", "5", "--in-len", "4", "--out-id", "4", "--out-len", "8",
        "--jobs", "3", "--warm", "1", "--mode", mode,
    ])
    assert ane_pool_bench.main() == 0
    assert json.loads(capsys.readouterr().out)["copy_outputs"] is False
    assert sum(len(s.calls) for s in sessions) == 5


def test_empty_job_list_and_empty_pool():
    pool = EnginePool([MockSession("e0")])
    result = pool.run([], _submit)
    assert result.results == []
    with pytest.raises(PoolError):
        EnginePool([])


def test_close_closes_every_session():
    sessions = [MockSession("e0"), MockSession("e1")]
    EnginePool(sessions).close()
    assert all(s.closed for s in sessions)


def test_bench_static_mode_is_slower_than_pool_under_asymmetry():
    # The reported A/B pair: identical jobs through ane_pool_bench's
    # static splitter and the pool. Assert the split, not the wall -
    # mock-sleep wall times flake under load (2/23 on x23 runs).
    import ane_pool_bench

    jobs = _jobs(20)
    lat = {"e0": 0.001, "e1": 0.030}

    for mode, runner in (("static", ane_pool_bench._run_static),
                         ("pool", ane_pool_bench._run_pool)):
        sessions = [MockSession("e0", lat["e0"]), MockSession("e1", lat["e1"])]
        _wall, calls = runner(sessions, jobs, _submit)
        if mode == "pool":
            pool_calls = calls
        else:
            static_calls = calls
    # static: the fast engine still gets exactly half the jobs
    assert static_calls[0][0] == 10 and static_calls[1][0] == 10
    # pool: the fast engine absorbs the slow engine's share instead
    assert pool_calls[0][0] > 10 > pool_calls[1][0]
