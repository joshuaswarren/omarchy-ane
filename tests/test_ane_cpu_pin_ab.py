"""tools/ane_cpu_pin_ab.py: per-call ANE latency by the CPU cluster the submitting thread runs on, on a fake scheduler and engine."""
import importlib.util
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
_spec = importlib.util.spec_from_file_location("ane_cpu_pin_ab", TOOLS / "ane_cpu_pin_ab.py")
pin = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pin)

FAST_CPUS = {0, 7, 8, 9, 10, 11}
SLOW_CPUS = {1, 2, 3, 4, 5, 6}
CLUSTERS = {"fast": sorted(FAST_CPUS), "slow": sorted(SLOW_CPUS)}


class World:
    """One call costs fast_ns on a FAST cpu, slow_ns on a SLOW one. Unpinned, the thread moves to the next cpu every move_ms."""

    def __init__(self, fast_ns=280_000, slow_ns=350_000, move_ms=100, ignore_pin=False):
        self.now, self.fast, self.slow, self.move_ns = 0, fast_ns, slow_ns, move_ms * 1_000_000
        self.pinned, self.ignore_pin, self.calls = None, ignore_pin, 0
        self.set_log = []

    def clock(self):
        return self.now

    def set_cpu(self, cpu):
        self.set_log.append(cpu)
        self.pinned = cpu

    def get_cpu(self):
        if self.pinned is not None and not self.ignore_pin:
            return self.pinned
        return (self.now // self.move_ns * 5) % 12

    def call_pass(self):
        cpu = self.get_cpu()
        ns = self.fast if cpu in FAST_CPUS else self.slow
        self.now += ns
        self.calls += 1
        return [(ns, ns, 9)]


def go(w, schedule, arm_s=0.25, max_calls=10 ** 6, call_pass=None):
    return pin.run_pin_trials(call_pass or w.call_pass, schedule, arm_s, set_cpu=w.set_cpu, get_cpu=w.get_cpu, clock=w.clock, max_calls=max_calls)


def test_every_pinned_call_ran_on_the_pinned_cpu_and_the_cpu_is_recorded():
    w = World()
    arms = go(w, [("F", 8), ("S", 2)])
    assert [a["label"] for a in arms] == ["F", "S"]
    assert set(arms[0]["cpu"]) == {8} and set(arms[1]["cpu"]) == {2}
    assert len(arms[0]["wall_ns"]) == len(arms[0]["cpu"]) > 100


def test_an_unpinned_arm_sees_many_cpus_and_analysis_splits_it_by_cluster():
    w = World()
    arms = go(w, [("U", None)], arm_s=1.5)
    assert len(set(arms[0]["cpu"])) > 3
    by = pin.by_cluster(arms[0], CLUSTERS)
    assert by["fast"]["median_ns"] == 280_000 and by["slow"]["median_ns"] == 350_000
    assert by["fast"]["n"] + by["slow"]["n"] + by["moved"]["n"] == len(arms[0]["wall_ns"])
    assert 5 <= by["moved"]["n"] <= 16  # one pass per 100 ms move


def test_pinned_arms_give_the_cluster_ratio():
    w = World()
    arms = go(w, [("F", 8), ("S", 2), ("S", 5), ("F", 10)] * 3)
    a = pin.analyze(arms)
    assert a["F"]["median_ns"] == 280_000 and a["S"]["median_ns"] == 350_000
    assert a["S_over_F_pct"] == pytest.approx(25.0, abs=0.01)
    assert a["pin_held"] == 1.0


def test_a_pin_the_kernel_does_not_honour_aborts_the_run():
    w = World(ignore_pin=True)
    with pytest.raises(pin.PinError, match="pin"):
        go(w, [("F", 8), ("S", 2)])


def test_affinity_is_restored_even_when_the_run_aborts():
    w = World()
    with pytest.raises(pin.PinError, match="call cap"):
        go(w, [("F", 8), ("S", 2)], max_calls=50)
    assert w.set_log[-1] is None and w.calls <= 51


def test_a_digest_change_aborts():
    w = World()
    n = {"i": 0}

    def drifting():
        n["i"] += 1
        wall, dev, _ = w.call_pass()[0]
        return [(wall, dev, 9 if n["i"] < 30 else 10)]
    with pytest.raises(pin.PinError, match="digest"):
        go(w, [("F", 8)], call_pass=drifting)


def test_a_schedule_entry_can_name_its_own_arm_length():
    w = World(move_ms=10 ** 6)
    arms = go(w, [("U", None, 1.0), ("F", 8)], arm_s=0.25)
    assert len(arms[0]["wall_ns"]) > 3 * len(arms[1]["wall_ns"])
