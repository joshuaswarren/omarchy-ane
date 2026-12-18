# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""ane_wake_probe: first-call cost after an idle gap, by engine, by submitter and by gap.

The fake engine can model either cause. "engine": an engine that has been idle for 10 ms or more answers its next call late, whoever
calls. "thread": a call from a thread that did not make the previous call on that engine is late after the same idle time (a new
thread's CPU waking). The probe has to tell the two apart, so each model must show up in the cells it should and in no other.
"""
import pathlib
import sys
import threading
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
import ane_wake_probe as wp  # noqa: E402

IDLE_S = 0.010
PENALTY_S = 0.004
BASE_S = 0.0004


class FakeEngine:
    def __init__(self, index, model, wrong_digest=False):
        self.index, self.model, self.wrong_digest = index, model, wrong_digest
        self.last_end = 0.0
        self.last_thread = None

    def call(self, h):
        idle = time.perf_counter() - self.last_end
        me = threading.current_thread().name
        late = False
        if idle >= IDLE_S:
            if self.model == "engine" and self.index == 1:
                late = True
            if self.model == "thread" and self.last_thread is not None and me != self.last_thread:
                late = True
        t0 = time.perf_counter()
        time.sleep(BASE_S)
        served = time.perf_counter() - t0  # the reply ns is the device's own view of its service time: the lateness is not in it
        if late:
            time.sleep(PENALTY_S)
        self.last_end = time.perf_counter()
        self.last_thread = me
        return int(served * 1e9), (h + 1 if self.wrong_digest else h)


def probe(model, gaps=(0, 20), rounds=6, seed=1, wrong_digest=False):
    engines = [FakeEngine(0, model, wrong_digest), FakeEngine(1, model, wrong_digest)]
    handles = [[0, 1, 2], [0, 1, 2]]
    refs = [[0, 1, 2], [0, 1, 2]]
    return wp.run(engines, handles, refs, gaps_ms=list(gaps), rounds=rounds, seed=seed)


def cell(rows, mode, engine, gap):
    (r,) = [r for r in rows if (r["mode"], r["engine"], r["gap_ms"]) == (mode, engine, gap)]
    return r


def test_an_idle_engine_shows_in_every_submitter_mode_and_only_on_that_engine():
    rows = wp.analyze(probe("engine"))
    for mode in ("P", "W", "F"):
        assert cell(rows, mode, 1, 20)["frac_gt100"] >= 0.8
        assert cell(rows, mode, 0, 20)["frac_gt100"] == 0
        assert cell(rows, mode, 1, 0)["frac_gt100"] == 0


def test_a_new_threads_late_start_shows_only_in_the_fresh_thread_mode():
    rows = wp.analyze(probe("thread"))
    for engine in (0, 1):
        assert cell(rows, "F", engine, 20)["frac_gt100"] >= 0.8
        assert cell(rows, "P", engine, 20)["frac_gt100"] == 0
        assert cell(rows, "W", engine, 20)["frac_gt100"] == 0
        assert cell(rows, "F", engine, 0)["frac_gt100"] == 0


def test_the_cost_is_wall_minus_the_reply_and_only_the_first_call_carries_it():
    rows = wp.analyze(probe("engine"))
    c = cell(rows, "P", 1, 20)
    assert 3000 < c["first_med_us"] < 9000
    assert c["second_med_us"] < 1500


def test_a_wrong_digest_aborts_the_run():
    with pytest.raises(RuntimeError, match="digest"):
        probe("engine", wrong_digest=True)


def test_every_cell_runs_once_per_round_and_the_order_is_seeded():
    recs = probe("engine", rounds=4, seed=7)
    assert len(recs) == 4 * 3 * 2 * 2
    again = probe("engine", rounds=4, seed=7)
    other = probe("engine", rounds=4, seed=8)
    key = lambda rs: [(r["mode"], r["engine"], r["gap_ms"]) for r in rs]
    assert key(recs) == key(again)
    assert key(recs) != key(other)


def test_the_warm_mode_spins_through_the_gap_instead_of_sleeping(monkeypatch):
    slept = []
    real = time.sleep
    monkeypatch.setattr(wp, "_sleep", lambda s: (slept.append(s), real(s))[1])
    wp.run([FakeEngine(0, "engine"), FakeEngine(1, "engine")], [[0, 1, 2]] * 2, [[0, 1, 2]] * 2, gaps_ms=[30], rounds=1, seed=1, modes=("W",))
    assert not [s for s in slept if s >= 0.01]


def test_the_gap_is_measured_from_that_engines_own_last_call():
    # a burst on engine 1 right after one on engine 0 (gap 0) must not inherit engine 1's long idle: the probe primes the engine first
    rows = wp.analyze(probe("engine", gaps=(0,), rounds=8))
    assert cell(rows, "P", 1, 0)["frac_gt100"] == 0


def test_the_summary_names_every_cell():
    text = wp.summary(wp.analyze(probe("engine")))
    assert text.count("\n") >= 11 and "engine 1" in text and "gap 20" in text
