"""tools/ane_level_trace.py: the per-pass level of an ANE stream against slow sensors, on a fake clock and a fake sysfs tree."""
import importlib.util
import json
import random
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
_spec = importlib.util.spec_from_file_location("ane_level_trace", TOOLS / "ane_level_trace.py")
lt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lt)

S = 1_000_000_000
K = 8  # calls per pass


class Fake:
    """A stream whose call time follows level(now_s) in microseconds; every call returns the same digest unless told not to."""

    def __init__(self, level, dev_share=0.9, digest=7, flip_at=None):
        self.now, self.level, self.share, self.digest, self.flip_at, self.n = 0, level, dev_share, digest, flip_at, 0
        if not callable(dev_share):
            self.share = lambda us: dev_share
        else:
            self.share = dev_share

    def clock(self):
        return self.now

    def call_pass(self):
        us = self.level(self.now / S)
        self.n += 1
        dg = self.digest if self.flip_at is None or self.n < self.flip_at else self.digest ^ 1
        out = [(int(us * 1000), int(us * 1000 * self.share(us)), dg) for _ in range(K)]
        self.now += sum(w for w, _, _ in out)
        return out


def trace(level, seconds=60, **kw):
    f = Fake(level, **kw)
    return lt.record(f.call_pass, seconds, 10**9, clock=f.clock)


def test_record_runs_for_the_duration_and_keeps_every_pass():
    t = trace(lambda s: 300.0, seconds=2)
    assert t["calls_per_pass"] == K and not t["truncated"]
    assert 2 * S <= t["passes"][-1][0] + t["passes"][-1][1] <= 2 * S + 3_000_000
    assert len(t["passes"]) == pytest.approx(2 * S / (K * 300_000), abs=2)
    t0, wall, dev = t["passes"][0]
    assert wall == K * 300_000 and dev == int(K * 300_000 * 0.9)


def test_record_refuses_a_changed_digest():
    f = Fake(lambda s: 300.0, flip_at=50)
    with pytest.raises(lt.LevelError, match="digest"):
        lt.record(f.call_pass, 5, 10**9, clock=f.clock)


def test_record_stops_at_the_call_cap_and_says_so():
    t = trace(lambda s: 300.0, seconds=60)
    f = Fake(lambda s: 300.0)
    capped = lt.record(f.call_pass, 60, 80, clock=f.clock)
    assert capped["truncated"] and len(capped["passes"]) == 80 // K
    assert not t["truncated"]


def two_level(s):
    return 355.0 if int(s // 10) % 2 == 0 else 285.0


def test_windows_give_the_per_call_median_and_drop_the_first_and_last_partial_window():
    t = trace(two_level, seconds=35)
    w = lt.pass_windows(t, 1.0)
    assert len(w) == 33 and w[0]["i"] == 1 and w[-1]["i"] == 33  # windows 0..34 recorded; the first and the last (partial) dropped
    assert w[0]["wall_us"] == pytest.approx(355.0, abs=0.5) and w[0]["dev_us"] == pytest.approx(355 * 0.9, abs=0.5)
    assert any(x["wall_us"] == pytest.approx(285.0, abs=0.5) for x in w)
    assert all(x["n"] > 0 for x in w)


def test_two_levels_splits_a_bimodal_series_and_refuses_a_unimodal_one():
    w = [{"wall_us": 355.0 + (i % 3)} for i in range(20)] + [{"wall_us": 285.0 + (i % 3)} for i in range(30)]
    r = lt.two_levels([x["wall_us"] for x in w])
    assert r["split"] is not None and r["n_lo"] == 30 and r["n_hi"] == 20
    assert r["lo"] == pytest.approx(286, abs=1) and r["hi"] == pytest.approx(356, abs=1)
    rng = random.Random(3)
    flat = [300 * (1 + rng.uniform(-0.02, 0.02)) for _ in range(50)]
    assert lt.two_levels(flat)["split"] is None


def test_sensor_by_window_averages_inside_a_window_and_carries_the_last_value_forward():
    samples = [{"t": 0.5, "temp1": 40.0}, {"t": 1.5, "temp1": 42.0}, {"t": 1.9, "temp1": 44.0}]
    got = lt.sensor_by_window(samples, [0.0, 1.0, 2.0, 3.0])
    assert got["temp1"] == [40.0, 43.0, 44.0]
    late = lt.sensor_by_window([{"t": 1.5, "temp1": 42.0}], [0.0, 1.0, 2.0])
    assert late["temp1"] == [42.0, 42.0]  # a window before the first reading takes the first reading


def corr_inputs(n=100):
    rng = random.Random(5)
    series, ar = [], 300.0
    for i in range(n):
        ar = 0.9 * ar + 0.1 * (355 if (i // 12) % 2 == 0 else 285) + rng.uniform(-1, 1)
        series.append(ar)
    return series


def test_circular_p_finds_a_sensor_that_tracks_the_series_and_ignores_an_independent_one():
    series = corr_inputs()
    rng = random.Random(9)
    sensors = {"tracks": [v * 0.1 + rng.uniform(-0.5, 0.5) for v in series],
               "noise": [rng.uniform(30, 40) for _ in series],
               "flat": [41.0] * len(series)}
    r = lt.circular_p(series, sensors, min_shift=5)
    assert r["best"] == "tracks" and r["rho"]["tracks"] > 0.9
    assert r["n_shifts"] == len(series) - 2 * 5 + 1  # shifts closer than min_shift to the identity are not in the null
    assert r["rho"]["flat"] == 0.0 and 0.0 < r["p"] <= 0.05  # never exactly 0: the observed alignment counts as one of the shifts
    only_noise = lt.circular_p(series, {"noise": sensors["noise"]}, min_shift=5)
    assert only_noise["p"] > 0.05 and abs(only_noise["rho"]["noise"]) < 0.3


def test_circular_p_is_not_the_iid_permutation_p_for_a_step_against_a_ramp():
    step = [285.0] * 50 + [355.0] * 50
    ramp = [float(i) for i in range(100)]
    r = lt.circular_p(step, {"ramp": ramp}, min_shift=5)
    # one step against a trend cannot be told from drift: the half-turn shift gives the same |rho| with the opposite sign
    assert r["rho"]["ramp"] > 0.8 and r["p"] >= 0.02


def test_sample_once_reads_temperatures_fan_frequencies_and_power_state(tmp_path):
    hw = tmp_path / "hwmon0"
    hw.mkdir()
    for i, v in ((10, 41000), (11, 52500)):
        (hw / ("temp%d_input" % i)).write_text("%d\n" % v)
        (hw / ("temp%d_label" % i)).write_text("SMC Tp%d\n" % i)
    (hw / "fan1_input").write_text("1000\n")
    for p, f in (("policy0", 4788000), ("policy1", 2940000)):
        (tmp_path / p).mkdir()
        (tmp_path / p / "scaling_cur_freq").write_text("%d\n" % f)
    eng = tmp_path / "ane0"
    (eng / "power").mkdir(parents=True)
    (eng / "power" / "runtime_status").write_text("active\n")
    (eng / "power" / "runtime_suspended_time").write_text("0\n")
    (eng / "ane_stats").write_text("busy_ns 5000\njobs 10\n")
    s = lt.sample_once(hw, [tmp_path / "policy0", tmp_path / "policy1"], [eng], now=lambda: 12.5)
    assert s["t"] == 12.5
    assert s["temp10"] == 41.0 and s["temp11"] == 52.5 and s["fan"] == 1000.0
    assert s["freq_policy0"] == 4788000.0 and s["freq_policy1"] == 2940000.0
    assert s["pm0_suspended_ms"] == 0.0 and s["pm0_active"] == 1.0
    assert s["busy_ns0"] == 5000.0 and s["jobs0"] == 10.0
    assert lt.sensor_labels(hw) == {"temp10": "SMC Tp10", "temp11": "SMC Tp11"}


def _raw_trace(passes):
    return {"calls_per_pass": K, "origin_ns": 0, "truncated": False, "passes": passes}


@pytest.mark.parametrize("field,value", [("wall", float("nan")), ("wall", float("inf")),
                                         ("wall", 0), ("dev", float("nan")), ("dev", -4)])
def test_pass_windows_refuses_a_corrupt_pass_sample(field, value):
    """json.loads admits NaN/Infinity, a zero wall sends the dev-share ratio to 0/0, and a negative
    sample measures nothing: each is refused by pass index and field instead of crashing analyze."""
    t0, wall, dev = 0, K * 300_000, K * 270_000
    sample = {"wall": wall, "dev": dev}
    sample[field] = value
    with pytest.raises(lt.LevelError, match="%s=" % field):
        lt.pass_windows(_raw_trace([(0, sample["wall"], sample["dev"]),
                                   (S, K * 300_000, K * 270_000)]), 1.0)


def test_median_is_the_middle_value_not_the_mean():
    assert lt.median([1.0, 2.0, 10.0]) == 2.0 and lt.median([1.0, 2.0, 3.0, 10.0]) == 2.5


def test_ranks_average_ties():
    assert lt.ranks([5.0, 5.0, 9.0, 1.0]) == [1.5, 1.5, 3.0, 0.0]


def test_a_single_level_run_is_reported_as_one_level_and_skips_the_device_gap():
    t = trace(lambda s: 300.0 + (s % 1.0), seconds=40)
    r = lt.analyze(t, [], win_s=1.0)
    assert r["levels"]["split"] is None and "dev_gap_us" not in r["levels"]
    assert "one level" in lt.summarize(r)

def test_analyze_reports_levels_host_share_and_the_sensor_test():
    t = trace(two_level, seconds=100, dev_share=lambda us: 0.95 if us > 300 else 0.90)
    samples = [{"t": float(i), "temp1": 40.0 + (i % 7) * 0.1, "temp2": 50.0 + (3.0 if two_level(i) > 300 else 0.0), "fan": 1000.0}
               for i in range(100)]
    r = lt.analyze(t, samples, win_s=1.0)
    assert r["levels"]["split"] is not None and r["levels"]["gap"] > 0.2
    assert r["levels"]["dev_share_lo"] == pytest.approx(0.90, abs=0.005) and r["levels"]["dev_share_hi"] == pytest.approx(0.95, abs=0.005)
    assert r["levels"]["dev_gap_us"] == pytest.approx(355 * 0.95 - 285 * 0.90, abs=1.5)
    assert r["sensors"]["best"] == "temp2" and r["sensors"]["p"] <= 0.05
    assert r["constant"] == ["fan"]
    text = lt.summarize(r)
    assert "temp2" in text and "two levels" in text.lower()


def test_pass_windows_refuses_a_nonpositive_window():
    t = trace(lambda s: 100.0, seconds=20)
    with pytest.raises(lt.LevelError, match="window must be positive"):
        lt.pass_windows(t, 0.0)
    with pytest.raises(lt.LevelError, match="window must be positive"):
        lt.pass_windows(t, -1.0)


def test_pass_windows_refuses_a_non_finite_window():
    # nan/inf crash int(win_s * 1e9) before the positivity check sees them;
    # they must be refused by name, not by a float-to-int traceback.
    t = trace(lambda s: 100.0, seconds=20)
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(lt.LevelError, match="window must be positive"):
            lt.pass_windows(t, bad)


def test_main_refuses_a_bad_window_with_an_exit_code_not_a_traceback(tmp_path, monkeypatch, capsys):
    t = trace(lambda s: 300.0, seconds=35)
    p = tmp_path / "trace.json"
    p.write_text(json.dumps(t))
    monkeypatch.setattr(sys, "argv",
                        ["ane_level_trace.py", "analyze", "--trace", str(p), "--win", "0"])
    assert lt.main() == 2
    cap = capsys.readouterr()
    assert "window must be positive" in cap.err and "Traceback" not in cap.err


def test_pass_windows_refuses_a_trace_that_recorded_no_calls():
    t = trace(lambda s: 100.0, seconds=20)
    t["calls_per_pass"] = 0
    with pytest.raises(lt.LevelError, match="calls_per_pass"):
        lt.pass_windows(t, 1.0)


def test_analyze_of_a_no_call_trace_refuses_by_name():
    t = trace(lambda s: 100.0, seconds=20)
    t["calls_per_pass"] = 0
    with pytest.raises(lt.LevelError, match="recorded no calls"):
        lt.analyze(t, [], win_s=1.0)


def test_two_levels_with_an_undefined_relative_gap_reports_one_level():
    for vals in ([0.0, 0.0], [-1.0, 0.0, 1.0]):
        lv = lt.two_levels(vals)
        assert lv["split"] is None and lv["gap"] == 0.0
