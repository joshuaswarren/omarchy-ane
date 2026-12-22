import importlib.util
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "receipts" / "2026-12-22-m6-dual-ane-uptime" / "scripts"
sys.path.insert(0, str(SCRIPTS))

spec = importlib.util.spec_from_file_location("compare_uptime", SCRIPTS / "compare-uptime.py")
assert spec is not None and spec.loader is not None
cu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cu)

COLS = ["n", "rep", "dual_us", "single_us", "ratio", "gpu_before", "gpu_after",
        "rc", "bad_lines", "fw_warn"]


def write_tsv(tmp_path, name, rows):
    lines = ["\t".join(COLS)]
    for row in rows:
        lines.append("\t".join(str(row.get(c, "")) for c in COLS))
    path = tmp_path / name
    path.write_text("\n".join(lines) + "\n")
    return path


def row(n, rep, dual, single, ratio, rc=0, bad=0, fw=0):
    return {"n": n, "rep": rep, "dual_us": dual, "single_us": single,
            "ratio": ratio, "rc": rc, "bad_lines": bad, "fw_warn": fw}


def test_per_n_uses_medians_not_means(tmp_path):
    rows = [row(4, 1, 1000, 2000, 2.0), row(4, 2, 1200, 2400, 2.0),
            row(4, 3, 5000, 10000, 2.0)]
    stats = cu.per_n(cu.load(write_tsv(tmp_path, "a.tsv", rows)))
    assert stats[4]["dual_med"] == 1200
    assert stats[4]["single_med"] == 2400
    assert stats[4]["reps"] == 3


def test_per_n_reports_ratio_spread_and_fw_sum(tmp_path):
    rows = [row(8, 1, 2000, 4000, 2.0, fw=3), row(8, 2, 2100, 4200, 1.9, fw=4)]
    stats = cu.per_n(cu.load(write_tsv(tmp_path, "b.tsv", rows)))
    assert stats[8]["ratio_med"] == 1.95
    assert stats[8]["ratio_min"] == 1.9
    assert stats[8]["ratio_max"] == 2.0
    assert stats[8]["fw_sum"] == 7


def test_ratio_median_ignores_an_outlier(tmp_path):
    rows = [row(8, 1, 2000, 4000, 2.0), row(8, 2, 2000, 4000, 2.0),
            row(8, 3, 2000, 4000, 5.0)]
    stats = cu.per_n(cu.load(write_tsv(tmp_path, "d.tsv", rows)))
    assert stats[8]["ratio_med"] == 2.0


def test_a_failed_invocation_is_excluded(tmp_path):
    rows = [row(4, 1, 1000, 2000, 2.0), row(4, 2, 9999, 9999, 1.0, rc=1)]
    stats = cu.per_n(cu.load(write_tsv(tmp_path, "c.tsv", rows)))
    assert stats[4]["reps"] == 1
    assert stats[4]["dual_med"] == 1000


def test_a_row_with_a_bad_kernel_line_is_excluded(tmp_path):
    rows = [row(4, 1, 1000, 2000, 2.0), row(4, 2, 8888, 8888, 1.0, bad=2)]
    stats = cu.per_n(cu.load(write_tsv(tmp_path, "d.tsv", rows)))
    assert stats[4]["reps"] == 1
    assert stats[4]["dual_med"] == 1000


def test_a_row_without_a_dual_median_is_excluded(tmp_path):
    rows = [row(4, 1, 1000, 2000, 2.0), row(4, 2, "", "", "")]
    stats = cu.per_n(cu.load(write_tsv(tmp_path, "e.tsv", rows)))
    assert stats[4]["reps"] == 1


def test_compare_reports_relative_change_per_n(tmp_path):
    old = cu.per_n(cu.load(write_tsv(tmp_path, "old.tsv", [row(16, 1, 5000, 10000, 2.0)])))
    new = cu.per_n(cu.load(write_tsv(tmp_path, "new.tsv", [row(16, 1, 5000, 10000, 2.2)])))
    table = cu.compare(old, new)
    assert len(table) == 1
    entry = table[0]
    assert entry["n"] == 16
    assert entry["ratio_old"] == 2.0
    assert entry["ratio_new"] == 2.2
    assert abs(entry["delta_pct"] - 10.0) < 1e-9


def test_compare_skips_an_n_present_in_only_one_run(tmp_path):
    old = cu.per_n(cu.load(write_tsv(tmp_path, "old2.tsv", [row(4, 1, 1000, 2000, 2.0)])))
    new = cu.per_n(cu.load(write_tsv(tmp_path, "new2.tsv", [row(8, 1, 2000, 4000, 2.0)])))
    assert cu.compare(old, new) == []


def test_cli_prints_both_runs_and_exits_zero(tmp_path):
    old = write_tsv(tmp_path, "old3.tsv", [row(4, 1, 1000, 2000, 2.0)])
    new = write_tsv(tmp_path, "new3.tsv", [row(4, 1, 1000, 2000, 2.1)])
    result = subprocess.run([sys.executable, str(SCRIPTS / "compare-uptime.py"),
                             str(old), str(new)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "2.000" in result.stdout and "2.100" in result.stdout
