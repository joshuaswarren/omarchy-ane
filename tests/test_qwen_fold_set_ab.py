#!/usr/bin/env python3
"""Host checks for tools/qwen_fold_set_ab.py: the fold-set identity and
timing judges, arm-order helpers and program-set builders. Everything
runs on fabricated manifests and arm records; no decoder, session or
hardware is involved."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import pytest

import qwen_fold_set_ab as ab


def test_class_bytes():
    assert ab.class_bytes(1) == 1
    assert ab.class_bytes(3) == 4
    assert ab.class_bytes(2 ** 30) == 2 ** 30
    assert ab.class_bytes(2 ** 30 + 1) == 2 ** 31


def test_window_class_bytes(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.write_bytes(b"x" * 100)
    b.write_bytes(b"y" * 500)
    assert ab.window_class_bytes([a, b]) == 128 + 512


def test_default_order_alternates():
    order = ab.default_order(["F00", "S18"], 2)
    assert order == ["A", "F00", "S18", "A", "S18", "F00"]
    assert ab.check_order(order, ["F00", "S18"]) is None


def test_check_order_refusals():
    assert "start with the control" in ab.check_order(["F00"], ["F00"])
    # missing layout
    assert "not one A" in ab.check_order(["A", "F00"], ["F00", "S18"])
    # a layout twice in one round
    assert "not one A" in ab.check_order(["A", "F00", "F00"], ["F00"])
    # single layout round is fine
    assert ab.check_order(["A", "F00"], ["F00"]) is None


def test_build_sets(tmp_path):
    control = {"programs": [{"p": i} for i in range(3)]}
    layout = {"programs": [{"p": 0}, {"p": 1}], "fold_mapping": [[0], [1, 2]]}
    sets = ab.build_sets(control, {"S18": layout}, "/anec", "/ports", tmp_path)
    files = sets["A"]["files"]
    assert [f[2] for f in files] == ["prog_000", "prog_001", "prog_002"]
    # one-row mapping copies the control's file tuple
    assert sets["S18"]["files"][0] == files[0]
    # two-row mapping reads the folded pair under fold_root/<layout>/progNN
    folded = sets["S18"]["files"][1]
    assert folded[0] == tmp_path / "S18" / "prog01" / "program-0.anec"
    assert folded[2] == "prog_001_fold"


def test_build_sets_mapping_count(tmp_path):
    control = {"programs": [{}]}
    bad = {"programs": [{}, {}], "fold_mapping": [[0]]}
    with pytest.raises(Exception):
        ab.build_sets(control, {"X": bad}, "/a", "/p", tmp_path)


def test_loaded_paths_and_spares(tmp_path):
    # two real files so spare_loads can hash them
    anec = tmp_path / "p.anec"
    table = tmp_path / "p.json"
    anec.write_bytes(b"anec-bytes")
    table.write_bytes(b"table-bytes")
    control = {"programs": [{} for _ in range(3)]}
    layout = {"programs": [{}, {}], "fold_mapping": [[0], [1, 2]]}
    sets = ab.build_sets(control, {"S18": layout}, "/anec", "/ports", tmp_path)
    # swap the folded pair for the real files
    sets["S18"]["files"] = [sets["S18"]["files"][0], (anec, table, "prog_001_fold")]

    spares = ab.spare_loads(sets)
    assert len(spares) == 1
    name, a, t = spares[0]
    assert name.startswith("fold_") and a == anec and t == table

    loaded = ab.loaded_paths(sets, ["A", "S18"], spares)
    # 3 control programs + 1 folded anec (the spare's anec is the same
    # path, so it dedups); shared programs are held once
    assert len(loaded) == len(sets["A"]["files"]) + 1
    assert str(anec) in loaded


def arm_record(arm, programs, p50=1.0, tokens=None, steps=4):
    return {
        "arm": arm,
        "tokens": tokens if tokens is not None else [7, 8, 9, 10],
        "steps": steps,
        "logits_sha256": "ab" * 32,
        "logits_bytes": 4 * steps * 8,
        "step_p10_s": p50 * 0.9,
        "step_p50_s": p50,
        "step_p90_s": p50 * 1.1,
        "walls_s": [0.1] * steps,
        "exec_ms_per_program_median": {f"prog_{i:03d}": 1.0 + i for i in range(programs)},
        "kernel_stop": None,
        "boot_id_start": "boot-1",
        "boot_id_end": "boot-1",
        "bo_total_before": 100,
        "bo_total_after": 100,
        "exch_new": 0,
    }


def run_record():
    return {"boot_id_pre": "boot-1", "bo_loaded": 100, "kernel_stop": None, "exch_new": 0}


def test_judge_identity_happy_and_drift():
    ids = [7, 8, 9, 10]
    ident = [{"prompt": "p001",
              "A": {"tokens": ids, "exch_new": 0},
              "S18": {"tokens": ids, "exch_new": 0}}]
    bad, summ = ab.judge_identity(ident, ["A", "S18"], anchor=[7, 8],
                                  prompts=1, tokens=4)
    assert bad == []
    assert summ["prompts_with_ids_equal_to_control"]["S18"] == 1

    ident[0]["S18"]["tokens"] = [7, 8, 9, 11]
    bad, _ = ab.judge_identity(ident, ["A", "S18"], anchor=[7, 8],
                               prompts=1, tokens=4)
    assert any("differ from the control" in b for b in bad)


def test_judge_identity_anchor_and_kernel():
    ident = [{"prompt": "p001",
              "A": {"tokens": [1, 2, 3, 4], "exch_new": 0},
              "S18": {"tokens": [1, 2, 3, 4], "exch_new": 0}}]
    bad, _ = ab.judge_identity(ident, ["A", "S18"], anchor=[9, 9],
                               prompts=1, tokens=4)
    assert any("anchor" in b for b in bad)

    ident[0]["A"]["kernel_stop"] = ["stop line"]
    bad, _ = ab.judge_identity(ident, ["A", "S18"], anchor=[1, 2],
                               prompts=1, tokens=4)
    assert any("kernel STOP" in b for b in bad)


def test_judge_identity_control_ids_stand_in():
    ident = [{"prompt": "p001", "S18": {"tokens": [1, 2, 3, 4], "exch_new": 0}}]
    bad, summ = ab.judge_identity(ident, ["S18"], anchor=None, prompts=1,
                                  tokens=4, control_ids={"p001": [1, 2, 3, 4]})
    assert bad == []
    bad, _ = ab.judge_identity(ident, ["S18"], anchor=None, prompts=1, tokens=4)
    assert any("no control ids" in b for b in bad)


def test_judge_timing_happy():
    layouts = {"A": {"n": 2, "mapping": [[0], [1]]},
               "S18": {"n": 1, "mapping": [[0, 1]]}}
    order = ["A", "S18"]
    records = [arm_record("A", 2, p50=1.0), arm_record("S18", 1, p50=0.5)]
    bad, report = ab.judge_timing(records, run_record(), layouts, order,
                                  steps=4, anchor=None)
    assert bad == []
    assert report["rounds"] == 1
    lay = report["layouts"]["S18"]
    # control exec medians prog_000=1.0 + prog_001=2.0 replaced by folded prog_000=1.0
    assert lay["exec_saved_per_fold"][0]["saved_ms"] == pytest.approx(2.0)
    assert lay["exec_saved_total_ms"] == pytest.approx(2.0)


def test_judge_timing_boot_and_bo_gates():
    layouts = {"A": {"n": 1, "mapping": [[0]]},
               "S18": {"n": 1, "mapping": [[0]]}}
    order = ["A", "S18"]
    records = [arm_record("A", 1), arm_record("S18", 1)]
    records[1]["boot_id_end"] = "boot-2"
    bad, _ = ab.judge_timing(records, run_record(), layouts, order,
                             steps=4, anchor=None)
    assert any("different boot ids" in b for b in bad)

    records[1]["boot_id_end"] = "boot-1"
    records[0]["bo_total_after"] = 200
    bad, _ = ab.judge_timing(records, run_record(), layouts, order,
                             steps=4, anchor=None)
    assert any("bo_total_after" in b for b in bad)


def test_judge_timing_order_and_count():
    layouts = {"A": {"n": 1, "mapping": [[0]]}, "S18": {"n": 1, "mapping": [[0]]}}
    bad, _ = ab.judge_timing([arm_record("A", 1)], run_record(), layouts,
                             ["A", "S18"], steps=4, anchor=None)
    assert any("need exactly" in b for b in bad)

    records = [arm_record("S18", 1), arm_record("A", 1)]
    bad, _ = ab.judge_timing(records, run_record(), layouts, ["A", "S18"],
                             steps=4, anchor=None)
    assert any("arm order" in b for b in bad)


def test_single_arm_report():
    records = [arm_record("A", 2, p50=1.0), arm_record("A", 2, p50=1.2)]
    rep = ab.single_arm_report(records)
    assert rep["arm"] == "A"
    assert rep["step_p50_s"] == [1.0, 1.2]
    assert rep["spread"] == pytest.approx(0.2)
    assert rep["exec_ms_median"]["prog_000"] == 1.0


def test_speed_report_outside_spread():
    layouts = {"A": {"n": 1, "mapping": [[0]]},
               "F00": {"n": 1, "mapping": [[0]]}}
    order = ["A", "F00", "A", "F00"]
    records = [arm_record("A", 1, p50=1.00), arm_record("F00", 1, p50=1.30),
               arm_record("A", 1, p50=1.02), arm_record("F00", 1, p50=1.31)]
    rep = ab.speed_report(records, layouts, order)
    lay = rep["layouts"]["F00"]
    assert lay["median_ratio"] == pytest.approx(1.3, abs=0.01)
    # control spread ~0.02, layout ratio 1.3 -> outside the spread
    assert lay["outside_control_spread"] is True
