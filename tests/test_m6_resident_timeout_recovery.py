#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Dispatch-path recovery after an M6 resident call timeout (issue #1085).

A timed-out resident call used to leave the engine wedged: every later
open returned ESHUTDOWN, which this path names -1080. The dispatch open
recovers once and must not hand -1080 back.
"""

import errno
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_engine_pool
from ane_engine_pool import TIMEOUT_OPEN_ERROR, open_resident_dispatch


class _Engine:
    """A resident engine whose open returns -1080 after a call timeout."""

    def __init__(self):
        self.timed_out = False
        self.recovered = False
        self.opens = 0
        self.recoveries = 0

    def time_out(self):
        self.timed_out = True

    def recover(self):
        self.recoveries += 1
        self.recovered = True
        self.timed_out = False

    def open(self):
        self.opens += 1
        if self.timed_out and not self.recovered:
            return TIMEOUT_OPEN_ERROR
        return 7


def test_subsequent_open_after_timeout_does_not_return_1080():
    engine = _Engine()
    engine.time_out()
    got = open_resident_dispatch(engine.open, engine.recover)
    assert got != -1080
    assert got != TIMEOUT_OPEN_ERROR
    assert got == 7
    assert engine.recoveries == 1
    assert engine.opens == 2


def test_kernel_eshutdown_is_the_same_wedge_and_recovers():
    """The driver returns -ESHUTDOWN (-108). Dispatch treats it as -1080
    and still does not return -1080 after recovery."""
    state = {"wedged": True, "recoveries": 0}

    def opener():
        if state["wedged"]:
            raise OSError(errno.ESHUTDOWN, "engine broken until reboot")
        return 4

    def recover():
        state["recoveries"] += 1
        state["wedged"] = False

    got = open_resident_dispatch(opener, recover)
    assert got != -1080
    assert got == 4
    assert state["recoveries"] == 1


def test_a_wedge_that_survives_recovery_is_not_reported_as_1080():
    def opener():
        return -1080

    got = open_resident_dispatch(opener, lambda: None)
    assert got != -1080
    assert got == -errno.ENODEV


def test_a_healthy_open_does_not_recover():
    calls = {"recover": 0}
    got = open_resident_dispatch(lambda: 3, lambda: calls.__setitem__("recover", 1))
    assert got == 3
    assert calls["recover"] == 0


def test_session_dispatch_open_recovers_and_returns_the_session(monkeypatch):
    import ane_chain

    state = {"opens": 0}

    class _Session:
        def __init__(self, path):
            self.path = path

        def open(self):
            state["opens"] += 1
            if state["opens"] == 1:
                raise OSError(1080, "post-timeout wedge")
            return self

    recovered = {"n": 0}
    monkeypatch.setattr(ane_chain, "open_resident", lambda path, dev=None: _Session(path))
    session = ane_engine_pool.open_session_for_dispatch(
        "/sys/kernel/debug/ane/resident", recover=lambda: recovered.__setitem__("n", 1))
    assert recovered["n"] == 1
    assert state["opens"] == 2
    assert session.path == "/sys/kernel/debug/ane/resident"


def test_kernel_sim_subsequent_open_does_not_return_1080():
    """The driver sim wedges a resident call, then checks the next open."""
    if not (shutil.which("cc") or shutil.which("gcc")) or not shutil.which("make"):
        pytest.skip("no C compiler")
    sim_dir = ROOT / "ane" / "h18"
    binary = sim_dir / "sim" / "sim_h18"
    built = subprocess.run(
        ["make", "-C", str(sim_dir), "sim/sim_h18"],
        capture_output=True, text=True, timeout=180, check=False)
    if built.returncode != 0:
        pytest.fail("sim build failed:\n" + built.stderr[-2000:] + built.stdout[-2000:])
    run = subprocess.run(
        [str(binary), "pos-timeout-recovery"],
        capture_output=True, text=True, timeout=120, check=False)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "does not return -1080" in run.stdout
    assert "SIM-TEST: timeout recovery PASS" in run.stdout
