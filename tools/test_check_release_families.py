#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""Focused unit tests for check_release_families."""
import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import check_release_families as C

# The release manifest as it ships today: the M1 and M2 families enabled, one
# opt-in non-ANE overlay, and no M3 or M6 row.
TODAY = """\
# PREFIX  SOURCE                          STATE
t8103     t8103-ane.dts                   enabled
t6000     t6000-ane.dts                   enabled
t6001     t6001-ane.dts                   enabled
t6002     t6002-ane.dts                   enabled
t8112     t8112-ane.dts                   enabled
t6020     t6020-ane.dts                   enabled
t6021     t6021-ane.dts                   enabled
t6021     t6021-uboot-serial-stdin.dts    opt-in
t6022     t6022-ane.dts                   enabled
t6002     t6002-ane-die1.dts              enabled
"""


def run(manifest_text, data_socs=()):
    """check() over a temp tree; returns (exit, stdout, stderr)."""
    with tempfile.TemporaryDirectory() as td:
        manifest = Path(td) / "overlays"
        manifest.write_text(manifest_text)
        data = Path(td) / "ane-soc"
        data.mkdir()
        for soc in data_socs:
            (data / f"{soc}.json").write_text('{"state": "data-only"}')
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = C.check(manifest, data)
            except C.Refuse as e:
                print(f"FAIL: {e}", file=sys.stderr)
                code = 1
    return code, out.getvalue(), err.getvalue()


def run_json(manifest_text, data_socs=()):
    """main(--json) over a temp tree; returns (exit, stdout, stderr)."""
    with tempfile.TemporaryDirectory() as td:
        manifest = Path(td) / "overlays"
        manifest.write_text(manifest_text)
        data = Path(td) / "ane-soc"
        data.mkdir()
        for soc in data_socs:
            (data / f"{soc}.json").write_text('{"state": "data-only"}')
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = C.main(["--manifest", str(manifest), "--data-dir", str(data), "--json"])
    return code, out.getvalue(), err.getvalue()


def test_real_manifest_parses():
    rows = C.rows(ROOT / "packaging/dt/overlays")
    assert rows, "the release manifest has no rows"
    assert all(state in C.STATES for _prefix, state in rows)


def test_four_families_pass():
    code, out, _err = run(TODAY + "t8122     t8122-ane.dts                   enabled\n"
                                "t8152     t8152-ane.dts                   enabled\n")
    assert code == 0, out
    for family in ("M1", "M2", "M3", "M6"):
        assert family in out, (family, out)
    assert out.startswith("ok: the release manifest keeps 4 chip families on by default")


def test_below_four_names_missing():
    code, _out, err = run(TODAY)
    assert code == 1
    assert "2 chip families on by default (M1, M2)" in err
    assert "M3 is not on by default: no enabled overlay row for t6030, t6031, t6032, t6034, t8122" in err
    assert "M6 is not on by default: no enabled overlay row for t8152" in err
    assert "promote_chip.py --chip SOC --to default-on" in err


def test_opt_in_and_disabled_do_not_count():
    code, _out, err = run("t8103     t8103-ane.dts                   enabled\n"
                          "t8112     t8112-ane.dts                   opt-in\n"
                          "t8122     t8122-ane.dts                   opt-in\n"
                          "t8152     t8152-ane.dts                   disabled\n")
    assert code == 1
    assert "1 chip family on by default (M1)" in err
    for family in ("M2", "M3", "M6"):
        assert f"{family} is not on by default" in err


def test_a_required_family_beats_an_optional_one():
    # Four families on by default is not enough when one of them is M4 and a
    # required family is missing: the gate keeps the required four.
    code, _out, err = run(TODAY + "t8132     t8132-ane.dts                   enabled\n")
    assert code == 1
    assert "3 chip families on by default (M1, M2, M4)" in err
    assert "M3 is not on by default" in err and "M6 is not on by default" in err


def test_enabled_data_only_soc_refused():
    code, _out, err = run(TODAY + "t8152     t8152-ane.dts                   enabled\n",
                          data_socs=("t8152",))
    assert code == 1
    assert "t8152 is enabled" in err and "data-only" in err


def test_unknown_prefix_refused():
    code, _out, err = run(TODAY + "t9999     t9999-ane.dts                   enabled\n")
    assert code == 1
    assert "t9999 is not a Mac SoC" in err


def test_bad_state_refused():
    code, _out, err = run(TODAY + "t8152     t8152-ane.dts                   maybe\n")
    assert code == 1
    assert "state 'maybe' is not one of" in err


def test_malformed_row_refused():
    code, _out, err = run(TODAY + "t8152 t8152-ane.dts\n")
    assert code == 1
    assert "expected 'PREFIX SOURCE STATE'" in err


def test_json_always_lists_the_four_required_families():
    # G48: the CI job emits a release manifest JSON that names M1, M2, M3 and
    # M6 with default_on each -- today that is true, true, false, false, and
    # the gate exit stays 1 until the M3 and M6 promotions land.
    code, out, err = run_json(TODAY)
    assert code == 1
    doc = json.loads(out)
    assert doc["required"] == ["M1", "M2", "M3", "M6"]
    # every family the gate knows is in the document, so a reader can tell a
    # family that does not exist yet from one that was dropped
    assert set(doc["families"]) == {"M1", "M2", "M3", "M4", "M5", "M6"}
    assert doc["families"]["M1"] == {"default_on": True, "socs": ["t6000", "t6001", "t6002", "t8103"]}
    assert doc["families"]["M2"] == {"default_on": True, "socs": ["t6020", "t6021", "t6022", "t8112"]}
    for fam in ("M3", "M4", "M5", "M6"):
        assert doc["families"][fam] == {"default_on": False, "socs": []}
    assert "M3 is not on by default" in err and "M6 is not on by default" in err


def test_json_marks_all_four_true_when_promoted():
    code, out, _err = run_json(TODAY + "t8122     t8122-ane.dts                   enabled\n"
                                       "t8152     t8152-ane.dts                   enabled\n")
    assert code == 0
    doc = json.loads(out)
    for fam in ("M1", "M2", "M3", "M6"):
        assert doc["families"][fam]["default_on"] is True, doc
    assert doc["families"]["M3"]["socs"] == ["t8122"]
    assert doc["families"]["M6"]["socs"] == ["t8152"]


def test_json_stdout_is_pure_even_when_the_gate_fails():
    code, out, err = run_json(TODAY)
    assert code == 1
    json.loads(out)  # the whole stdout is one JSON document, no FAIL text mixed in
    assert "FAIL:" not in out and "FAIL:" in err


def test_json_refused_manifest_emits_nothing():
    # An enabled row over a data-only record is a lie: nothing is emitted, the
    # refusal is the whole answer.
    code, out, err = run_json(TODAY + "t8152     t8152-ane.dts                   enabled\n",
                              data_socs=("t8152",))
    assert code == 1
    assert out == ""
    assert "data-only" in err


def test_missing_manifest_refused():
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = C.main(["--manifest", "/nonexistent/overlays"])
    assert code == 1
    assert "cannot read the release manifest" in err.getvalue()


TESTS = [test_real_manifest_parses, test_four_families_pass, test_below_four_names_missing,
         test_opt_in_and_disabled_do_not_count, test_a_required_family_beats_an_optional_one,
         test_enabled_data_only_soc_refused, test_unknown_prefix_refused, test_bad_state_refused,
         test_malformed_row_refused, test_missing_manifest_refused,
         test_json_always_lists_the_four_required_families, test_json_marks_all_four_true_when_promoted,
         test_json_stdout_is_pure_even_when_the_gate_fails, test_json_refused_manifest_emits_nothing]

if __name__ == "__main__":
    for test in TESTS:
        test()
        print(f"ok    {test.__name__}")
    print("test_check_release_families: ok")
