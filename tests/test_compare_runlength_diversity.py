"""Tests for the run-length and program-diversity analyzer.

The analyzer reads the two summary TSVs a run leaves behind and recomputes every
number the receipt quotes, so a reader can check the receipt from the data.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPT = (HERE.parent / "receipts" / "2026-12-22-m6-dual-ane-robustness"
          / "scripts" / "compare-runlength-diversity.py")

PAIRS_HEADER = "pairs\trep\tn\tdual_us\tsingle_us\tratio\tgpu_before\tgpu_after\trc\tbad_lines\tfw_warn\n"
DIV_HEADER = "arm\trep\tn\tdual_us\tsingle_us\tratio\tgpu_before\tgpu_after\trc\tbad_lines\tfw_warn\n"


def load_module():
    spec = importlib.util.spec_from_file_location("crd", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def prow(pairs, rep, dual, single, ratio, rc=0, bad=0, fw=0):
    return ("%d\t%d\t16\t%d\t%d\t%s\t50\t50\t%d\t%d\t%d\n"
            % (pairs, rep, dual, single, ratio, rc, bad, fw))


def drow(arm, rep, dual, single, ratio, rc=0, bad=0, fw=0):
    return ("%s\t%d\t16\t%d\t%d\t%s\t50\t50\t%d\t%d\t%d\n"
            % (arm, rep, dual, single, ratio, rc, bad, fw))


def write(tmp_path, name, header, rows):
    p = tmp_path / name
    p.write_text(header + "".join(rows))
    return p


def test_parses_tab_separated_rows_and_reports_the_column_count(tmp_path):
    mod = load_module()
    p = write(tmp_path, "pairs.tsv", PAIRS_HEADER, [prow(4, 1, 5000, 10500, 2.1)])
    rows = mod.load_rows(p)
    assert len(rows) == 1
    assert rows[0]["pairs"] == "4" and rows[0]["dual_us"] == "5000"
    assert set(rows[0]) == set(PAIRS_HEADER.rstrip("\n").split("\t"))


def test_a_row_with_a_nonzero_rc_is_not_usable():
    mod = load_module()
    assert mod.usable({"rc": "0", "bad_lines": "0"}) is True
    assert mod.usable({"rc": "2", "bad_lines": "0"}) is False


def test_a_row_with_a_bad_kernel_line_is_not_usable():
    mod = load_module()
    assert mod.usable({"rc": "0", "bad_lines": "1"}) is False


def test_unusable_rows_are_excluded_from_the_medians_and_counted(tmp_path):
    mod = load_module()
    rows = mod.load_rows(write(tmp_path, "p.tsv", PAIRS_HEADER, [
        prow(4, 1, 5000, 10500, 2.1),
        prow(4, 2, 9999, 10500, 1.05, rc=2),
        prow(4, 3, 5100, 10500, 2.06),
    ]))
    st = mod.pairs_stats(rows)
    assert st[4]["reps"] == 2
    assert st[4]["dual_med"] == 5050
    assert mod.unusable_count(rows) == 1


def test_the_median_is_not_the_mean(tmp_path):
    mod = load_module()
    rows = mod.load_rows(write(tmp_path, "p.tsv", PAIRS_HEADER, [
        prow(4, 1, 1000, 2000, 2.0),
        prow(4, 2, 1000, 2000, 2.0),
        prow(4, 3, 9000, 2000, 0.22),
    ]))
    st = mod.pairs_stats(rows)
    assert st[4]["dual_med"] == 1000


def test_ratio_medians_span_is_max_over_min_across_pair_counts(tmp_path):
    mod = load_module()
    rows = mod.load_rows(write(tmp_path, "p.tsv", PAIRS_HEADER, [
        prow(1, 1, 5000, 10500, 2.0),
        prow(2, 1, 5000, 10500, 2.2),
        prow(4, 1, 5000, 10500, 2.1),
    ]))
    st = mod.pairs_stats(rows)
    assert st[1]["ratio_med"] == 2.0 and st[2]["ratio_med"] == 2.2
    assert mod.ratio_median_span(st) == pytest.approx(2.2 / 2.0)


def test_diversity_arms_are_grouped_by_name_and_compared_on_dual_wall(tmp_path):
    mod = load_module()
    rows = mod.load_rows(write(tmp_path, "d.tsv", DIV_HEADER, [
        drow("disjoint", 1, 5010, 10700, 2.13),
        drow("disjoint", 2, 5000, 10700, 2.14),
        drow("identical", 1, 4963, 10700, 2.15),
        drow("identical", 2, 4960, 10700, 2.15),
    ]))
    st = mod.diversity_stats(rows)
    assert st["disjoint"]["dual_med"] == 5005
    assert st["identical"]["dual_med"] == 4961.5
    cmp_ = mod.diversity_compare(st)
    assert cmp_["identical_over_disjoint"] == pytest.approx(4961.5 / 5005)
    assert cmp_["pct"] == pytest.approx((4961.5 / 5005 - 1) * 100)


def test_the_diversity_median_is_not_the_mean(tmp_path):
    mod = load_module()
    rows = mod.load_rows(write(tmp_path, "d.tsv", DIV_HEADER, [
        drow("identical", 1, 1000, 2000, 2.0),
        drow("identical", 2, 1000, 2000, 2.0),
        drow("identical", 3, 9000, 2000, 0.22),
    ]))
    st = mod.diversity_stats(rows)
    assert st["identical"]["dual_med"] == 1000


def test_diversity_spread_is_max_over_min_within_an_arm(tmp_path):
    mod = load_module()
    rows = mod.load_rows(write(tmp_path, "d.tsv", DIV_HEADER, [
        drow("identical", 1, 4575, 10700, 2.3),
        drow("identical", 2, 5046, 10700, 2.1),
    ]))
    st = mod.diversity_stats(rows)
    assert st["identical"]["spread"] == pytest.approx(5046 / 4575)


def test_cli_exits_nonzero_when_a_row_is_unusable(tmp_path):
    p = write(tmp_path, "p.tsv", PAIRS_HEADER, [prow(4, 1, 5000, 10500, 2.1),
                                                prow(4, 2, 5100, 10500, 2.06),
                                                prow(4, 3, 5000, 10500, 2.1, rc=2)])
    d = write(tmp_path, "d.tsv", DIV_HEADER, [drow("disjoint", 1, 5000, 10500, 2.1),
                                              drow("identical", 1, 5000, 10500, 2.1)])
    r = subprocess.run([sys.executable, str(SCRIPT), str(p), str(d)],
                       capture_output=True, text=True, check=False)
    assert r.returncode != 0
    assert "unusable" in r.stdout.lower() or "unusable" in r.stderr.lower()


def test_cli_reports_the_ratio_as_single_over_dual(tmp_path):
    p = write(tmp_path, "p.tsv", PAIRS_HEADER, [prow(4, 1, 5000, 10500, 2.1)])
    d = write(tmp_path, "d.tsv", DIV_HEADER, [drow("disjoint", 1, 5000, 10500, 2.1),
                                              drow("identical", 1, 5000, 10500, 2.1)])
    r = subprocess.run([sys.executable, str(SCRIPT), str(p), str(d)],
                       capture_output=True, text=True, check=False)
    assert r.returncode == 0
    assert "2.1" in r.stdout


def test_sustained_overall_is_in_microseconds_and_counts_as_one_run(tmp_path):
    mod = load_module()
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"dual_pairs": [
        {"dual_ns": 5e6, "single_ns": 1.05e7},
        {"dual_ns": 6e6, "single_ns": 1.25e7},
        {"dual_ns": 7e6, "single_ns": 1.45e7}]}))
    s = mod.sustained_overall(p)
    assert s["reps"] == 1
    assert s["dual_med"] == 6000 and s["single_med"] == 12500


def test_levels_use_single_over_dual_for_every_measurement():
    mod = load_module()
    table = mod.levels([
        ("first", {"reps": 5, "dual_med": 5000.0, "single_med": 10413.0}),
        ("later", {"reps": 10, "dual_med": 6827.5, "single_med": 14724.5})])
    assert table[0] == ("first", 5, 5000.0, 10413.0, pytest.approx(10413 / 5000))
    assert table[1][4] == pytest.approx(14724.5 / 6827.5)


def test_single_move_is_measured_against_the_first_measurement():
    mod = load_module()
    up, down = mod.single_move([
        ("first", 5, 5000.0, 10000.0, 2.0),
        ("slower", 5, 5000.0, 12000.0, 2.4),
        ("quicker", 5, 5000.0, 9000.0, 1.8)])
    assert up == pytest.approx(1.2)
    assert down == pytest.approx(0.9)


def run_cli(*paths):
    return subprocess.run([sys.executable, str(SCRIPT), *[str(p) for p in paths]],
                          capture_output=True, text=True, check=False)


def test_cli_prints_levels_only_with_the_two_extra_inputs(tmp_path):
    p = write(tmp_path, "p.tsv", PAIRS_HEADER, [prow(4, 1, 4946, 10849, 2.19),
                                                prow(8, 1, 4951, 10864, 2.19)])
    d = write(tmp_path, "d.tsv", DIV_HEADER, [drow("disjoint", 1, 5010, 10683, 2.13),
                                              drow("identical", 1, 4963, 10300, 2.08)])
    c = write(tmp_path, "c.tsv", PAIRS_HEADER, [
        prow(6, 1, 6019, 11927, 1.98), prow(300, 1, 6827, 14724, 2.16)])
    j = tmp_path / "r.json"
    j.write_text(json.dumps({"dual_pairs": [
        {"dual_ns": 6.6848e6, "single_ns": 14.2553e6}]}))
    assert "levels" not in run_cli(p, d).stdout
    assert run_cli(p, d, c).returncode == 2
    r = run_cli(p, d, c, j)
    assert r.returncode == 0
    assert "levels" in r.stdout
    # against 10849: 14724 is up 35.7 percent, 10683 is down 1.5
    assert "+35.7%" in r.stdout and "-1.5%" in r.stdout
    printed = " ".join(r.stdout.split())
    # one run per measurement in this fixture
    for line in ("15:13 UTC sweep, 8 pairs 1 4951 10864 2.194",
                 "20:26 UTC A/B, 6 pairs 1 5010 10683 2.132",
                 "21:17 UTC sustained, 7200 pairs 1 6685 14255 2.132",
                 "21:27 UTC control, 300 pairs 1 6827 14724 2.157"):
        assert line in printed
