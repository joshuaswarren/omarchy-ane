#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Idle-engine prewarm (ANE_PREWARM): while a chain worker waits on a
producer's completion event, periodic calls on its own engine keep it
out of the post-idle wake state - the ~1 ms first-call stall an engine
pays after ~5 ms idle on t8152 (receipts/2026-12-18-m6-dual-ane-first-
call-stall-fresh-boot). The warm call runs the waiting step's own
program on device-resident surfaces and touches no host surface, so
emitted bytes and step digests are unchanged. ANE_PREWARM=0 disables
the warming and the runner falls back to a plain event wait.
Verified on fake fds - no silicon."""

import errno
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_chain  # noqa: E402
from ane_chain import ChainError, ChainRunner, Resident  # noqa: E402
from test_ane_chain import FakeDev, _pack  # noqa: E402


def _wait_for(cond, timeout=10):
    """Poll cond() until it holds; raise on timeout so a scheduling-
    starved host fails instead of racing a fixed sleep."""
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting")
        time.sleep(0.005)


def _warm_spec(tmp_path, monkeypatch, ms="1", warm_gate=True,
               delay_s=0.05):
    """Two engines; engine 0's producer call blocks inside the fake
    ioctl until engine 1's worker has written its first warm call on
    the wire (warm_gate), so the consumer parks for exactly as long as
    the prewarm loop needs - no fixed delay to race a loaded host.
    With warm_gate=False the producer sleeps delay_s instead (the
    kill-switch and short-wait legs, where no warm call is expected)."""
    monkeypatch.setenv("ANE_PREWARM_MS", ms)
    pack = _pack(tmp_path)
    devs = {}
    release = threading.Event()

    class SlowDev(FakeDev):
        def write(self, fd, data):
            if data.startswith(b"call "):
                release.set()
            return super().write(fd, data)

        def ioctl(self, fd, req, buf):
            if warm_gate:
                assert release.wait(15), "consumer never warmed"
            else:
                time.sleep(delay_s)
            return super().ioctl(fd, req, buf)

    def opener(path):
        devs[path] = SlowDev()
        return Resident(path, devs[path])

    spec = {
        "engines": ["eng0", "eng1"],
        "programs": {"p": {"file": str(pack)}},
        "data": {"x": {"hex": "11" * 32}},
        "steps": [
            {"engine": 0, "program": "p",
             "inputs": {"5": "x"}, "outputs": {"4": "a"}},
            {"engine": 1, "program": "p",
             "inputs": {"5": "a"}, "outputs": {"4": "b"}},
        ],
    }
    return ChainRunner(spec, opener), devs


def test_prewarm_defaults_on_and_honors_kill_switch(monkeypatch):
    assert ane_chain.prewarm_enabled()
    monkeypatch.setenv("ANE_PREWARM", "0")
    assert not ane_chain.prewarm_enabled()


def test_start_keep_warm_calls_until_stopped():
    calls = []
    stop, t = ane_chain.start_keep_warm(lambda: calls.append(1), 0.001)
    _wait_for(lambda: len(calls) >= 2)
    stop.set()
    t.join(5)
    assert not t.is_alive()
    n = len(calls)
    time.sleep(0.01)
    assert len(calls) == n


def test_start_keep_warm_rejects_non_positive_period():
    for period_s in (0.0, -1.0):
        with pytest.raises(ValueError):
            ane_chain.start_keep_warm(lambda: None, period_s)


def test_start_keep_warm_exits_on_call_error():
    def boom():
        raise RuntimeError("engine gone")
    stop, t = ane_chain.start_keep_warm(boom, 0.001)
    t.join(5)
    stop.set()
    assert not t.is_alive()


def test_parked_consumer_engine_gets_warm_calls(tmp_path, monkeypatch):
    runner, devs = _warm_spec(tmp_path, monkeypatch)
    runner.run()
    warm = [w for w in devs["eng1"].writes if w.startswith(b"call ")]
    assert warm, "no keep-warm call on the parked engine"
    # the consumer's real call_multi ran exactly once and produced 'b'
    assert len(devs["eng1"].ioctls) == 1
    assert "b" in runner.surfaces


def test_prewarm_off_parks_without_warm_calls(tmp_path, monkeypatch):
    monkeypatch.setenv("ANE_PREWARM", "0")
    runner, devs = _warm_spec(tmp_path, monkeypatch, warm_gate=False)
    runner.run()
    warm = [w for w in devs["eng1"].writes if w.startswith(b"call ")]
    assert warm == []
    assert len(devs["eng1"].ioctls) == 1
    assert "b" in runner.surfaces


def test_short_wait_never_warms(tmp_path, monkeypatch):
    """A wait shorter than the period costs no warm calls."""
    runner, devs = _warm_spec(tmp_path, monkeypatch,
                              warm_gate=False, delay_s=0.005, ms="50")
    runner.run()
    warm = [w for w in devs["eng1"].writes if w.startswith(b"call ")]
    assert warm == []
    assert len(devs["eng1"].ioctls) == 1


def test_pool_consumer_wait_also_warms(tmp_path, monkeypatch):
    """The pool worker's deferred drain parks on producer events the
    same way: whichever engine pulls the consumer keeps warm while the
    producer runs on the other. The producer's fake ioctl blocks until
    a warm call lands on any engine - no fixed delay to race."""
    monkeypatch.setenv("ANE_PREWARM_MS", "1")
    pack = _pack(tmp_path)
    devs = {}
    release = threading.Event()

    class SlowDev(FakeDev):
        def write(self, fd, data):
            if data.startswith(b"call "):
                release.set()
            return super().write(fd, data)

        def ioctl(self, fd, req, buf):
            assert release.wait(15), "no pool worker ever warmed"
            return super().ioctl(fd, req, buf)

    def opener(path):
        devs[path] = SlowDev()
        return Resident(path, devs[path])

    spec = {
        "engines": ["eng0", "eng1"],
        "programs": {"p": {"file": str(pack)}},
        "data": {"x": {"hex": "11" * 32}},
        "steps": [
            {"engine": "pool", "program": "p",
             "inputs": {"5": "x"}, "outputs": {"4": "a"}},
            {"engine": "pool", "program": "p",
             "inputs": {"5": "a"}, "outputs": {"4": "b"}},
        ],
    }
    runner = ChainRunner(spec, opener)
    runner.run()
    warm = [w for dev in devs.values()
            for w in dev.writes if w.startswith(b"call ")]
    assert warm, "the parked pool worker never warmed its engine"
    assert sum(len(d.ioctls) for d in devs.values()) == 2
    assert "b" in runner.surfaces


def test_warm_calls_use_the_waiting_steps_program(tmp_path, monkeypatch):
    """The warm call retains and calls the step it waits for, so its
    own retain cost hides inside the wait too."""
    runner, devs = _warm_spec(tmp_path, monkeypatch)
    runner.run()
    writes = devs["eng1"].writes
    assert writes[0].startswith(b"retain ")
    calls = [w for w in writes if w.startswith(b"call ")]
    assert calls, "no warm call at all"
    handle = calls[0].split()[1]
    assert all(w == b"call %s\n" % handle for w in calls)


def test_engine_open_failure_fails_the_step_not_the_runner(
        tmp_path, monkeypatch):
    """A parked step whose engine session cannot open must surface the
    step error, not die inside the wait with the completion event
    unset - that hangs run() joining the worker. Covered for the
    static worker and the pool deferred drain."""
    for engine in (1, "pool"):
        pack = _pack(tmp_path)
        devs = {}
        release = threading.Event()

        class SlowDev(FakeDev):
            def write(self, fd, data):
                if data.startswith(b"call "):
                    release.set()
                return super().write(fd, data)

            def ioctl(self, fd, req, buf):
                # the producer parks long enough for the consumer to
                # reach its input wait; ENODEV stops any warm call
                release.wait(2)
                return super().ioctl(fd, req, buf)

        def opener(path):
            if path == "eng1":
                raise OSError(errno.ENODEV, "No such device")
            devs[path] = SlowDev()
            return Resident(path, devs[path])

        spec = {
            "engines": ["eng0", "eng1"],
            "programs": {"p": {"file": str(pack)}},
            "data": {"x": {"hex": "11" * 32}},
            "steps": [
                {"engine": 0 if engine == 1 else "pool",
                 "program": "p",
                 "inputs": {"5": "x"}, "outputs": {"4": "a"}},
                {"engine": engine, "program": "p",
                 "inputs": {"5": "a"}, "outputs": {"4": "b"}},
            ],
        }
        runner = ChainRunner(spec, opener)
        outcome = []

        def go():
            try:
                runner.run()
            except ChainError as exc:
                outcome.append(exc)

        t = threading.Thread(target=go, daemon=True)
        t.start()
        t.join(10)
        assert not t.is_alive(), (
            f"run() hung on engine-open failure ({engine}): the wait "
            "died with the producer event never set")
        assert outcome and "step 1" in str(outcome[0])
