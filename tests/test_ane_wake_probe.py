# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""ane_wake_probe: first-call cost after an idle gap, by engine, by submitter and by gap.

The fake engine can model either cause. "engine": an engine that has been idle for 20 ms or more answers its next call late, whoever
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

IDLE_S = 0.020  # well above the scheduler noise of a busy machine, which can delay a new thread by 10 ms
GAP = 40
NOISE = 0.34  # a clean cell may still catch a scheduler stall on a loaded machine; a cell with the effect reads near 1
PENALTY_S = 0.004
BASE_S = 0.0004


class FakeEngine:
    def __init__(self, index, model, wrong_digest=False):
        self.index, self.model, self.wrong_digest = index, model, wrong_digest
        self.last_end = 0.0
        self.last_thread = None
        self.last_handle = None
        self.touched = 0.0  # when a stats read last reached this engine
        self.peer = None

    def call(self, h):
        idle = time.perf_counter() - self.last_end
        me = threading.current_thread().name
        late = False
        if idle >= IDLE_S:
            if self.model == "engine" and self.index == 1:
                late = True
            if self.model == "thread" and self.last_thread is not None and me != self.last_thread:
                late = True
            # "neighbor": this engine was idle while the other one was busy until just now
            if self.model == "neighbor" and time.perf_counter() - self.peer.last_end < 0.003:
                late = True
        # "stats": an engine that was idle and whose stats node was read just before is late
        if self.model == "stats" and idle >= IDLE_S and time.perf_counter() - self.touched < 0.015:
            late = True
        # "switch": after an idle gap a call for a different program than the engine's last one is late
        if self.model == "switch" and idle >= IDLE_S and self.last_handle is not None and h != self.last_handle:
            late = True
        # "second thread": of two fresh threads started together, the one started second is late, whichever engine it serves
        if self.model == "second-thread" and me.startswith("wake-pair-2"):
            late = True
        # "cold engine": the engine that was idle while the other ran is late when both start together
        if self.model == "cold-engine" and me.startswith("wake-pair") and idle >= IDLE_S:
            late = True
        t0 = time.perf_counter()
        time.sleep(BASE_S)
        served = time.perf_counter() - t0  # the reply ns is the device's own view of its service time: the lateness is not in it
        if late:
            time.sleep(PENALTY_S)
        self.last_end = time.perf_counter()
        self.last_thread = me
        self.last_handle = h
        return int(served * 1e9), (h + 1 if self.wrong_digest else h)


def probe(model, gaps=(0, GAP), rounds=6, seed=1, wrong_digest=False, **kw):
    engines = [FakeEngine(0, model, wrong_digest), FakeEngine(1, model, wrong_digest)]
    engines[0].peer, engines[1].peer = engines[1], engines[0]
    handles = [[0, 1, 2], [0, 1, 2]]
    refs = [[0, 1, 2], [0, 1, 2]]
    return wp.run(engines, handles, refs, gaps_ms=list(gaps), rounds=rounds, seed=seed, **kw)


def cell(rows, mode, engine, gap, prime=0, stats=False):
    (r,) = [r for r in rows if (r["mode"], r["engine"], r["gap_ms"], r.get("prime", 0), r.get("stats", False)) == (mode, engine, gap, prime, stats)]
    return r


def stats_probe(model, monkeypatch, rounds=6, **kw):
    """Run with two stats nodes; a read of node i touches engine i, as reading that engine's ane_stats would."""
    engines = [FakeEngine(0, model), FakeEngine(1, model)]
    engines[0].peer, engines[1].peer = engines[1], engines[0]
    monkeypatch.setattr(wp, "_read_stats", lambda path: setattr(engines[int(path)], "touched", time.perf_counter()))
    recs = wp.run(engines, [[0, 1, 2]] * 2, [[0, 1, 2]] * 2, gaps_ms=[0, GAP], rounds=rounds, seed=1, stats_paths=("0", "1"), **kw)
    return recs


def test_an_idle_engine_shows_in_every_submitter_mode_and_only_on_that_engine():
    rows = wp.analyze(probe("engine"))
    for mode in ("P", "W", "F"):
        assert cell(rows, mode, 1, GAP)["frac_gt100"] >= 0.8
        assert cell(rows, mode, 0, GAP)["frac_gt100"] <= NOISE
        assert cell(rows, mode, 1, 0)["frac_gt100"] <= NOISE


def test_a_new_threads_late_start_shows_only_in_the_fresh_thread_mode():
    rows = wp.analyze(probe("thread"))
    for engine in (0, 1):
        assert cell(rows, "F", engine, GAP)["frac_gt100"] >= 0.8
        assert cell(rows, "P", engine, GAP)["frac_gt100"] <= NOISE
        assert cell(rows, "W", engine, GAP)["frac_gt100"] <= NOISE
        assert cell(rows, "F", engine, 0)["frac_gt100"] <= NOISE


def test_the_cost_is_wall_minus_the_reply_and_only_the_first_call_carries_it():
    rows = wp.analyze(probe("engine"))
    c = cell(rows, "P", 1, GAP)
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
    assert cell(rows, "P", 1, 0)["frac_gt100"] <= NOISE


def test_a_busy_neighbor_shows_only_in_the_neighbor_mode_and_only_after_a_gap():
    rows = wp.analyze(probe("neighbor", modes=("P", "N")))
    for engine in (0, 1):
        assert cell(rows, "N", engine, GAP)["frac_gt100"] >= 0.8
        assert cell(rows, "P", engine, GAP)["frac_gt100"] <= NOISE
        assert cell(rows, "N", engine, 0)["frac_gt100"] <= NOISE


def test_the_neighbor_stops_before_the_burst_and_keeps_its_own_digest_check():
    class Bad(FakeEngine):
        def call(self, h):
            ns, d = super().call(h)
            return ns, d + (threading.current_thread().name == "wake-neighbor")
    engines = [FakeEngine(0, "engine"), Bad(1, "engine")]
    engines[0].peer, engines[1].peer = engines[1], engines[0]
    # engine 0's burst keeps engine 1 busy through the gap: its wrong digest must abort the run too
    with pytest.raises(RuntimeError, match="digest"):
        wp.run(engines, [[0, 1, 2]] * 2, [[0, 1, 2]] * 2, gaps_ms=[GAP], rounds=1, seed=1, modes=("N",))


def test_the_neighbor_is_idle_again_when_the_burst_starts():
    seen = []

    class Spy(FakeEngine):
        def call(self, h):
            seen.append((self.index, threading.current_thread().name))
            return super().call(h)
    engines = [Spy(0, "engine"), Spy(1, "engine")]
    engines[0].peer, engines[1].peer = engines[1], engines[0]
    recs = wp.run(engines, [[0, 1, 2]] * 2, [[0, 1, 2]] * 2, gaps_ms=[GAP], rounds=2, seed=1, modes=("N",))
    assert len(recs) == 4
    assert any(name == "wake-neighbor" for _, name in seen)
    # the last three calls of every cell are the burst, made by the main thread
    assert all(name != "wake-neighbor" for _, name in seen[-3:])


def test_a_pair_start_reports_the_cold_engines_cost_and_the_neighbors_own():
    rows = wp.analyze(probe("cold-engine", modes=("C", "R"), gaps=(GAP,)))
    for mode in ("C", "R"):
        for engine in (0, 1):
            r = cell(rows, mode, engine, GAP)
            assert r["frac_gt100"] >= 0.8        # the engine that was idle is late whichever thread starts first
            assert r["other_frac_gt100"] <= NOISE  # the warm neighbor, started with it, is not


def test_a_second_started_thread_is_late_in_both_orders_but_on_the_other_engine():
    rows = wp.analyze(probe("second-thread", modes=("C", "R"), gaps=(GAP,)))
    for engine in (0, 1):
        # C starts the cold engine's thread first, so the neighbor's thread is the second one; R the other way round
        assert cell(rows, "C", engine, GAP)["frac_gt100"] <= NOISE and cell(rows, "C", engine, GAP)["other_frac_gt100"] >= 0.8
        assert cell(rows, "R", engine, GAP)["frac_gt100"] >= 0.8 and cell(rows, "R", engine, GAP)["other_frac_gt100"] <= NOISE


def test_the_pair_runs_both_engines_calls_at_once_and_checks_both_digests():
    class Bad(FakeEngine):
        def call(self, h):
            ns, d = super().call(h)
            # in mode C the cold engine's thread is wake-pair-1 and the neighbor's wake-pair-2: engine 1 is wrong only as the neighbor
            return ns, d + (threading.current_thread().name.startswith("wake-pair-2") and self.index == 1)
    engines = [FakeEngine(0, "engine"), Bad(1, "engine")]
    engines[0].peer, engines[1].peer = engines[1], engines[0]
    with pytest.raises(RuntimeError, match="digest"):
        wp.run(engines, [[0, 1, 2]] * 2, [[0, 1, 2]] * 2, gaps_ms=[GAP], rounds=1, seed=1, modes=("C",))


def test_a_program_switch_after_a_gap_is_late_only_when_the_priming_call_was_another_program():
    rows = wp.analyze(probe("switch", modes=("P",), gaps=(0, GAP), primes=(0, -1)))
    for engine in (0, 1):
        assert cell(rows, "P", engine, GAP, prime=-1)["frac_gt100"] >= 0.8   # last call was handle 2, the burst starts with handle 0
        assert cell(rows, "P", engine, GAP, prime=0)["frac_gt100"] <= NOISE  # last call was handle 0 again
        assert cell(rows, "P", engine, 0, prime=-1)["frac_gt100"] <= NOISE   # no gap, no cost


def test_every_prime_is_a_cell_of_its_own_in_every_round():
    recs = probe("engine", modes=("P",), gaps=(0, GAP), primes=(0, -1), rounds=3)
    assert len(recs) == 3 * 1 * 2 * 2 * 2
    assert {r["prime"] for r in recs} == {0, -1}


def test_the_default_prime_is_the_first_handle_as_before():
    recs = probe("engine", modes=("P",), gaps=(0,), rounds=1)
    assert {r["prime"] for r in recs} == {0}


def test_the_summary_shows_the_prime_only_when_a_run_had_more_than_one():
    one = wp.summary(wp.analyze(probe("engine", modes=("P",), gaps=(0,), rounds=1)))
    two = wp.summary(wp.analyze(probe("engine", modes=("P",), gaps=(0,), rounds=1, primes=(0, -1))))
    assert "prime" not in one and "prime +0" in two and "prime -1" in two


def test_reading_the_stats_nodes_just_before_a_burst_is_a_factor_and_it_alone_makes_the_idle_engine_late(monkeypatch):
    rows = wp.analyze(stats_probe("stats", monkeypatch, modes=("P", "F", "R")))
    for mode in ("P", "F", "R"):
        for engine in (0, 1):
            assert cell(rows, mode, engine, GAP, stats=True)["frac_gt100"] >= 0.8
            assert cell(rows, mode, engine, GAP, stats=False)["frac_gt100"] <= NOISE
            assert cell(rows, mode, engine, 0, stats=True)["frac_gt100"] <= NOISE   # no idle, no cost


def test_without_stats_paths_there_is_one_stats_setting_and_nothing_is_read(monkeypatch):
    reads = []
    monkeypatch.setattr(wp, "_read_stats", lambda path: reads.append(path))
    recs = probe("engine", modes=("P",), gaps=(0,), rounds=2)
    assert {r["stats"] for r in recs} == {False} and reads == []


def test_the_stats_read_comes_after_the_gap_and_before_the_first_call_of_the_burst(monkeypatch):
    order = []

    class Spy(FakeEngine):
        def call(self, h):
            order.append(("call", self.index, threading.current_thread().name))
            return super().call(h)
    engines = [Spy(0, "engine"), Spy(1, "engine")]
    monkeypatch.setattr(wp, "_read_stats", lambda path: order.append(("stats", path)))
    wp.run(engines, [[0, 1, 2]] * 2, [[0, 1, 2]] * 2, gaps_ms=[GAP], rounds=1, seed=1, modes=("F",), stats_paths=("0", "1"))
    kinds = [o[0] for o in order]
    # per cell: prime call, then (stats stats)?, then the three burst calls; the stats reads of a stats cell sit right before its burst
    first_stats = kinds.index("stats")
    assert kinds[first_stats - 1] == "call" and kinds[first_stats:first_stats + 2] == ["stats", "stats"] and kinds[first_stats + 2] == "call"
    assert order[first_stats + 2][2].startswith("wake-")  # mode F: the burst's thread starts after the stats are read


def test_blocked_order_runs_every_round_of_a_cell_back_to_back_and_keeps_the_same_cells():
    key = lambda r: (r["mode"], r["engine"], r["gap_ms"], r["prime"], r["stats"])
    blocked = probe("engine", modes=("P", "F"), gaps=(0, GAP), rounds=4, blocked=True)
    shuffled = probe("engine", modes=("P", "F"), gaps=(0, GAP), rounds=4)
    assert sorted(map(key, blocked)) == sorted(map(key, shuffled)) and len(blocked) == 4 * 2 * 2 * 2
    seq = [key(r) for r in blocked]
    runs = [seq[i:i + 4] for i in range(0, len(seq), 4)]
    assert all(len(set(run)) == 1 for run in runs)                      # four consecutive records of one cell
    assert [r["round"] for r in blocked[:4]] == [0, 1, 2, 3]
    assert len({run[0] for run in runs}) == len(runs)                   # each cell once


def test_blocked_order_does_not_depend_on_the_seed_and_the_default_still_does():
    key = lambda rs: [(r["mode"], r["engine"], r["gap_ms"]) for r in rs]
    assert key(probe("engine", rounds=2, seed=1, blocked=True)) == key(probe("engine", rounds=2, seed=2, blocked=True))
    assert key(probe("engine", rounds=3, seed=1)) != key(probe("engine", rounds=3, seed=2))


def test_the_summary_shows_the_stats_setting_only_when_a_run_had_both(monkeypatch):
    two = wp.summary(wp.analyze(stats_probe("engine", monkeypatch, rounds=1, modes=("P",))))
    one = wp.summary(wp.analyze(probe("engine", modes=("P",), gaps=(0,), rounds=1)))
    assert "stats read" in two and "stats read" not in one


def test_the_summary_names_every_cell():
    text = wp.summary(wp.analyze(probe("engine")))
    assert text.count("\n") >= 11 and "engine 1" in text and f"gap {GAP}" in text
