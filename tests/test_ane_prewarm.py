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

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_chain  # noqa: E402
from ane_chain import ChainRunner, Resident  # noqa: E402
from test_ane_chain import FakeDev, _pack  # noqa: E402


def _warm_spec(tmp_path, monkeypatch, delay_s=0.05, ms="1"):
    """Two engines; engine 0's producer call sleeps delay_s inside the
    fake ioctl, so engine 1's consumer worker parks on the completion
    event long enough for a 1 ms prewarm cadence to fire."""
    monkeypatch.setenv("ANE_PREWARM_MS", ms)
    pack = _pack(tmp_path)
    devs = {}

    class SlowDev(FakeDev):
        def ioctl(self, fd, req, buf):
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
    time.sleep(0.02)
    stop.set()
    t.join(5)
    n = len(calls)
    assert n >= 2
    time.sleep(0.01)
    assert len(calls) == n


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
    runner, devs = _warm_spec(tmp_path, monkeypatch)
    runner.run()
    warm = [w for w in devs["eng1"].writes if w.startswith(b"call ")]
    assert warm == []
    assert len(devs["eng1"].ioctls) == 1
    assert "b" in runner.surfaces


def test_short_wait_never_warms(tmp_path, monkeypatch):
    """A wait shorter than the period costs no warm calls."""
    runner, devs = _warm_spec(tmp_path, monkeypatch,
                              delay_s=0.005, ms="50")
    runner.run()
    warm = [w for w in devs["eng1"].writes if w.startswith(b"call ")]
    assert warm == []
    assert len(devs["eng1"].ioctls) == 1


def test_pool_consumer_wait_also_warms(tmp_path, monkeypatch):
    """The pool worker's deferred drain parks on producer events the
    same way: whichever engine pulls the consumer keeps warm while the
    slow producer runs on the other."""
    monkeypatch.setenv("ANE_PREWARM_MS", "1")
    pack = _pack(tmp_path)
    devs = {}

    class SlowDev(FakeDev):
        def ioctl(self, fd, req, buf):
            time.sleep(0.05)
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
