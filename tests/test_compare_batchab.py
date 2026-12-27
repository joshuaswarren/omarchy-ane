import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "receipts" / "2026-12-22-m6-dual-ane-batchab-rerun" / "scripts"
sys.path.insert(0, str(SCRIPTS))

spec = importlib.util.spec_from_file_location("compare_batchab", SCRIPTS / "compare-batchab.py")
assert spec is not None and spec.loader is not None
cb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cb)

COLS = ["rep", "one_batch_us", "one_ratio", "four_batch_us", "ratio",
        "gpu_before", "gpu_after", "rc", "bad_lines", "fw_warn"]
ARM_COLS = ["rep", "arm", "dual_us", "single_us", "ratio"]


def write_tsv(tmp_path, name, cols, rows):
    lines = ["\t".join(cols)]
    for row in rows:
        lines.append("\t".join(str(row.get(c, "")) for c in cols))
    path = tmp_path / name
    path.write_text("\n".join(lines) + "\n")
    return path


def row(rep, one, four, ratio, rc=0, bad=0, fw=0, one_ratio=2.0):
    return {"rep": rep, "one_batch_us": one, "one_ratio": one_ratio, "four_batch_us": four,
            "ratio": ratio, "gpu_before": 90, "gpu_after": 90, "rc": rc, "bad_lines": bad,
            "fw_warn": fw}


def arm_row(rep, arm, dual, single=2000, ratio=2.0):
    return {"rep": rep, "arm": arm, "dual_us": dual, "single_us": single, "ratio": ratio}


def test_summarize_uses_medians_not_means(tmp_path):
    rows = [row(1, 1000, 1000, 1.0), row(2, 1200, 1200, 1.0), row(3, 5000, 5000, 1.0)]
    s = cb.summarize(cb.load(write_tsv(tmp_path, "a.tsv", COLS, rows)))
    assert s["reps"] == 3
    assert s["one_med"] == 1200
    assert s["four_med"] == 1200
    assert s["ratio_med"] == 1.0


def test_summarize_reports_ratio_span_and_counters(tmp_path):
    rows = [row(1, 5076, 5086, 0.998, fw=2), row(2, 5002, 5074, 0.986, fw=3)]
    s = cb.summarize(cb.load(write_tsv(tmp_path, "b.tsv", COLS, rows)))
    assert s["ratio_min"] == 0.986
    assert s["ratio_max"] == 0.998
    assert s["ratio_span"] == 0.012
    assert s["fw_sum"] == 5
    assert s["bad_sum"] == 0
    assert s["rc_sum"] == 0


def test_rows_with_nonzero_rc_or_bad_lines_are_excluded(tmp_path):
    rows = [row(1, 1000, 1000, 1.0),
            row(2, 2000, 2000, 1.0, rc=1),
            row(3, 3000, 3000, 1.0, bad=2)]
    s = cb.summarize(cb.load(write_tsv(tmp_path, "c.tsv", COLS, rows)))
    assert s["reps"] == 1
    assert s["one_med"] == 1000


def test_a_row_missing_the_one_arm_is_excluded(tmp_path):
    rows = [row(1, 1000, 1000, 1.0), row(2, "NA", 2000, 1.0)]
    s = cb.summarize(cb.load(write_tsv(tmp_path, "d1.tsv", COLS, rows)))
    assert s["reps"] == 1
    assert s["one_med"] == 1000


def test_a_row_missing_the_four_arm_is_excluded(tmp_path):
    rows = [row(1, 1000, 1000, 1.0), row(2, 3000, "NA", 1.0)]
    s = cb.summarize(cb.load(write_tsv(tmp_path, "d2.tsv", COLS, rows)))
    assert s["reps"] == 1
    assert s["four_med"] == 1000


def test_a_row_missing_its_ratio_is_excluded(tmp_path):
    rows = [row(1, 1000, 1000, 1.0), row(2, 3000, 3000, "NA")]
    s = cb.summarize(cb.load(write_tsv(tmp_path, "d3.tsv", COLS, rows)))
    assert s["reps"] == 1
    assert s["ratio_med"] == 1.0


def test_ratio_med_is_the_median_not_the_mean(tmp_path):
    rows = [row(1, 1000, 1000, 1.0), row(2, 1000, 1000, 1.0), row(3, 5000, 5000, 5.0)]
    s = cb.summarize(cb.load(write_tsv(tmp_path, "f.tsv", COLS, rows)))
    assert s["ratio_med"] == 1.0
    assert s["ratio_max"] == 5.0


def test_change_is_relative_to_the_earlier_run(tmp_path):
    earlier = cb.summarize(cb.load(write_tsv(
        tmp_path, "e.tsv", COLS, [row(1, 6649, 6136, 1.083)])))
    later = cb.summarize(cb.load(write_tsv(
        tmp_path, "l.tsv", COLS, [row(1, 4666, 5086, 0.917)])))
    c = cb.change(earlier, later)
    assert c["one_pct"] == -29.82
    assert c["four_pct"] == -17.11
    assert c["ratio_old"] == 1.083
    assert c["ratio_new"] == 0.917


def test_arm_stats_report_median_and_max_over_min(tmp_path):
    rows = [arm_row(1, "B", 1229), arm_row(2, "B", 1267), arm_row(3, "B", 1161)]
    stats = cb.arm_stats(write_tsv(tmp_path, "arms.tsv", ARM_COLS, rows))
    assert stats["B"]["med"] == 1229
    assert stats["B"]["min"] == 1161
    assert stats["B"]["max"] == 1267
    assert stats["B"]["max_over_min"] == 1.091


def test_arm_stats_keep_arms_apart(tmp_path):
    rows = [arm_row(1, "A", 1287), arm_row(1, "B", 2241)]
    stats = cb.arm_stats(write_tsv(tmp_path, "arms2.tsv", ARM_COLS, rows))
    assert stats["A"]["med"] == 1287
    assert stats["B"]["med"] == 2241


def test_main_rejects_a_wrong_argument_count():
    assert cb.main(["compare-batchab.py"]) == 2
