"""Tests for scripts/sustain-analyze.py in the robustness receipt."""
import importlib.util
import json
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parents[1]
MOD = (HERE / "receipts/2026-12-22-m6-dual-ane-robustness"
       / "scripts/sustain-analyze.py")


def load():
    spec = importlib.util.spec_from_file_location("sustain_analyze", MOD)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def result(dual, single=None):
    single = dual if single is None else single
    return {"dual_pairs": [{"dual_ns": d, "single_ns": s}
                           for d, s in zip(dual, single)]}


def test_bins_are_contiguous_and_cover_every_pair_in_order():
    s = load().summarize(result([float(i) for i in range(25)],
                                [2.0 * i for i in range(25)]), bins=4)
    assert [b["pairs"] for b in s["bins"]] == [6, 6, 6, 7]
    assert s["bins"][0]["dual_med_ns"] == 2.5    # median of 0..5
    assert s["bins"][3]["dual_med_ns"] == 21.0   # median of 18..24
    assert s["bins"][3]["single_med_ns"] == 42.0


def test_flat_run_has_zero_drift_and_the_overall_ratio_in_every_bin():
    s = load().summarize(result([5000.0] * 100, [10500.0] * 100), bins=5)
    assert s["dual_drift"] == 0.0
    assert s["single_drift"] == 0.0
    assert s["dual_spread"] == 1.0
    assert all(abs(b["ratio"] - 2.1) < 1e-12 for b in s["bins"])


def test_drift_is_last_bin_over_first_bin_even_when_the_middle_is_wild():
    # a slow middle must not count: the question is end state vs start state
    dual = [5000.0] * 20 + [90000.0] * 60 + [5500.0] * 20
    s = load().summarize(result(dual), bins=5)
    assert abs(s["dual_drift"] - 0.10) < 1e-9
    assert abs(s["dual_spread"] - 18.0) < 1e-9


def test_each_bin_ratio_uses_its_own_two_medians():
    # dual slows 90% over the run while single stays flat: bin ratios fall
    dual = [5000.0 + 500.0 * (i // 10) for i in range(100)]
    s = load().summarize(result(dual, [10500.0] * 100), bins=10)
    assert abs(s["bins"][0]["ratio"] - 2.1) < 1e-12
    assert s["bins"][0]["ratio"] > s["bins"][-1]["ratio"]
    assert s["ratio_span"] > 1.8   # 2.1 against 10500/9500 = 1.105


def test_p90_is_a_quantile_not_the_largest_value():
    dual = [5000.0] * 99 + [50000.0]    # one outlier
    s = load().summarize(result(dual), bins=1)
    assert s["bins"][0]["dual_p90_ns"] == 5000.0
    ten = [5000.0] * 90 + [50000.0] * 10
    assert load().summarize(result(ten), bins=1)["bins"][0]["dual_p90_ns"] == 5000.0
    eleven = [5000.0] * 89 + [50000.0] * 11
    assert load().summarize(result(eleven), bins=1)["bins"][0]["dual_p90_ns"] == 50000.0


def test_fewer_pairs_than_bins_is_refused():
    try:
        load().summarize(result([1.0] * 4), bins=10)
    except ValueError as exc:
        assert "bins" in str(exc)
    else:
        raise AssertionError("expected a refusal")


def test_samples_give_peak_temperature_and_busy_fractions(tmp_path):
    path = tmp_path / "samples.tsv"
    path.write_text(
        "mono_s maxtemp_mc eng0_busy_ns eng1_busy_ns gpu_busy_pct\n"
        "100 50000 0 0 0\n"
        "102 60000 95e9 32e9 76\n"
        "200 70000 95000000000 32000000000 99\n")
    s = load().sample_summary(path)
    assert s["first_temp_c"] == 50
    assert s["peak_temp_c"] == 70
    assert abs(s["eng0_busy_frac"] - 0.95) < 1e-6
    assert abs(s["eng1_busy_frac"] - 0.32) < 1e-6


def write_samples(path, temps, busy0, busy1=None):
    """temps and busy0 are indexed by sample number, 2 s apart."""
    busy1 = busy0 if busy1 is None else busy1
    lines = ["mono_s maxtemp_mc eng0_busy_ns eng1_busy_ns gpu_busy_pct"]
    for i, temp in enumerate(temps):
        lines.append(f"{2 * i} {temp} {busy0[i]:.0f} {busy1[i]:.0f} 100")
    path.write_text("\n".join(lines) + "\n")


def test_loop_start_steps_back_by_the_work_done_in_its_first_interval(tmp_path):
    path = tmp_path / "s.tsv"
    # work begins at t=1 and fills 0.98 of every second after that
    busy = [0.0, 0.98e9] + [0.98e9 + 1.96e9 * i for i in range(1, 5)]
    write_samples(path, [50000] * 6, busy)
    assert load().loop_start(load().read_samples(path)) == 1.0


def test_a_trace_with_no_engine_work_is_refused(tmp_path):
    path = tmp_path / "s.tsv"
    write_samples(path, [50000] * 5, [0.0] * 5)
    try:
        load().loop_start(load().read_samples(path))
    except ValueError as exc:
        assert "no work" in str(exc)
    else:
        raise AssertionError("expected a refusal")


def test_each_pair_is_banded_by_the_temperature_at_its_own_time(tmp_path):
    path = tmp_path / "s.tsv"
    # 50 C to t=6, a ramp to 90 C at t=8, then flat
    write_samples(path, [50000] * 4 + [90000] * 7,
                  [0.0] + [1.96e9 * i for i in range(1, 11)])
    # 10.3 ms per pair, so no band edge lands exactly on a pair
    pairs = [{"dual_ns": 4.3e6, "single_ns": 6e6} for _ in range(700)]
    pairs += [{"dual_ns": 5e6, "single_ns": 5.3e6} for _ in range(300)]
    bands = load().temp_bands({"dual_pairs": pairs}, path)
    assert [b["pairs"] for b in bands] == [680, 24, 25, 24, 247]
    assert [b["single_med_ns"] for b in bands] == [6e6, 6e6, 5.3e6, 5.3e6, 5.3e6]
    assert [b["dual_med_ns"] for b in bands] == [4.3e6, 4.3e6, 5e6, 5e6, 5e6]
    assert [b["lo_c"] for b in bands] == [0, 70, 75, 80, 85]


def test_an_empty_band_reports_no_median_instead_of_failing(tmp_path):
    path = tmp_path / "s.tsv"
    write_samples(path, [50000] * 5, [0.0] + [1.96e9 * i for i in range(1, 5)])
    bands = load().temp_bands(
        {"dual_pairs": [{"dual_ns": 4e6, "single_ns": 6e6}] * 10}, path)
    assert bands[0]["pairs"] == 10
    assert all(b["pairs"] == 0 and b["single_med_ns"] is None
               for b in bands[1:])


def test_cli_exit_code_follows_the_drift_bound(tmp_path):
    flat = tmp_path / "flat.json"
    flat.write_text(json.dumps(result([5000.0] * 100, [10500.0] * 100)))
    slow = tmp_path / "slow.json"
    slow.write_text(json.dumps(result([5000.0] * 50 + [6000.0] * 50)))
    def run(path):
        return subprocess.run(
            [sys.executable, str(MOD), str(path), "--bins", "5",
             "--max-drift", "0.05"],
            check=False, capture_output=True, text=True)
    ok, bad = run(flat), run(slow)
    assert "dual_drift=+0.0000" in ok.stdout and ok.returncode == 0
    assert "dual_drift=+0.2000" in bad.stdout and bad.returncode == 1
    assert "bin pairs dual_med_us" in ok.stdout
    assert "temp_lo_c" not in ok.stdout
    samples = tmp_path / "s.tsv"
    write_samples(samples, [50000] * 4 + [90000] * 7,
                  [0.0] + [1.96e9 * i for i in range(1, 11)])
    long_run = tmp_path / "long.json"     # 1000 pairs of 10.3 ms: no edge on a pair
    long_run.write_text(json.dumps(result([4.3e6] * 1000, [6e6] * 1000)))
    banded = subprocess.run(
        [sys.executable, str(MOD), str(long_run), "--bins", "5",
         "--samples", str(samples)],
        check=False, capture_output=True, text=True)
    assert banded.returncode == 0
    assert "temp_lo_c temp_hi_c pairs single_med_us dual_med_us" in banded.stdout
    assert "0 70 680 6000.0 4300.0" in banded.stdout
    assert "85 -1 247 6000.0 4300.0" in banded.stdout
    assert "temp_peak_c=90" in banded.stdout
