#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""The resident-session keep-alive (tools/ane_chain.py), verified on a
fake resident fd - no silicon: an armed session re-issues call() of the
armed handle once the session has been idle past its period, disarm
stops it, freeing the armed handle stops it, a ping error auto-disarms,
and ChainRunner's keepalive_ms spec arms each engine on its first
retain."""

import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from ane_chain import ChainRunner, Resident  # noqa: E402


class FakeDev:
    """Debugfs resident node: retains hand out handles, calls answer a
    fixed reply, and every verb is recorded."""

    def __init__(self, call_error=None):
        self.writes = []
        self.replies = []
        self.handle = 0
        self.call_error = call_error

    def open(self, path, flags):
        return 7

    def close(self, fd):
        pass

    def write(self, fd, data):
        text = data.decode().strip()
        self.writes.append(text)
        toks = text.split()
        if toks[0] == "retain":
            self.handle += 1
            self.replies.append(("%016x" % self.handle).encode() + b"\n")
        elif toks[0] == "call":
            if self.call_error is not None:
                raise self.call_error
            self.replies.append(b"ns=111 digest=00000000000000ab\n")
        elif toks[0] == "free":
            self.replies.append(b"ok\n")

    def read(self, fd, size):
        return self.replies.pop(0) if self.replies else b""

    def pin(self, mem):
        return 0

    def ioctl(self, fd, req, buf):
        raise AssertionError("no ioctls on this fake")


def _res(dev):
    return Resident("eng0", dev).open()


def _calls(dev):
    return [w for w in dev.writes if w.startswith("call")]


def _wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_keepalive_pings_when_idle():
    dev = FakeDev()
    res = _res(dev)
    res.arm_keepalive(0x1000, 0.05)
    try:
        assert _wait_for(lambda: len(_calls(dev)) >= 2)
    finally:
        res.disarm_keepalive()


def test_keepalive_stays_quiet_while_calls_run():
    dev = FakeDev()
    res = _res(dev)
    res._last_call_ns = time.monotonic_ns()
    res.arm_keepalive(0x1000, 0.08)
    try:
        end = time.monotonic() + 0.3
        while time.monotonic() < end:
            res.call(0x2000)
            time.sleep(0.01)
        pings = [w for w in _calls(dev) if "00001000" in w]
        assert pings == []
    finally:
        res.disarm_keepalive()


def test_disarm_stops_pings():
    dev = FakeDev()
    res = _res(dev)
    res.arm_keepalive(0x1000, 0.03)
    assert _wait_for(lambda: len(_calls(dev)) >= 1)
    res.disarm_keepalive()
    n = len(_calls(dev))
    time.sleep(0.15)
    assert len(_calls(dev)) == n


def test_free_of_armed_handle_disarms():
    dev = FakeDev()
    res = _res(dev)
    res._last_call_ns = time.monotonic_ns()
    res.arm_keepalive(0x1000, 0.05)
    res.free(0x1000)
    time.sleep(0.15)
    assert _calls(dev) == []


def test_free_of_other_handle_keeps_pinging():
    dev = FakeDev()
    res = _res(dev)
    res.arm_keepalive(0x1000, 0.05)
    res.free(0x2000)
    try:
        assert _wait_for(lambda: len(_calls(dev)) >= 1)
    finally:
        res.disarm_keepalive()


def test_ping_error_auto_disarms():
    dev = FakeDev(call_error=OSError(5, "io error"))
    res = _res(dev)
    res.arm_keepalive(0x1000, 0.03)
    assert _wait_for(lambda: res.keepalive.error is not None)
    time.sleep(0.1)
    assert res.keepalive._handle is None
    res.disarm_keepalive()


def test_close_disarms():
    dev = FakeDev()
    res = _res(dev)
    res._last_call_ns = time.monotonic_ns()
    res.arm_keepalive(0x1000, 0.05)
    res.close()
    time.sleep(0.15)
    assert _calls(dev) == []


def test_chain_runner_arms_on_first_retain(tmp_path):
    from test_ane_chain import _pack, FakeDev  # noqa: E402

    pack = _pack(tmp_path)
    dev = FakeDev()
    arms = []

    class ArmResident(Resident):
        def arm_keepalive(self, handle, period_s):
            arms.append((handle, period_s))
            super().arm_keepalive(handle, period_s)

    spec = {
        "engines": ["eng0"],
        "programs": {"p": {"file": str(pack)}},
        "steps": [{"program": "p", "inputs": {"5": "x"},
                   "outputs": {"4": "s0"}}],
        "data": {"x": {"hex": "aa" * 64}},
        "keepalive_ms": 50,
    }
    runner = ChainRunner(spec, lambda path: ArmResident(path, dev))
    runner.run()
    try:
        assert arms and arms[-1][1] == pytest.approx(0.05)
    finally:
        runner.engines[0].disarm_keepalive()


def test_chain_runner_without_keepalive_never_arms(tmp_path):
    from test_ane_chain import _pack, FakeDev  # noqa: E402

    pack = _pack(tmp_path)
    dev = FakeDev()
    arms = []

    class ArmResident(Resident):
        def arm_keepalive(self, handle, period_s):
            arms.append((handle, period_s))

    spec = {
        "engines": ["eng0"],
        "programs": {"p": {"file": str(pack)}},
        "steps": [{"program": "p", "inputs": {"5": "x"},
                   "outputs": {"4": "s0"}}],
        "data": {"x": {"hex": "aa" * 64}},
    }
    runner = ChainRunner(spec, lambda path: ArmResident(path, dev))
    runner.run()
    assert arms == []
