"""Tests for the mix-controlled Dual-ANE sweep analyzer and its spec builder."""

import importlib.util
import json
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


analyze = _load("analyze-mix.py")
builder = _load("mk-mix-specs.py")

BASES = {"A": 1000, "B": 1100, "C": 1200, "D": 1300, "AB": 2000, "CD": 2100, "FULL": 4000}
NS = {"A": 4, "B": 4, "C": 4, "D": 4, "AB": 8, "CD": 8, "FULL": 16}
LABELS = ["A", "B", "C", "D", "AB", "CD", "FULL"]


def row(rep, pos, label, n, dual, single=1000, ratio=1.0, rc=0, bad=0, fw=0, wedge=0):
    return {"rep": rep, "pos": pos, "label": label, "n": n, "dual_us": dual,
            "single_us": single, "ratio": ratio, "gpu_before": 50, "gpu_after": 50,
            "rc": rc, "bad_lines": bad, "fw_warn": fw, "wedge_lines": wedge}


def full_rep(rep, offset=0):
    """One rep of the 7-entry design, rotated exactly as the sweep script rotates it."""
    rows = []
    for idx in range(len(LABELS)):
        pos = (idx + rep - 1) % len(LABELS) + 1
        label = LABELS[pos - 1]
        rows.append(row(rep, pos, label, NS[label], BASES[label] + offset))
    return rows


def write(tmp_path, rows):
    path = tmp_path / "summary.tsv"
    lines = ["\t".join(COLS)]
    for rec in rows:
        lines.append("\t".join(str(rec[col]) for col in COLS))
    path.write_text("\n".join(lines) + "\n")
    return str(path)


def programs():
    return [{"file": "/lib/firmware/w7rwf-%d.anep" % i} for i in range(32)]


def test_load_reads_tabs_and_numbers(tmp_path):
    rows = analyze.load(write(tmp_path, [row(1, 1, "A", 4, 1000)]))
    assert len(rows) == 1
    assert rows[0]["label"] == "A"
    assert rows[0]["dual_us"] == 1000
    assert rows[0]["n"] == 4
    assert rows[0]["ratio"] == 1.0


def test_level_sums_add_each_levels_specs(tmp_path):
    sums = analyze.level_sums(analyze.load(write(tmp_path, full_rep(1) + full_rep(2, offset=10))))
    assert sums[1] == {"n4": 4600, "n8": 4100, "n16": 4000}
    assert sums[2] == {"n4": 4640, "n8": 4120, "n16": 4010}


def test_a_rep_missing_a_spec_is_left_out(tmp_path):
    rows = [r for r in full_rep(1) if r["label"] != "D"]
    summary = analyze.summarize(analyze.load(write(tmp_path, rows)))
    assert summary["reps"] == 0
    assert summary["levels"] == {}


def test_a_failed_invocation_is_not_summed(tmp_path):
    rows = full_rep(1)
    for rec in rows:
        if rec["label"] == "B":
            rec["rc"] = 1
    summary = analyze.summarize(analyze.load(write(tmp_path, rows)))
    assert summary["reps"] == 0
    assert summary["failed"] == 1


def test_a_bad_kernel_line_is_not_summed(tmp_path):
    rows = full_rep(1)
    for rec in rows:
        if rec["label"] == "CD":
            rec["bad_lines"] = 1
    summary = analyze.summarize(analyze.load(write(tmp_path, rows)))
    assert summary["reps"] == 0
    assert summary["failed"] == 1


def test_a_wedged_invocation_is_not_summed(tmp_path):
    # wedge_lines>0 with rc=0 and bad_lines=0: the wedge signature came from the dmesg delta or the
    # bench log while the call still completed - the row the sweep's stop branch records and rejects.
    rows = full_rep(1)
    for rec in rows:
        if rec["label"] == "B":
            rec["wedge_lines"] = 1
    summary = analyze.summarize(analyze.load(write(tmp_path, rows)))
    assert summary["reps"] == 0
    assert summary["failed"] == 1
    assert "B" not in summary["labels"]


def test_level_summary_reports_medians_and_per_call(tmp_path):
    levels = analyze.level_summary(analyze.load(write(tmp_path, full_rep(1) + full_rep(2, offset=10))))
    assert levels["n4"]["median"] == 4620
    assert levels["n4"]["per_call"] == 4620 / 16.0
    assert levels["n8"]["median"] == 4110
    assert levels["n16"]["median"] == 4005
    assert levels["n4"]["reps"] == 2


def test_ratios_compare_each_level_against_n16(tmp_path):
    summary = analyze.summarize(analyze.load(write(tmp_path, full_rep(1) + full_rep(2, offset=10))))
    assert summary["ratios"]["n16_over_n4"] == pytest.approx(4005 / 4620)
    assert summary["ratios"]["n16_over_n8"] == pytest.approx(4005 / 4110)


def test_label_medians(tmp_path):
    meds = analyze.label_medians(analyze.load(write(tmp_path, full_rep(1) + full_rep(2, offset=10))))
    assert meds == {"A": 1005, "AB": 2005, "B": 1105, "C": 1205,
                    "CD": 2105, "D": 1305, "FULL": 4005}


def test_position_effect_normalises_by_label(tmp_path):
    rows = [row(1, 1, "A", 4, 100), row(1, 2, "B", 4, 300),
            row(2, 1, "B", 4, 100), row(2, 2, "A", 4, 200)]
    effect = analyze.position_effect(analyze.load(write(tmp_path, rows)))
    assert effect[1] == pytest.approx((100 / 150 + 100 / 200) / 2)
    assert effect[2] == pytest.approx((300 / 200 + 200 / 150) / 2)
    assert effect[2] > effect[1]


def test_label_median_ignores_an_outlier(tmp_path):
    rows = [row(1, 1, "A", 4, 1000), row(2, 2, "A", 4, 1000), row(3, 3, "A", 4, 5000)]
    meds = analyze.label_medians(analyze.load(write(tmp_path, rows)))
    assert meds["A"] == 1000


def test_level_median_ignores_an_outlier(tmp_path):
    rows = full_rep(1) + full_rep(2, offset=10) + full_rep(3)
    for rec in rows:
        if rec["rep"] == 3 and rec["label"] == "B":
            rec["dual_us"] += 3000
    levels = analyze.level_summary(analyze.load(write(tmp_path, rows)))
    assert levels["n4"]["reps"] == 3
    assert levels["n4"]["median"] == 4640


def test_position_median_ignores_an_outlier(tmp_path):
    rows = [row(1, 1, "A", 4, 100), row(1, 2, "B", 4, 100), row(1, 3, "C", 4, 100),
            row(2, 1, "B", 4, 100), row(2, 2, "C", 4, 500), row(2, 3, "A", 4, 100),
            row(3, 1, "C", 4, 100), row(3, 2, "A", 4, 100), row(3, 3, "B", 4, 100)]
    effect = analyze.position_effect(analyze.load(write(tmp_path, rows)))
    assert effect[1] == pytest.approx(1.0)
    assert effect[2] == pytest.approx(1.0)
    assert effect[3] == pytest.approx(1.0)


def test_subsets_hold_8_and_16_programs_with_the_source_mapping():
    groups = builder.subsets(programs())
    assert sorted(groups) == ["specA.json", "specAB.json", "specB.json",
                              "specC.json", "specCD.json", "specD.json"]
    for name in ("specA.json", "specB.json", "specC.json", "specD.json"):
        assert len(groups[name]) == 8
    for name in ("specAB.json", "specCD.json"):
        assert len(groups[name]) == 16
    for group in groups.values():
        half = len(group) // 2
        assert all(builder.number(p) < 16 for p in group[:half])
        assert all(builder.number(p) >= 16 for p in group[half:])


def test_each_level_covers_the_32_programs_once():
    groups = builder.subsets(programs())
    builder.check(programs(), groups)
    files = sorted(p["file"] for p in programs())
    for names in (builder.N4, builder.N8):
        covered = sorted(p["file"] for name in names for p in groups[name])
        assert covered == files


def test_check_names_the_engine_0_mapping_violation():
    groups = builder.subsets(programs())
    groups["specA.json"] = groups["specA.json"][4:] + groups["specA.json"][4:]
    with pytest.raises(ValueError, match="puts a 16-31 program on engine 0"):
        builder.check(programs(), groups)


def test_check_names_the_engine_1_mapping_violation():
    groups = builder.subsets(programs())
    groups["specA.json"] = groups["specA.json"][:4] + groups["specA.json"][:4]
    with pytest.raises(ValueError, match="puts a 0-15 program on engine 1"):
        builder.check(programs(), groups)


def test_check_rejects_a_duplicated_program():
    groups = builder.subsets(programs())
    groups["specD.json"] = list(groups["specA.json"])
    with pytest.raises(ValueError):
        builder.check(programs(), groups)


def test_subsets_rejects_a_short_spec():
    with pytest.raises(ValueError):
        builder.subsets(programs()[:16])


def test_main_writes_six_specs(tmp_path):
    src = tmp_path / "spec32.json"
    src.write_text(json.dumps({"programs": programs()}))
    assert builder.main(["mk-mix-specs.py", str(src), str(tmp_path)]) == 0
    written = sorted(p.name for p in tmp_path.iterdir() if p.name != "spec32.json")
    assert written == ["specA.json", "specAB.json", "specB.json",
                       "specC.json", "specCD.json", "specD.json"]
    assert len(json.loads((tmp_path / "specA.json").read_text())["programs"]) == 8
    assert len(json.loads((tmp_path / "specCD.json").read_text())["programs"]) == 16
