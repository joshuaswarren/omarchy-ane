"""tools/ane_gap_response.py: per-call latency after an idle gap, on fake clocks and fake engines (no hardware)."""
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


class FakeWorld:
    """A clock the fake engine and the fake sleep both advance. After an idle gap of at least cold_gap_s the engine is slow
    (slow_ns per call) until it has been busy for warm_ms, then fast (fast_ns)."""

    def __init__(self, fast_ns=300_000, slow_ns=350_000, warm_ms=300, cold_gap_s=1.0):
        self.now = 0
        self.fast, self.slow, self.warm_ms, self.cold_gap_s = fast_ns, slow_ns, warm_ms, cold_gap_s
        self.busy_since = 0
        self.last_end = -10 ** 15
        self.calls = 0

    def clock(self):
        return self.now

    def sleep(self, s):
        self.now += int(s * 1e9)

    def one_call(self):
        if self.now - self.last_end >= self.cold_gap_s * 1e9:
            self.busy_since = self.now
        slow = (self.now - self.busy_since) < self.warm_ms * MS
        ns = self.slow if slow else self.fast
        self.now += ns
        self.last_end = self.now
        self.calls += 1
        return ns

    def call_pass(self):
        return [(self.one_call(),) * 2 + (7,)]  # (wall_ns, dev_ns, digest), one call per pass


def run(world, gaps=(2.0, 0.1), burst_s=0.8, max_calls=10 ** 6):
    return gap.run_gap_trials(world.call_pass, gaps, burst_s, sleep=world.sleep, clock=world.clock, max_calls=max_calls)


def test_each_burst_follows_its_gap_and_runs_for_the_burst_time():
    w = FakeWorld()
    out = run(w, gaps=(2.0, 0.1), burst_s=0.5)
    assert [b["gap_s"] for b in out] == [2.0, 0.1]
    for b in out:
        span = (b["offset_ns"][-1] - b["offset_ns"][0]) / 1e9
        assert 0.49 <= span + 300e-6 <= 0.52
        assert b["offset_ns"][0] == 0
    assert out[0]["offset_ns"] == sorted(out[0]["offset_ns"])


def test_cold_start_is_slower_in_the_first_window_and_the_analysis_says_so():
    w = FakeWorld()
    cold, warm = run(w, gaps=(2.0, 0.1))
    a_cold, a_warm = gap.analyze(cold), gap.analyze(warm)
    assert a_cold["windows"][0]["excess_pct"] == pytest.approx(100 * (350 / 300 - 1), abs=0.5)
    assert a_cold["windows"][3]["excess_pct"] == pytest.approx(0, abs=0.5)
    assert a_cold["settle_ms"] == pytest.approx(300, abs=15)
    assert a_warm["windows"][0]["excess_pct"] == pytest.approx(0, abs=0.5)
    assert a_warm["settle_ms"] == 0


def test_a_flat_burst_has_zero_excess_and_zero_settle():
    w = FakeWorld(slow_ns=300_000)
    [b] = run(w, gaps=(2.0,))
    a = gap.analyze(b)
    assert all(abs(x["excess_pct"]) < 0.1 for x in a["windows"]) and a["settle_ms"] == 0


def test_call_cap_aborts_before_running_more_calls():
    w = FakeWorld()
    with pytest.raises(gap.GapError, match="call cap"):
        run(w, gaps=(2.0, 2.0, 2.0), burst_s=0.8, max_calls=500)
    assert w.calls <= 501


def test_a_digest_that_changes_between_passes_aborts():
    w = FakeWorld()
    state = {"n": 0}

    def drifting():
        state["n"] += 1
        wall, dev, _ = w.call_pass()[0]
        return [(wall, dev, 7 if state["n"] < 50 else 8)]
    with pytest.raises(gap.GapError, match="digest"):
        gap.run_gap_trials(drifting, (2.0,), 0.5, sleep=w.sleep, clock=w.clock, max_calls=10 ** 6)


def test_settle_ignores_a_single_late_outlier():
    calls = [300_000] * 600
    calls[400] = 900_000
    b = {"gap_s": 1.0, "offset_ns": [i * 300_000 for i in range(600)], "wall_ns": calls, "dev_ns": calls, "busy_ns": 0, "jobs": 0}
    assert gap.analyze(b)["settle_ms"] == 0


def test_windows_are_relative_to_the_burst_start():
    n = 2000
    off = [i * 300_000 for i in range(n)]
    wall = [400_000 if o < 50 * MS else 300_000 for o in off]
    b = {"gap_s": 5.0, "offset_ns": off, "wall_ns": wall, "dev_ns": wall, "busy_ns": 0, "jobs": 0}
    w = gap.analyze(b)["windows"]
    assert w[0]["excess_pct"] == pytest.approx(100 / 3, abs=0.5) and w[1]["excess_pct"] == pytest.approx(0, abs=0.5)


def test_baseline_is_the_last_quarter_even_when_most_of_the_burst_is_slow():
    w = FakeWorld(warm_ms=600)  # slow for 600 of 800 ms
    [b] = run(w, gaps=(2.0,), burst_s=0.8)
    a = gap.analyze(b)
    assert a["final_ns"] == 300_000
    assert a["windows"][0]["excess_pct"] == pytest.approx(100 * (350 / 300 - 1), abs=0.5)
    assert a["settle_ms"] == pytest.approx(600, abs=15)


def test_no_lock_never_opens_the_lock_file(tmp_path):
    lock = tmp_path / "ane-run.lock"
    assert gap.take_lock(True, held=lambda: None, lock_path=str(lock)) is None
    assert not lock.exists()


def test_a_lock_held_on_an_inherited_fd_is_not_taken_again(tmp_path):
    lock = tmp_path / "ane-run.lock"
    assert gap.take_lock(False, held=lambda: 7, lock_path=str(lock)) is None
    assert not lock.exists()


def test_an_unguarded_run_takes_the_lock_and_a_second_taker_would_block(tmp_path):
    import fcntl
    lock = tmp_path / "ane-run.lock"
    f = gap.take_lock(False, held=lambda: None, lock_path=str(lock))
    try:
        assert f is not None
        with open(lock, "w") as g, pytest.raises(BlockingIOError):
            fcntl.flock(g, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        f.close()


def test_pinned_sets_one_cpu_and_restores_the_original_mask_even_on_error():
    log = []
    orig = {2, 3, 4}

    def set_aff(pid, cpus):
        log.append(set(cpus))

    with pytest.raises(RuntimeError):
        with gap.pinned(5, set_aff=set_aff, get_aff=lambda pid: orig):
            assert log == [{5}]
            raise RuntimeError("boom")
    assert log == [{5}, orig]


def test_pinned_none_does_not_touch_affinity():
    def boom(*a):
        raise AssertionError("touched")
    with gap.pinned(None, set_aff=boom, get_aff=boom):
        pass


def test_settle_is_zero_for_a_flat_burst_whose_passes_alternate_two_programs():
    # one pass = a 160 us call then a 220 us call; a rolling median over an odd number of calls would swing by more than 3%
    n = 4000
    wall = [160_000 if i % 2 == 0 else 220_000 for i in range(n)]
    off, t = [], 0
    for w in wall:
        off.append(t)
        t += w
    b = {"gap_s": 1.0, "offset_ns": off, "wall_ns": wall, "dev_ns": wall, "busy_ns": 0, "jobs": 0, "per_pass": 2}
    assert gap.analyze(b)["settle_ms"] == 0
    assert gap.analyze(b, per_pass=2)["settle_ms"] == 0


def test_settle_still_finds_a_slow_start_with_alternating_programs():
    n = 4000
    wall = [160_000 if i % 2 == 0 else 220_000 for i in range(n)]
    off, t = [], 0
    for w in wall:
        off.append(t)
        t += w
    slow = [w * 1.2 if o < 200 * MS else w for o, w in zip(off, wall)]
    b = {"gap_s": 1.0, "offset_ns": off, "wall_ns": slow, "dev_ns": slow, "busy_ns": 0, "jobs": 0, "per_pass": 2}
    assert gap.analyze(b)["settle_ms"] == pytest.approx(200, abs=25)


def test_a_single_slow_patch_late_in_a_flat_burst_does_not_move_the_settle_time():
    # 300 us calls for 800 ms with one 8 ms patch at +20% at 700 ms: the burst never had a slow start
    off, wall, t = [], [], 0
    while t < 800 * MS:
        off.append(t)
        w = 360_000 if 700 * MS <= t < 708 * MS else 300_000
        wall.append(w)
        t += w
    b = {"gap_s": 1.0, "offset_ns": off, "wall_ns": wall, "dev_ns": wall, "busy_ns": 0, "jobs": 0}
    assert gap.analyze(b)["settle_ms"] == 0


def test_analyze_refuses_a_burst_without_one_whole_pass():
    # A truncated or stale burst (fewer walls than calls_per_pass, or
    # none) used to die on po[-1] with IndexError; a zeroed burst
    # ZeroDivisionError'd on med / final. Both must refuse like the
    # module's other malformed inputs.
    for walls, offs, pp in (([], [], 4), ([5], [0], 4)):
        b = {"gap_s": 1.0, "offset_ns": offs, "wall_ns": walls,
             "dev_ns": walls, "busy_ns": 0, "jobs": 0, "per_pass": pp}
        with pytest.raises(gap.GapError):
            gap.analyze(b)
    z = [0, 0]
    b = {"gap_s": 1.0, "offset_ns": [0, 1], "wall_ns": z,
         "dev_ns": z, "busy_ns": 0, "jobs": 0, "per_pass": 1}
    with pytest.raises(gap.GapError):
        gap.analyze(b)


def _burst(**over):
    b = {"gap_s": 1.0, "offset_ns": [0, 300_000, 600_000, 900_000], "wall_ns": [300_000] * 4,
         "dev_ns": [300_000] * 4, "busy_ns": 0, "jobs": 0, "per_pass": 1}
    b.update(over)
    return b


def test_analyze_refuses_non_numeric_and_non_finite_walls():
    # A NaN wall poisoned medians silently: "nan" excess printed instead of a refusal.
    # A string wall died inside sum(). Both are malformed receipt fields now.
    for walls in ([float("nan")] * 4, [float("inf")] * 4, ["x"] * 4, "notalist"):
        with pytest.raises(gap.GapError):
            gap.analyze(_burst(wall_ns=walls))


def test_analyze_refuses_offsets_too_short_for_the_passes():
    # offs[i * pp] died with IndexError when offset_ns stopped early.
    with pytest.raises(gap.GapError, match="offsets"):
        gap.analyze(_burst(offset_ns=[0]))


def test_analyze_and_summarize_refuse_whole_numbers_past_the_float_range():
    # A JSON int has no size limit: 10**400 parses fine but math.isfinite and
    # float() both raise OverflowError on it, so each field used to traceback.
    huge = 10 ** 400
    for b in (_burst(wall_ns=[huge] * 4), _burst(offset_ns=[huge] * 4),
              _burst(gap_s=huge), _burst(jobs=huge), _burst(busy_ns=huge, jobs=4)):
        with pytest.raises(gap.GapError):
            gap.analyze(b)
    meta = {"backend": "resident", "burst_s": huge, "calls_per_pass": 1, "gaps_s": [1.0]}
    with pytest.raises(gap.GapError):
        gap.summarize({"meta": meta, "bursts": [_burst()]})


def test_analyze_refuses_bursts_that_are_not_whole_objects():
    for b in (None, [], "x", _burst(gap_s="soon"), _burst(gap_s=float("nan")),
              _burst(per_pass=0.5), _burst(per_pass="1"), _burst(jobs="many"),
              _burst(busy_ns=None, jobs=4)):
        with pytest.raises(gap.GapError):
            gap.analyze(b)


def test_summarize_refuses_receipts_without_the_meta_and_bursts_envelope():
    good_meta = {"backend": "resident", "burst_s": 0.8, "calls_per_pass": 1, "gaps_s": [1.0]}
    b = _burst()
    assert gap.summarize({"meta": good_meta, "bursts": [b]})  # the tool's own shape still summarizes
    for result in (None, [], "x", {"bursts": [b]}, {"meta": {}, "bursts": [b]},
                   {"meta": dict(good_meta, calls_per_pass="1"), "bursts": [b]},
                   {"meta": good_meta, "bursts": "none"}, {"meta": good_meta, "bursts": [None]},
                   {"meta": good_meta, "bursts": [_burst(offset_ns=[])]}):
        with pytest.raises(gap.GapError):
            gap.summarize(result)


def test_cluster_view_refuses_malformed_pass_cpu_and_clusters():
    b = _burst(pass_cpu=[0, 1, 0, 1])
    assert gap.cluster_view(b, {"fast": [0], "slow": [1]})
    for cpus, clusters in (("0,1", {"fast": [0]}), ([0, "x"], {"fast": [0]}),
                           ([0, 1, 0, 1], "fast"), ([0, 1, 0, 1], {"fast": "0"}),
                           ([0, 1, 0, 1], {"fast": [0]}), ([0, 1, 0, 1], {"big": [0], "little": [1]})):
        with pytest.raises(gap.GapError):
            gap.cluster_view(_burst(pass_cpu=cpus), clusters)


def test_cluster_view_reports_no_ratio_when_a_fast_window_median_is_zero():
    # A window whose fast passes all carry wall 0 has no over-fast ratio: it died in the
    # percentage, now it reads None like a window with no fast pass at all.
    v = gap.cluster_view(_burst(pass_cpu=[0, 1, 0, 1], wall_ns=[0] * 4), {"fast": [0], "slow": [1]})
    assert all(w["slow_over_fast_pct"] is None for w in v)


def test_summarize_cli_refuses_malformed_files_without_a_traceback(tmp_path, monkeypatch, capsys):
    for payload in ("{not json", '{"meta": {}, "bursts": []}'):
        f = tmp_path / "receipt.json"
        f.write_text(payload)
        monkeypatch.setattr(sys, "argv", ["ane_gap_response.py", "--summarize", str(f)])
        with pytest.raises(SystemExit) as e:
            gap.main()
        assert e.value.code == 2
        assert "refused" in capsys.readouterr().err
