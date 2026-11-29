#!/usr/bin/env python3
"""Host checks for tools/qwen_fold_set_compare.py: the two-boot fold-set
exec report. Control/layout summaries and the layout manifest are
fabricated so each check is deterministic; refusals go through main() on
real files because the recorded control sha is checked against the file
bytes."""

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import pytest

from qwen_fold_set_compare import compare, validate, main


def med(rng, progs):
    return {
        "exec_ms_median": {f"prog_{i:03d}": v for i, v in progs.items()},
        "exec_ms_range": {f"prog_{i:03d}": [v - rng, v + rng] for i, v in progs.items()},
        "step_p50_s": [1.0, 1.1, 1.2],
        "spread": 0.1,
    }


def control():
    return {"frozen": True, "failures": [],
            "timing": med(0.05, {0: 10.0, 1: 20.0, 2: 30.0})}


def layout():
    return {"frozen": True, "failures": [], "identity": {"tokens": "equal", "logits": "equal"},
            "inputs": {"control_summary_sha256": "x"},
            "timing": med(0.05, {0: 40.0, 1: 21.0})}


MANIFEST = {"fold_mapping": [[0, 1], [2]]}  # prog_000 folds control 0+1 (30ms -> 40ms? no: 10+20=30, layout 40)


def test_happy_path_fold_and_shared():
    c, l = control(), layout()
    # fold: layout prog_000 replaces control prog_000+prog_001 (10+20=30ms, folded 40ms -> saved -10)
    # shared: layout prog_001 == control prog_002 (30 vs 21 -> drift -0.3, not comparable)
    rep = compare(c, l, {"fold_mapping": [[0, 1], [2]]})
    fold = rep["exec"]["per_fold"][0]
    assert fold["replaced_ms"] == 30.0 and fold["folded_ms"] == 40.0
    assert fold["saved_ms"] == -10.0
    assert rep["exec"]["saved_total_ms"] == -10.0
    assert rep["exec"]["outside_noise"] is False  # -10 > noise fails
    assert rep["identity"]["layout_identity"] == {"tokens": "equal", "logits": "equal"}


def test_saved_exceeding_noise_is_outside_noise():
    c, l = control(), layout()
    l["timing"]["exec_ms_median"]["prog_000"] = 5.0  # saved = 30-5 = 25 >> noise
    rep = compare(c, l, {"fold_mapping": [[0, 1], [2]]})
    assert rep["exec"]["saved_total_ms"] == 25.0
    assert rep["exec"]["outside_noise"] is True


def test_shared_program_drift_marks_boots_incomparable():
    c, l = control(), layout()
    l["timing"]["exec_ms_median"]["prog_001"] = 28.0  # vs control 30: drift -0.0667 > 0.05
    rep = compare(c, l, {"fold_mapping": [[0, 1], [2]]})
    shared = rep["exec"]["shared_programs"][0]
    assert shared["drift"] == pytest.approx(-0.0667, abs=1e-4)
    assert rep["exec"]["boots_comparable"] is False


def test_small_drift_stays_comparable_and_step_screen():
    c, l = control(), layout()
    l["timing"]["exec_ms_median"]["prog_001"] = 30.5  # drift +1.7%
    l["timing"]["step_p50_s"] = [2.0, 2.0, 2.0]      # ratio ~1.8 vs p50 1.1, outside both spreads
    rep = compare(c, l, {"fold_mapping": [[0, 1], [2]]})
    assert rep["exec"]["boots_comparable"] is True
    assert rep["step"]["outside_both_spreads"] is True
    assert rep["step"]["ratio"] == pytest.approx(2.0 / 1.1, abs=1e-3)


def test_validate_refusals():
    c, l = control(), layout()
    assert validate(c, l, "x") == []
    bad = control(); bad["frozen"] = False
    assert "not a frozen run" in validate(bad, l, "x")[0]
    bad = control(); bad["failures"] = ["prog_001 oom"]
    assert "lists failures" in validate(bad, l, "x")[0]
    problems = validate(c, l, "different-sha")
    assert any("was made against control summary" in p for p in problems)


def test_main_end_to_end_and_sha_binding(tmp_path):
    c, l = control(), layout()
    cp = tmp_path / "control.json"; cp.write_text(json.dumps(c))
    l["inputs"]["control_summary_sha256"] = hashlib.sha256(cp.read_bytes()).hexdigest()
    lp = tmp_path / "layout.json"; lp.write_text(json.dumps(l))
    mp = tmp_path / "manifest.json"; mp.write_text(json.dumps(MANIFEST))
    assert main([str(cp), str(lp), str(mp)]) == 0
    # a different control file on disk breaks the sha binding -> rc 2
    c2 = control(); c2["timing"]["exec_ms_median"]["prog_000"] = 11.0
    cp2 = tmp_path / "other.json"; cp2.write_text(json.dumps(c2))
    assert main([str(cp2), str(lp), str(mp)]) == 2


def test_non_one_arm_summary_refuses(tmp_path):
    c = control(); del c["timing"]["exec_ms_median"]
    l = layout()
    cp = tmp_path / "c.json"; cp.write_text(json.dumps(c))
    l["inputs"]["control_summary_sha256"] = hashlib.sha256(cp.read_bytes()).hexdigest()
    lp = tmp_path / "l.json"; lp.write_text(json.dumps(l))
    mp = tmp_path / "m.json"; mp.write_text(json.dumps(MANIFEST))
    assert main([str(cp), str(lp), str(mp)]) == 2
    with pytest.raises(ValueError, match="not a one-arm run"):
        compare(c, l, MANIFEST)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
