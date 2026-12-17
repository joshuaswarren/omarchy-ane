"""tools/ane_gap_response.py: which CPU cluster the passes of each window after a gap ran on (fake clock, fake scheduler)."""
import importlib.util
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
_spec = importlib.util.spec_from_file_location("ane_gap_response", TOOLS / "ane_gap_response.py")
gap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gap)

MS = 1_000_000
CLUSTERS = {"fast": [4, 5, 6, 7], "slow": [0, 1, 2, 3]}


class World:
    """After each sleep the thread wakes on a slow-cluster CPU and moves to a fast one move_ms later; a call costs 160 us on a
    fast CPU and 160 us * (1 + penalty) on a slow one."""

    def __init__(self, move_ms=100, penalty=0.17, wake_cpu_slow=True):
        self.now, self.t_wake, self.move_ns, self.pen, self.slow_wake = 0, 0, move_ms * MS, penalty, wake_cpu_slow

    def clock(self):
        return self.now

    def sleep(self, s):
        self.now += int(s * 1e9)
        self.t_wake = self.now

    def cpu(self):
        slow = self.slow_wake and (self.now - self.t_wake) < self.move_ns
        return 2 if slow else 5

    def call_pass(self):
        ns = int(160_000 * (1 + (self.pen if self.cpu() == 2 else 0)))
        self.now += ns
        return [(ns, ns, 1)]


def burst(w, **kw):
    return gap.run_gap_trials(w.call_pass, (2.0,), 0.8, sleep=w.sleep, clock=w.clock, get_cpu=w.get_cpu if hasattr(w, "get_cpu") else w.cpu, **kw)[0]


def test_each_pass_records_the_cpu_it_ran_on_and_unrecorded_runs_have_no_cpu_field():
    w = World()
    b = burst(w)
    assert len(b["pass_cpu"]) == len(b["wall_ns"])  # one call per pass here
    assert b["pass_cpu"][0] == 2 and b["pass_cpu"][-1] == 5
    w2 = World()
    plain = gap.run_gap_trials(w2.call_pass, (2.0,), 0.8, sleep=w2.sleep, clock=w2.clock)[0]
    assert "pass_cpu" not in plain


def test_the_view_shows_the_slow_cluster_at_the_start_and_the_fast_one_at_the_end():
    w = World()
    v = gap.cluster_view(burst(w), CLUSTERS)
    assert v[0]["share"]["slow"] > 0.95 and v[0]["share"]["fast"] < 0.05           # 0-50 ms
    # 50-200 ms: the move is at 100 ms; by passes, 50 ms of 187 us passes against 100 ms of 160 us passes
    assert v[1]["share"]["slow"] == pytest.approx((50 / 0.187) / (50 / 0.187 + 100 / 0.16), abs=0.01)
    assert v[3]["share"]["fast"] == 1.0                                            # 400-800 ms


def test_the_view_gives_the_median_pass_per_cluster_and_the_excess_of_the_slow_one():
    w = World()
    v = gap.cluster_view(burst(w), CLUSTERS)
    assert v[1]["median_ns"]["fast"] == 160_000 and v[1]["median_ns"]["slow"] == pytest.approx(160_000 * 1.17, abs=1)
    assert v[1]["slow_over_fast_pct"] == pytest.approx(17.0, abs=0.1)
    assert v[3]["slow_over_fast_pct"] is None  # no slow-cluster passes late in the burst


def test_a_pass_whose_cpu_changed_during_it_is_counted_as_moved_not_as_either_cluster():
    cpus = iter([2, 5, 5, 5])  # before, after of one pass, then before, after of the next: 2 -> 5, then 5 -> 5
    w = World()
    b = gap.run_gap_trials(w.call_pass, (0.0,), 0.0003, sleep=w.sleep, clock=w.clock, get_cpu=lambda: next(cpus))[0]
    assert b["pass_cpu"][0] == -1
    v = gap.cluster_view(b, CLUSTERS)
    assert v[0]["share"]["moved"] > 0


def test_no_slow_wake_means_all_windows_on_the_fast_cluster():
    w = World(wake_cpu_slow=False)
    v = gap.cluster_view(burst(w), CLUSTERS)
    assert all(x["share"]["fast"] == 1.0 for x in v)
