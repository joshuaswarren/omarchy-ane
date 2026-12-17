"""tools/ane_companion_ab.py: ANE per-pass time under toggled companion load, on a fake clock and fake engine (no hardware)."""
import importlib.util
import time
import random
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
_spec = importlib.util.spec_from_file_location("ane_companion_ab", TOOLS / "ane_companion_ab.py")
ca = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ca)

MS = 1_000_000


class World:
    """One pass = one call of base_ns, scaled by the active condition's factor and by a drift that changes every block."""

    def __init__(self, factors, base_ns=300_000, drift=0.0, seed=1, ncond=3, noise=0.05):
        self.now, self.cond, self.f, self.base, self.ncond, self.noise = 0, None, factors, base_ns, ncond, noise
        self.rng = random.Random(seed)
        self.drift, self.calls, self.set_log = drift, 0, []
        self.block_scale = 1.0

    def clock(self):
        return self.now

    def set_cond(self, c):
        self.set_log.append(c)
        self.cond = c
        if c is not None and self.drift and (len(self.set_log) - 1) % self.ncond == 0:  # first window of a new block
            self.block_scale = 1.0 + self.rng.uniform(-self.drift, self.drift)

    def call_pass(self):
        ns = int(self.base * self.block_scale * self.f.get(self.cond, 1.0) * (1 + self.rng.uniform(-self.noise, self.noise)))
        self.now += ns
        self.calls += 1
        return [(ns, ns, 5)]


def trials(w, conds=("OFF", "E1", "SPIN"), blocks=12, window_s=0.025, **kw):
    return ca.run_companion_trials(w.call_pass, conds, w.set_cond, window_s, blocks, seed=3, clock=w.clock, **kw)


def test_every_block_is_a_permutation_of_the_conditions_and_the_schedule_is_seeded():
    s = ca.make_schedule(("OFF", "E1", "SPIN"), 20, seed=7)
    assert len(s) == 20 and all(sorted(b) == ["E1", "OFF", "SPIN"] for b in s)
    assert s == ca.make_schedule(("OFF", "E1", "SPIN"), 20, seed=7)
    assert s != ca.make_schedule(("OFF", "E1", "SPIN"), 20, seed=8)
    assert len({tuple(b) for b in s}) > 1


def test_the_run_sets_each_condition_before_its_window_and_always_clears_the_companion_at_the_end():
    w = World({})
    out = trials(w, blocks=3)
    assert len(out) == 9 and [o["cond"] for o in out] == [c for b in ca.make_schedule(("OFF", "E1", "SPIN"), 3, seed=3) for c in b]
    assert w.set_log[:-1] == [o["cond"] for o in out] and w.set_log[-1] is None
    assert all(abs(o["span_ns"] - 25 * MS) < 1 * MS for o in out)


def test_a_call_cap_aborts_and_the_companion_is_still_cleared():
    w = World({})
    with pytest.raises(ca.CompanionError, match="call cap"):
        trials(w, max_calls=100)
    assert w.set_log[-1] is None and w.calls <= 101


def test_a_digest_change_between_passes_aborts():
    w = World({})
    n = {"i": 0}

    def drifting():
        n["i"] += 1
        wall, dev, _ = w.call_pass()[0]
        return [(wall, dev, 5 if n["i"] < 200 else 6)]
    with pytest.raises(ca.CompanionError, match="digest"):
        ca.run_companion_trials(drifting, ("OFF", "E1"), w.set_cond, 0.025, 12, seed=3, clock=w.clock)
    assert w.set_log[-1] is None


def test_a_real_5_percent_speedup_shows_in_the_paired_ratio_and_a_null_condition_does_not():
    w = World({"E1": 0.95}, drift=0.3)
    a = ca.analyze(trials(w, blocks=30))
    assert a["E1"]["median_ratio"] == pytest.approx(0.95, abs=0.005)
    assert a["E1"]["share_below_off"] == 1.0 and a["E1"]["sign_p"] < 0.001
    assert a["SPIN"]["median_ratio"] == pytest.approx(1.0, abs=0.005)
    assert 0.2 < a["SPIN"]["share_below_off"] < 0.8


def test_the_paired_ratio_recovers_a_10_percent_effect_under_30_percent_drift_between_blocks():
    w = World({"E1": 0.9}, drift=0.3)
    arms = trials(w, blocks=30)
    offs = [o["median_ns"] for o in arms if o["cond"] == "OFF"]
    assert max(offs) / min(offs) > 1.3  # the drift is real: OFF windows alone span more than 30%
    assert ca.analyze(arms)["E1"]["median_ratio"] == pytest.approx(0.9, abs=0.005)


def test_sign_test_p_values():
    assert ca.sign_test_p(10, 10) == pytest.approx(2 / 1024)
    assert ca.sign_test_p(5, 10) == pytest.approx(1.0)
    assert ca.sign_test_p(0, 0) == 1.0


class TimeWorld(World):
    """A condition that speeds passes up by 10% only during the first `lock_ms` of its window (a time-locked effect)."""

    def __init__(self, cond, lock_ms, **kw):
        super().__init__({}, noise=0.02, **kw)
        self.target, self.lock_ns, self.win_start = cond, lock_ms * MS, 0

    def set_cond(self, c):
        super().set_cond(c)
        self.win_start = self.now

    def call_pass(self):
        mult = 0.9 if (self.cond == self.target and self.now - self.win_start < self.lock_ns) else 1.0
        self.f = {self.target: mult}
        return super().call_pass()


def test_each_window_records_the_start_offset_of_every_pass():
    w = World({})
    win = trials(w, blocks=1)[0]
    assert len(win["offset_ns"]) == win["n_pass"] and win["offset_ns"][0] == 0
    assert win["offset_ns"] == sorted(win["offset_ns"]) and win["offset_ns"][-1] < 25 * MS


def test_the_timecourse_finds_a_time_locked_effect_in_the_first_bin_only():
    w = TimeWorld("P1", lock_ms=5)
    arms = ca.run_companion_trials(w.call_pass, ("OFF", "P1"), w.set_cond, 0.025, 60, seed=3, clock=w.clock)
    tc = ca.timecourse(arms, ((0, 5), (5, 12), (12, 25)))
    assert tc["P1"][0]["median"] == pytest.approx(0.9, abs=0.01)
    assert tc["P1"][1]["median"] == pytest.approx(1.0, abs=0.01) and tc["P1"][2]["median"] == pytest.approx(1.0, abs=0.01)


def test_a_null_condition_in_the_schedule_is_a_free_control_near_one():
    w = World({"E1": 0.9})
    a = ca.analyze(trials(w, conds=("OFF", "NULL", "E1"), blocks=40))
    assert a["NULL"]["median_ratio"] == pytest.approx(1.0, abs=0.005) and a["E1"]["median_ratio"] == pytest.approx(0.9, abs=0.005)


def _poll(fn, timeout=2.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.005)
    return fn()


def test_a_pulse_condition_runs_exactly_k_passes_once_per_window_and_c1_runs_one_call():
    passes, calls = [], []
    comp = ca.Companions(("OFF", "P3", "C1"), {}, engine1_pass=lambda: passes.append(1), engine1_call=lambda: calls.append(1))
    try:
        comp.set_cond("P3")
        assert _poll(lambda: len(passes) == 3)
        time.sleep(0.1)
        assert len(passes) == 3  # not repeated inside the same window
        comp.set_cond("P3")      # a new window of the same condition pulses again
        assert _poll(lambda: len(passes) == 6)
        comp.set_cond("C1")
        assert _poll(lambda: len(calls) == 1)
        time.sleep(0.1)
        assert len(calls) == 1 and len(passes) == 6
        comp.set_cond("OFF")
        time.sleep(0.1)
        assert len(passes) == 6 and len(calls) == 1
    finally:
        comp.close()


def test_mem_condition_grammar():
    assert ca.parse_mem("MEM") == (4096, 0.0, None, None)
    assert ca.parse_mem("MEM64") == (64, 0.0, None, None)
    assert ca.parse_mem("MEM65536") == (65536, 0.0, None, None)
    assert ca.parse_mem("MEM4096_s5") == (4096, 0.005, None, None)
    assert ca.parse_mem("MEM4096@3") == (4096, 0.0, 3, None)
    assert ca.parse_mem("MEM64_s2@7") == (64, 0.002, 7, None)
    assert ca.parse_mem("MEM64_p10_90") == (64, 0.0, None, (0.010, 0.090))
    assert ca.parse_mem("MEM64_p50_50@3") == (64, 0.0, 3, (0.050, 0.050))
    for bad in ("SPIN", "E1", "MEMx", "MEM_s", "MEM0", "NULL", "MEM64_p10", "MEM64_p0_10", "MEM64_p10_0"):
        assert ca.parse_mem(bad) is None


def test_pulse_phase_alternates_on_and_off_from_the_start_of_the_window():
    assert ca.pulse_phase(0.0, 0.010, 0.090) == "on" and ca.pulse_phase(0.0099, 0.010, 0.090) == "on"
    assert ca.pulse_phase(0.010, 0.010, 0.090) == "off" and ca.pulse_phase(0.0999, 0.010, 0.090) == "off"
    assert ca.pulse_phase(0.100, 0.010, 0.090) == "on" and ca.pulse_phase(0.215, 0.010, 0.090) == "off"


def test_every_mem_condition_gets_its_own_process_with_its_own_cpu_and_size(monkeypatch):
    started, cpus_seen = [], []

    class FakeProc:
        def __init__(self, target, args, daemon):
            started.append(args[:4]); cpus_seen.append(args[4])

        def start(self):
            pass

        def join(self, timeout=None):
            pass

    class FakeEvent:
        def set(self):
            pass

        def clear(self):
            pass

    monkeypatch.setattr(ca.multiprocessing, "Process", FakeProc)
    monkeypatch.setattr(ca.multiprocessing, "Event", FakeEvent)
    comp = ca.Companions(("OFF", "MEM64", "MEM4096@3", "MEM4096_s5", "MEM64_p10_90", "SPIN"), {"MEM": 9, "SPIN": 10})
    assert sorted(started, key=str) == sorted([("MEM", 64, 0.0, None), ("MEM", 4096, 0.0, None), ("MEM", 4096, 0.005, None), ("SPIN", None, 0.0, None), ("MEM", 64, 0.0, (0.010, 0.090))], key=str)
    assert sorted(cpus_seen, key=str) == sorted([9, 3, 9, 9, 10], key=str)
    assert set(comp.events) == {"MEM64", "MEM4096@3", "MEM4096_s5", "MEM64_p10_90", "SPIN"}


def test_a_memory_step_copies_then_sleeps_only_when_asked_to():
    src, dst, naps = bytearray(b"\x07" * 64), bytearray(64), []
    ca.mem_step(dst, src, 0.0, sleep=naps.append)
    assert dst == src and naps == []
    ca.mem_step(dst, src, 0.005, sleep=naps.append)
    assert naps == [0.005]


def test_a_dual_pass_runs_both_engines_at_once_and_returns_one_pass_with_both_digests():
    def slow(nap, digest):
        def one():
            time.sleep(nap)
            return [(int(nap * 1e9), int(nap * 1e9), digest)]
        return one
    dual, stop = ca.make_dual_pass(slow(0.03, 0b0101), slow(0.03, 0b0011))
    try:
        t0 = time.perf_counter()
        res = dual()
        took = time.perf_counter() - t0
    finally:
        stop()
    assert took < 0.05  # two 30 ms passes ran concurrently, not one after the other
    assert len(res) == 1 and res[0][2] == 0b0110  # one pseudo-call, xor of both digests
    assert res[0][0] >= 0.03e9 * 0.9


def test_a_dual_pass_can_run_many_times_and_an_error_in_the_helper_surfaces():
    calls = {"n": 0}

    def p0():
        return [(1000, 1000, 1)]

    def p1():
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("engine 1 failed")
        return [(1000, 1000, 2)]
    dual, stop = ca.make_dual_pass(p0, p1)
    try:
        assert dual()[0][2] == 3 and dual()[0][2] == 3
        with pytest.raises(RuntimeError, match="engine 1 failed"):
            dual()
    finally:
        stop()


def test_the_call_cap_counts_real_calls_in_dual_mode():
    assert ca.pass_cap("single", 45000, 8) == 45000   # a pass reports its 8 calls itself
    assert ca.pass_cap("dual", 45000, 8) == 45000 // 16  # a dual pass is one pseudo-call but 16 real calls


def test_throughput_ratio_counts_passes_per_window_against_the_off_window_of_the_block():
    w = World({"E1": 0.8}, noise=0.0)
    a = ca.analyze(trials(w, blocks=10))
    assert a["E1"]["median_throughput_ratio"] == pytest.approx(1 / 0.8, abs=0.02)
    assert a["SPIN"]["median_throughput_ratio"] == pytest.approx(1.0, abs=0.02)


def test_a_companion_without_a_pulse_always_runs_and_one_with_a_pulse_follows_its_phases():
    assert all(ca.should_run(None, e) for e in (0.0, 0.05, 3.0))
    assert ca.should_run((0.010, 0.090), 0.005) and not ca.should_run((0.010, 0.090), 0.05) and ca.should_run((0.010, 0.090), 0.101)
