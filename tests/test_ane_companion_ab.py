"""tools/ane_companion_ab.py: ANE per-pass time under toggled companion load, on a fake clock and fake engine (no hardware)."""
import importlib.util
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
