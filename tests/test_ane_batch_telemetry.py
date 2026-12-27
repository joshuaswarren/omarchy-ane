"""Tests for the Dual-ANE batch-size telemetry: histograms and variance assertions."""

import importlib.util
import pathlib

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "receipts" / "2026-12-21-m6-dual-ane-mix-sweep" / "scripts"
COLS = ["rep", "pos", "label", "n", "dual_us", "single_us", "ratio",
        "gpu_before", "gpu_after", "rc", "bad_lines", "fw_warn", "wedge_lines"]


def _load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCRIPTS / name)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


telemetry = _load("ane-batch-telemetry.py")


def row(rep, pos, label, n, dual, rc=0, bad=0, fw=0, wedge=0):
    return {"rep": rep, "pos": pos, "label": label, "n": n, "dual_us": dual,
            "single_us": 1000, "ratio": 1.0, "gpu_before": 50, "gpu_after": 50,
            "rc": rc, "bad_lines": bad, "fw_warn": fw, "wedge_lines": wedge}


def write(tmp_path, rows):
    path = tmp_path / "summary.tsv"
    lines = ["\t".join(COLS)]
    for rec in rows:
        lines.append("\t".join(str(rec[col]) for col in COLS))
    path.write_text("\n".join(lines) + "\n")
    return str(path)


def test_histogram_buckets_values_by_width():
    bins = telemetry.histogram([100, 150, 199, 200, 250], 100)
    assert bins == [(100, 200, 3), (200, 300, 2)]


def test_histogram_of_nothing_is_empty():
    assert telemetry.histogram([], 100) == []


def test_histogram_ignores_missing_values():
    assert telemetry.histogram([100, None, 200], 100) == [(100, 200, 1), (200, 300, 1)]


def test_histogram_rejects_a_non_positive_bucket():
    with pytest.raises(ValueError, match="bucket"):
        telemetry.histogram([100], 0)


def test_batch_histogram_divides_by_n_when_per_call():
    rows = [row(1, 1, "A", 4, 800), row(1, 2, "B", 4, 1000)]
    out = telemetry.batch_histogram(rows, 100, per_call=True)
    assert out[4]["bins"] == [(200, 300, 2)]
    assert out[4]["count"] == 2


def test_batch_histogram_keeps_the_wall_when_not_per_call():
    rows = [row(1, 1, "A", 4, 800), row(1, 2, "B", 4, 1200)]
    out = telemetry.batch_histogram(rows, 500, per_call=False)
    assert out[4]["bins"] == [(500, 1000, 1), (1000, 1500, 1)]


def test_batch_histogram_groups_by_batch_size():
    rows = [row(1, 1, "A", 4, 800), row(1, 2, "AB", 8, 1600), row(1, 3, "FULL", 16, 3200)]
    out = telemetry.batch_histogram(rows, 100, per_call=False)
    assert sorted(out) == [4, 8, 16]
    assert out[8]["bins"] == [(1600, 1700, 1)]


def test_a_wedged_invocation_is_not_in_the_histogram():
    """The telemetry uses the analyzer's usability rule, so a wedged row stays out."""
    rows = [row(1, 1, "A", 4, 800), row(1, 2, "B", 4, 900, wedge=1)]
    out = telemetry.batch_histogram(rows, 100, per_call=False)
    assert out[4]["count"] == 1
    assert out[4]["bins"] == [(800, 900, 1)]


def test_a_failed_invocation_is_not_in_the_histogram():
    rows = [row(1, 1, "A", 4, 800), row(1, 2, "B", 4, 900, rc=1)]
    out = telemetry.batch_histogram(rows, 100, per_call=False)
    assert out[4]["count"] == 1


def test_variance_stats_report_median_min_max_and_spread():
    stats = telemetry.variance_stats([100, 200, 300])
    assert stats["count"] == 3
    assert stats["median"] == 200
    assert stats["min"] == 100
    assert stats["max"] == 300
    assert stats["spread"] == pytest.approx(3.0)


def test_variance_stats_spread_is_none_when_min_is_zero():
    assert telemetry.variance_stats([0, 10])["spread"] is None


def test_variance_stats_mad_is_the_median_absolute_deviation():
    assert telemetry.variance_stats([100, 200, 300])["mad"] == 100
    assert telemetry.variance_stats([100, 100, 100])["mad"] == 0


def test_variance_stats_mad_follows_the_median_not_the_mean():
    # Skewed sample: median 100, mean 133.33. Deviations from the median are 0, 0, 100 (mad 0);
    # from the mean they are 33.33, 33.33, 66.67 (mad 33.33).
    assert telemetry.variance_stats([100, 100, 200])["mad"] == 0


def test_variance_stats_cv_is_none_for_a_zero_mean():
    assert telemetry.variance_stats([0, 0])["cv"] is None


def test_variance_stats_cv_is_zero_for_a_constant_sample():
    assert telemetry.variance_stats([500, 500, 500])["cv"] == 0


def test_variance_stats_cv_uses_the_population_deviation():
    # mean 200, population deviation 81.6497, so cv 0.408248; a sample deviation would give 0.5.
    assert telemetry.variance_stats([100, 200, 300])["cv"] == pytest.approx(0.408248, rel=1e-4)


def test_variance_stats_ignores_missing_values():
    stats = telemetry.variance_stats([100, None, 200])
    assert stats["count"] == 2
    assert stats["min"] == 100


def test_variance_stats_of_nothing_is_empty():
    assert telemetry.variance_stats([]) == {}


def test_level_variance_groups_by_batch_size():
    rows = [row(1, 1, "A", 4, 1000), row(2, 1, "A", 4, 1100), row(1, 2, "AB", 8, 2000)]
    out = telemetry.level_variance(rows)
    assert sorted(out) == [4, 8]
    assert out[4]["count"] == 2
    assert out[4]["spread"] == pytest.approx(1.1)
    assert out[8]["count"] == 1


def test_spec_variance_groups_by_label():
    rows = [row(1, 1, "A", 4, 1000), row(2, 1, "A", 4, 1200), row(1, 2, "B", 4, 900)]
    out = telemetry.spec_variance(rows)
    assert sorted(out) == ["A", "B"]
    assert out["A"]["spread"] == pytest.approx(1.2)


def test_assert_spread_within_passes_at_the_bound():
    stats = {"n4": telemetry.variance_stats([100, 110])}
    telemetry.assert_spread_within(stats, 1.1, "level")


def test_assert_spread_within_names_the_offender():
    stats = {"n4": telemetry.variance_stats([100, 110]),
             "n8": telemetry.variance_stats([100, 200])}
    with pytest.raises(AssertionError, match="n8"):
        telemetry.assert_spread_within(stats, 1.15, "level")


def test_assert_spread_within_reports_an_unbounded_spread():
    stats = {"n4": telemetry.variance_stats([0, 100])}
    with pytest.raises(AssertionError, match="n4"):
        telemetry.assert_spread_within(stats, 1.5, "level")


def test_cli_prints_the_histogram_and_exits_zero_within_bounds(tmp_path, capsys):
    rows = [row(1, 1, "A", 4, 1000), row(2, 1, "A", 4, 1050)]
    rc = telemetry.main(["ane-batch-telemetry.py", write(tmp_path, rows),
                         "--bucket", "100", "--max-level-spread", "1.2"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "level 4" in out
    assert "spread" in out


def test_cli_exits_nonzero_when_a_bound_is_violated(tmp_path, capsys):
    rows = [row(1, 1, "A", 4, 1000), row(2, 1, "A", 4, 2000)]
    rc = telemetry.main(["ane-batch-telemetry.py", write(tmp_path, rows),
                         "--bucket", "100", "--max-level-spread", "1.2"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "bound violated" in out


def test_cli_exits_two_without_a_summary_path():
    assert telemetry.main(["ane-batch-telemetry.py"]) == 2


def test_assert_spread_within_fails_on_no_observations():
    """A bound asked of zero usable observations is a violation, not a pass."""
    with pytest.raises(AssertionError, match="no usable level observations"):
        telemetry.assert_spread_within({}, 1.5, "level")


def test_cli_fails_explicitly_when_bounds_have_no_usable_rows(tmp_path, capsys):
    rows = [row(1, 1, "A", 4, 1000, rc=1), row(2, 1, "A", 4, 1100, rc=1)]
    rc = telemetry.main(["ane-batch-telemetry.py", write(tmp_path, rows),
                         "--max-level-spread", "1.01", "--max-spec-spread", "1.01"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "no usable" in out


def test_cli_fails_explicitly_on_a_header_only_summary(tmp_path, capsys):
    rc = telemetry.main(["ane-batch-telemetry.py", write(tmp_path, []),
                         "--max-level-spread", "1.01"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "no usable" in out


@pytest.mark.parametrize("option,bad", [("--max-level-spread", "nan"), ("--max-spec-spread", "inf"),
                                        ("--max-level-spread", "0"), ("--bucket", "-5"),
                                        ("--bucket", "nan")])
def test_cli_rejects_a_non_finite_or_nonpositive_option(tmp_path, capsys, option, bad):
    rows = [row(1, 1, "A", 4, 1000), row(2, 1, "A", 4, 1050)]
    rc = telemetry.main(["ane-batch-telemetry.py", write(tmp_path, rows), option, bad])
    assert rc == 2
    assert "finite" in capsys.readouterr().err


def test_cli_reports_a_usable_row_without_a_batch_size(tmp_path, capsys):
    rows = [row(1, 1, "A", "NA", 1000), row(2, 1, "A", 4, 1100)]
    rc = telemetry.main(["ane-batch-telemetry.py", write(tmp_path, rows)])
    assert rc == 2
    assert "batch size" in capsys.readouterr().err


DATA_TSV = SCRIPTS.parent / "data" / "mix-m6-8a74c7bf-201624.tsv"


def test_cli_passes_the_committed_receipt_within_bounds(capsys):
    """The receipt's own 35-row TSV passes bounds above its real spreads
    (level max 1.127, spec max 1.106)."""
    rc = telemetry.main(["ane-batch-telemetry.py", str(DATA_TSV),
                         "--max-level-spread", "1.2", "--max-spec-spread", "1.2"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "level 4" in out
    assert "spec n4a" in out


def test_cli_fails_when_every_receipt_row_failed(tmp_path, capsys):
    """w7C's repro on the real file: all 35 committed rows rc=1 leaves no evidence."""
    lines = DATA_TSV.read_text().splitlines()
    rc_col = lines[0].split("\t").index("rc")
    failed = [lines[0]]
    for line in lines[1:]:
        cols = line.split("\t")
        cols[rc_col] = "1"
        failed.append("\t".join(cols))
    path = tmp_path / "all-failed.tsv"
    path.write_text("\n".join(failed) + "\n")
    rc = telemetry.main(["ane-batch-telemetry.py", str(path),
                         "--max-level-spread", "1.01", "--max-spec-spread", "1.01"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "no usable" in out
