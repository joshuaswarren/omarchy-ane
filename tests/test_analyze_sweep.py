import importlib.util
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "receipts"
    / "2026-12-21-m6-dual-ane-n-sweep"
    / "scripts"
    / "analyze-sweep.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("analyze_sweep", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mod = _load_module()


def row(n, rep, dual, single, ratio, rc="0", bad="0", fw="0"):
    return {
        "n": str(n),
        "rep": str(rep),
        "dual_us": str(dual),
        "single_us": str(single),
        "ratio": str(ratio),
        "rc": str(rc),
        "bad_lines": str(bad),
        "fw_warn": str(fw),
    }


def batch_row(rep, one, one_ratio, four, ratio, rc="0", bad="0", fw="0"):
    return {
        "rep": str(rep),
        "one_batch_us": str(one),
        "one_ratio": str(one_ratio),
        "four_batch_us": str(four),
        "ratio": str(ratio),
        "rc": str(rc),
        "bad_lines": str(bad),
        "fw_warn": str(fw),
    }


ROWS = [
    row(4, 1, 1000, 2000, "2.0"),
    row(4, 2, 1100, 2100, "1.8"),
    row(4, 3, 1200, 2200, "1.8"),
    row(8, 1, 4000, 5000, "1.2"),
    row(8, 2, 4200, 5200, "1.0"),
    row(8, 3, "NA", "NA", "NA", rc="1"),
    row(8, 4, "NA", "NA", "NA"),
    row(16, 1, 6000, 9000, "1.7", bad="1", fw="2"),
    row(16, 2, 6100, 9100, "1.6", fw="1"),
    row(16, 3, 6200, 9200, "1.6"),
]

BATCH_ROWS = [
    batch_row(1, 1000, "1.5", 1000, "1.000"),
    batch_row(2, 2000, "1.6", 1000, "2.000"),
    batch_row(3, 3000, "1.7", 3000, "1.000", bad="1", fw="2"),
    batch_row(4, "NA", "NA", "NA", "NA", rc="1"),
]


def _point(summary, n):
    return next(p for p in summary["points"] if p["n"] == n)


def test_medians_use_the_median_not_the_mean():
    s = mod.summarize(ROWS)
    p4 = _point(s, 4)
    assert p4["ratio_median"] == pytest.approx(1.8)
    assert p4["ratio_min"] == pytest.approx(1.8)
    assert p4["ratio_max"] == pytest.approx(2.0)
    assert p4["dual_median_us"] == pytest.approx(1100)
    assert p4["single_median_us"] == pytest.approx(2100)
    p16 = _point(s, 16)
    assert p16["ratio_median"] == pytest.approx(1.6)


def test_unmeasured_rows_are_excluded_but_counted():
    s = mod.summarize(ROWS)
    p8 = _point(s, 8)
    assert p8["runs"] == 4
    assert p8["measured"] == 2
    assert p8["failed"] == 1
    assert p8["ratio_median"] == pytest.approx(1.1)


def test_failures_bad_lines_and_firmware_warnings_are_totalled():
    s = mod.summarize(ROWS)
    assert s["runs"] == 10
    assert s["failed_runs"] == 1
    assert s["bad_line_runs"] == 1
    assert s["fw_warn_total"] == 3
    assert _point(s, 16)["bad_line_runs"] == 1
    assert _point(s, 16)["fw_warn"] == 3


def test_argmin_is_the_lowest_median_ratio():
    assert mod.summarize(ROWS)["argmin_n"] == 8


def test_overhead_is_two_over_ratio_minus_one():
    s = mod.summarize(ROWS)
    assert _point(s, 4)["overhead"] == pytest.approx(2.0 / 1.8 - 1.0)
    assert _point(s, 8)["overhead"] == pytest.approx(2.0 / 1.1 - 1.0)


def test_a_missing_rc_counts_as_a_failure():
    s = mod.summarize([row(4, 1, 1000, 2000, "2.0", rc="NA")])
    assert s["failed_runs"] == 1


def test_render_reports_the_totals_and_argmin():
    text = mod.render(mod.summarize(ROWS))
    assert "argmin_n=8" in text
    assert "runs=10 failed=1 bad_line_runs=1 fw_warn=3" in text
    assert text.splitlines()[0].startswith("n\truns\tmeasured")


def test_load_parses_a_tab_separated_file(tmp_path):
    path = tmp_path / "summary.tsv"
    path.write_text(
        "n\trep\tdual_us\tsingle_us\tratio\trc\tbad_lines\tfw_warn\n"
        "4\t1\t1000\t2000\t2.0\t0\t0\t0\n"
        "8\t1\t4000\t5000\t1.2\t0\t0\t0\n"
    )
    rows = mod.load(path)
    assert len(rows) == 2
    assert rows[0]["n"] == "4"
    assert rows[1]["ratio"] == "1.2"
    assert mod.summarize(rows)["argmin_n"] == 8


def test_batch_medians_and_ratio_of_medians():
    s = mod.batch_summary(BATCH_ROWS)
    assert s["one_median_us"] == pytest.approx(2000)
    assert s["four_median_us"] == pytest.approx(1000)
    assert s["ratio_of_medians"] == pytest.approx(2.0)


def test_batch_ratio_spread_and_faster_reps():
    s = mod.batch_summary(BATCH_ROWS)
    assert s["ratio_median"] == pytest.approx(1.0)
    assert s["ratio_min"] == pytest.approx(1.0)
    assert s["ratio_max"] == pytest.approx(2.0)
    assert s["faster_reps"] == 1
    assert s["one_ratio_min"] == pytest.approx(1.5)
    assert s["one_ratio_max"] == pytest.approx(1.7)


def test_batch_failures_and_warnings():
    s = mod.batch_summary(BATCH_ROWS)
    assert s["runs"] == 4
    assert s["failed"] == 1
    assert s["bad_line_runs"] == 1
    assert s["fw_warn_total"] == 2


def test_batch_render_reports_key_numbers():
    text = mod.render_batch(mod.batch_summary(BATCH_ROWS))
    assert "ratio_of_medians=2.000" in text
    assert "faster_reps=1" in text
    assert "runs=4 failed=1 bad_line_runs=1 fw_warn=2" in text
