"""ane_burst_time: time to finish N passes after an idle gap, pinned against unpinned, block-paired."""
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import ane_burst_time as bt  # noqa: E402

TOOL = os.path.join(os.path.dirname(__file__), "..", "tools", "ane_burst_time.py")


def burst(gap, pass_us, n_calls=400, pp=2, first_slow_ms=0.0, slow_us=None, slow_until_ms=0.0):
    """Calls of pass_us/pp each; calls that start before slow_until_ms take slow_us/pp instead; the first call carries first_slow_ms."""
    walls, offs, t = [], [], 0
    for i in range(n_calls):
        per = (slow_us if slow_us and t / 1e6 < slow_until_ms else pass_us) / pp * 1000
        w = int(per + (first_slow_ms * 1e6 if i == 0 else 0))
        offs.append(int(t))
        walls.append(w)
        t += w
    return {"gap_s": gap, "wall_ns": walls, "offset_ns": offs}


def result(bursts, pp=2):
    return {"meta": {"calls_per_pass": pp}, "bursts": bursts}


def test_time_to_n_is_the_end_of_the_nth_pass():
    b = burst(0.5, 400, n_calls=20)          # 200 us per call, 2 calls per pass
    assert abs(bt.time_to_n_ms(b, 5, 2) - 2.0) < 1e-6     # 5 passes = 10 calls = 2 ms
    assert abs(bt.time_to_n_ms(b, 1, 2) - 0.4) < 1e-6


def test_time_to_n_refuses_a_burst_that_is_too_short():
    b = burst(0.5, 400, n_calls=10)
    try:
        bt.time_to_n_ms(b, 100, 2)
    except bt.BurstError as e:
        assert "only" in str(e)
    else:
        raise AssertionError("a short burst must be refused")


def test_time_to_n_refuses_non_finite_and_negative_samples():
    """json.loads admits NaN/Infinity and a negative wall measures nothing; both used to reach the medians."""
    b = burst(0.5, 400, n_calls=10)
    b["wall_ns"][9] = float("nan")
    try:
        bt.time_to_n_ms(b, 5, 2)
    except bt.BurstError as e:
        assert "wall_ns" in str(e) and "finite" in str(e)
    else:
        raise AssertionError("a NaN wall must be refused")
    b["wall_ns"][9] = 400 * 1000  # restore a finite wall
    b["offset_ns"][9] = -5
    try:
        bt.time_to_n_ms(b, 5, 2)
    except bt.BurstError as e:
        assert "offset_ns" in str(e)
    else:
        raise AssertionError("a negative offset must be refused")


def test_summarize_refuses_a_zero_unpinned_neighbour():
    """A degenerate all-zero U burst pairs against a zero mean: the ratio used to raise ZeroDivisionError."""
    zero = {"gap_s": 0.5, "wall_ns": [0] * 20, "offset_ns": [0] * 20}
    runs = [("U", result([zero])), ("P", result([burst(0.5, 400, n_calls=20)]))]
    try:
        bt.summarize(runs, 5)
    except bt.BurstError as e:
        assert "nothing to pair" in str(e)
    else:
        raise AssertionError("a zero unpinned mean must be refused")


def test_summarize_refuses_a_zero_pinned_measurement():
    """The pinned arm had the mirror hole: an all-zeros P run measured nothing,
    and pairing it printed "saving +100.00 % (pinned faster in 1 of 1 runs)"."""
    zero = {"gap_s": 0.5, "wall_ns": [0] * 20, "offset_ns": [0] * 20}
    runs = [("U", result([burst(0.5, 400, n_calls=20)])), ("P", result([zero]))]
    try:
        bt.summarize(runs, 5)
    except bt.BurstError as e:
        assert "pinned run measures" in str(e) and "nothing to pair" in str(e)
    else:
        raise AssertionError("a zero pinned measurement must be refused")


def test_time_to_n_refuses_a_missing_or_short_sample_list():
    """offset_ns missing named the wall count (KeyError on wall_ns first) and
    a shorter offset_ns died in IndexError on burst[name][k - 1]."""
    b = burst(0.5, 400, n_calls=10)
    del b["offset_ns"]
    try:
        bt.time_to_n_ms(b, 5, 2)
    except bt.BurstError as e:
        assert "offset_ns" in str(e) and "holds 0" in str(e)
    else:
        raise AssertionError("a missing offset_ns must be refused")
    b = burst(0.5, 400, n_calls=10)
    b["offset_ns"] = b["offset_ns"][:3]
    try:
        bt.time_to_n_ms(b, 5, 2)
    except bt.BurstError as e:
        assert "offset_ns" in str(e) and "holds 3" in str(e)
    else:
        raise AssertionError("a short offset_ns must be refused")


def runs_abba(speedup, drift=0.0, n_calls=2000):
    """U P P U U P P U; the pinned arm is faster by `speedup`, every run creeps up by `drift` per run."""
    out = []
    for i, arm in enumerate("UPPUUPPU"):
        f = (1 - speedup if arm == "P" else 1.0) * (1 + drift * i)
        out.append((arm, result([burst(0.5, 400 * f, n_calls), burst(3.0, 400 * f, n_calls)])))
    return out


def test_paired_speedup_per_gap():
    s = bt.summarize(runs_abba(0.15), n_passes=500)
    for gap in (0.5, 3.0):
        assert 14.0 < s["paired"][gap]["saving_pct"] < 16.0, s
        assert s["paired"][gap]["pinned_faster_in"] == s["paired"][gap]["n_pairs"]


def test_drift_is_cancelled_by_pairing():
    s = bt.summarize(runs_abba(0.0, drift=0.04), n_passes=500)
    for gap in (0.5, 3.0):
        assert abs(s["paired"][gap]["saving_pct"]) < 3.0, s


def test_the_slow_start_is_what_pinning_removes():
    # unpinned: the first 40 ms run 20 % slow; pinned: none. Time to 500 passes then differs by about 40 * 0.2 / 1.2 ms.
    u = result([burst(0.5, 400, 4000, slow_us=480, slow_until_ms=40)])
    p = result([burst(0.5, 400, 4000)])
    s = bt.summarize([("U", u), ("P", p), ("P", p), ("U", u)], n_passes=500)
    assert 1.5 < s["arms"]["U"][0.5]["median_ms"] - s["arms"]["P"][0.5]["median_ms"] < 8.5, s


def test_missing_arm_is_refused():
    try:
        bt.summarize([("U", result([burst(0.5, 400, 2000)]))], n_passes=500)
    except bt.BurstError as e:
        assert "both" in str(e)
    else:
        raise AssertionError("one arm only")


def test_cli_prints_a_table(tmp_path):
    import json
    paths = []
    for i, (arm, res) in enumerate(runs_abba(0.15)):
        p = tmp_path / f"{i + 1:02d}-{arm}.json"
        p.write_text(json.dumps(res))
        paths.append(str(p))
    r = subprocess.run([sys.executable, TOOL, "--passes", "500", *paths], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    assert "gap  0.50 s" in r.stdout and "gap  3.00 s" in r.stdout and "saving +15" in r.stdout


def test_time_to_n_refuses_a_zero_or_negative_call_target():
    """k = 0 read wall_ns[-1] — the LAST call's total labeled "the first 0
    passes"; k < 0 escaped as IndexError past the BurstError catch."""
    b = burst(0.5, 400, n_calls=10)
    for n_passes, pp in ((0, 2), (-1, 2), (5, 0), (5, -3)):
        try:
            bt.time_to_n_ms(b, n_passes, pp)
        except bt.BurstError:
            pass
        else:
            raise AssertionError("passes=%d calls_per_pass=%d must be refused" % (n_passes, pp))


def test_time_to_n_refuses_a_sample_past_the_float_range():
    """A JSON whole number has no size limit: math.isfinite raised OverflowError,
    which is not a BurstError, so one result file ended the tool in a traceback."""
    b = burst(0.5, 400, n_calls=10)
    b["wall_ns"][9] = 10 ** 400
    try:
        bt.time_to_n_ms(b, 5, 2)
    except bt.BurstError as e:
        assert "wall_ns" in str(e) and "finite" in str(e)
    else:
        raise AssertionError("a wall past the float range must be refused")
    b["wall_ns"][9] = 400 * 1000
    b["offset_ns"][9] = -10 ** 400
    try:
        bt.time_to_n_ms(b, 5, 2)
    except bt.BurstError as e:
        assert "offset_ns" in str(e) and "finite" in str(e)
    else:
        raise AssertionError("an offset past the float range must be refused")


def test_cli_refuses_a_sample_past_the_float_range_without_a_traceback(tmp_path):
    import json
    paths = []
    for i, (arm, res) in enumerate(runs_abba(0.15)):
        if i == 1:  # the first pinned run; index 999 is the sample 500 passes x 2 calls per pass reads
            res["bursts"][0]["wall_ns"][999] = 10 ** 400
        p = tmp_path / f"{i + 1:02d}-{arm}.json"
        p.write_text(json.dumps(res))
        paths.append(str(p))
    r = subprocess.run([sys.executable, TOOL, "--passes", "500", *paths], capture_output=True, text=True, check=False)
    assert r.returncode == 1, r.stderr
    assert r.stderr.startswith("refused:") and "finite" in r.stderr and "Traceback" not in r.stderr
