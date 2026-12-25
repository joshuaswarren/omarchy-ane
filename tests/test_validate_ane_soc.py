#!/usr/bin/env python3
"""Host checks for tools/validate_ane_soc.py. No device.

Every data leaf must be a source envelope ({v, src} or {v: null, reason}),
top-level keys and the sources list have their own schema, and every leaf
src id must resolve against sources[]. Files are fabricated under tmp_path;
the filename must equal doc['soc'].
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import validate_ane_soc as vas  # noqa: E402

SHA = "a" * 64


def doc(**over):
    d = {
        "soc": "t9999",
        "generation": {"v": "h99", "src": "s1"},
        "boards": [{"v": ["j1"], "src": "s1"}],
        "state": "data-only",
        "sources": [{"id": "s1", "kind": "hw-adt", "ref": "receipts/x", "sha256": SHA}],
    }
    d.update(over)
    return d


def write(tmp_path, d, name="t9999.json") -> Path:
    p = tmp_path / name
    p.write_text(json.dumps(d))
    return p


class TestValidate:
    def test_valid_doc(self, tmp_path):
        r = vas.validate(write(tmp_path, doc()))
        assert r["soc"] == "t9999" and r["sources"] == 1 and r["referenced"] == 1

    @pytest.mark.parametrize("key", ["soc", "generation", "boards", "sources", "state"])
    def test_missing_top_key(self, tmp_path, key):
        d = doc()
        del d[key]
        with pytest.raises(vas.Violation, match=key):
            vas.validate(write(tmp_path, d))

    def test_filename_must_match_soc(self, tmp_path):
        with pytest.raises(vas.Violation, match="does not match"):
            vas.validate(write(tmp_path, doc(soc="t8888")))

    def test_soc_pattern(self, tmp_path):
        with pytest.raises(vas.Violation, match="lowercase T-number"):
            vas.validate(write(tmp_path, doc(soc="T9999"), "T9999.json"))

    def test_soc_letters_refused(self, tmp_path):
        with pytest.raises(vas.Violation, match="lowercase T-number"):
            vas.validate(write(tmp_path, doc(soc="test"), "test.json"))

    def test_state_must_be_data_only(self, tmp_path):
        with pytest.raises(vas.Violation, match="data-only"):
            vas.validate(write(tmp_path, doc(state="live")))

    def test_bare_leaf_refused(self, tmp_path):
        with pytest.raises(vas.Violation, match="bare value"):
            vas.validate(write(tmp_path, doc(generation="h99")))

    def test_reason_envelope_ok(self, tmp_path):
        d = doc(generation={"v": None, "reason": "not measured"})
        # boards still references s1; generation contributes nothing.
        assert vas.validate(write(tmp_path, d))["referenced"] == 1

    def test_malformed_leaf_refused(self, tmp_path):
        with pytest.raises(vas.Violation, match="malformed leaf"):
            vas.validate(write(tmp_path, doc(generation={"v": "h99"})))

    def test_reserved_key_refused(self, tmp_path):
        # RESERVED keys fire when a nested dict holds them — a leaf under a
        # reserved top-level key is itself legal (walk only sees values).
        d = doc(generation={"sub": {"blob": {"v": "x", "src": "s1"}}})
        with pytest.raises(vas.Violation, match="raw Apple payload"):
            vas.validate(write(tmp_path, d))

    def test_unknown_src_id_refused(self, tmp_path):
        d = doc(generation={"v": "h99", "src": "ghost"})
        with pytest.raises(vas.Violation, match="not present in sources"):
            vas.validate(write(tmp_path, d))

    def test_source_schema(self, tmp_path):
        d = doc(sources=[{"id": "s1", "kind": "not-a-kind", "ref": "r", "sha256": SHA}])
        with pytest.raises(vas.Violation, match="kind"):
            vas.validate(write(tmp_path, d))

    def test_source_sha256_shape(self, tmp_path):
        d = doc(sources=[{"id": "s1", "kind": "hw-adt", "ref": "r", "sha256": "ABC"}])
        with pytest.raises(vas.Violation, match="64 lowercase hex"):
            vas.validate(write(tmp_path, d))

    def test_duplicate_source_id(self, tmp_path):
        src = {"id": "s1", "kind": "hw-adt", "ref": "r", "sha256": SHA}
        with pytest.raises(vas.Violation, match="duplicate"):
            vas.validate(write(tmp_path, doc(sources=[src, dict(src)])))

    def test_synthetic_gate(self, tmp_path):
        # synthetic:true outside tests/fixtures/ is refused.
        with pytest.raises(vas.Violation, match="synthetic"):
            vas.validate(write(tmp_path, doc(synthetic=True)))

    def test_fixture_must_be_marked(self, tmp_path):
        fixdir = tmp_path / "tests/fixtures"
        fixdir.mkdir(parents=True)
        with pytest.raises(vas.Violation, match="synthetic"):
            vas.validate(write(fixdir, doc()))
        # marked fixture passes
        ok = vas.validate(write(fixdir, doc(synthetic=True)))
        assert ok["soc"] == "t9999"

    def test_invalid_json(self, tmp_path):
        p = tmp_path / "t9999.json"
        p.write_text("{nope")
        with pytest.raises(vas.Violation, match="invalid JSON"):
            vas.validate(p)

    def test_non_strict_json_constant_refused(self, tmp_path):
        # NaN/Infinity are not JSON: a strict parser (jq, Apple tools)
        # rejects the file, so this validator must too rather than admit
        # a leaf whose float cannot be represented downstream.
        p = tmp_path / "t9999.json"
        p.write_text(json.dumps(doc()).replace('"h99"', "NaN"))
        with pytest.raises(vas.Violation, match="non-strict JSON"):
            vas.validate(p)

    def test_deep_nesting_is_a_violation_not_a_crash(self, tmp_path):
        # Deeper than the json parser's recursion limit: must surface as
        # Violation, not an uncaught RecursionError traceback out of
        # validate() and main()'s error handling.
        p = tmp_path / "t9999.json"
        p.write_text('{"a":' * 20000 + "0" + "}" * 20000)
        with pytest.raises(vas.Violation, match="nested"):
            vas.validate(p)


class TestMain:
    def test_ok_and_fail_counts(self, tmp_path, capsys):
        good = write(tmp_path, doc())
        bad = tmp_path / "t8888.json"
        bad.write_text(json.dumps(doc()))
        rc = vas.main([str(good), str(bad)])
        out = capsys.readouterr().out
        assert rc == 1
        assert "ok    t9999" in out and "FAIL" in out

    def test_unmatched_glob_skipped(self, tmp_path, capsys):
        # an unmatched glob validates nothing, and a run that validates
        # nothing must fail closed rather than read as success
        assert vas.main([str(tmp_path / "*.json")]) == 1
        cap = capsys.readouterr()
        assert cap.out == ""
        assert "no files validated" in cap.err

    def test_deep_nesting_refused_by_name(self, tmp_path):
        # A 500-deep value is malformed input like any other: walk must raise
        # the explicit nesting Violation, not die with a RecursionError.
        deep = doc()
        node = {"v": "h99", "src": "s1"}
        for _ in range(500):
            node = [node]
        deep["generation"] = node
        with pytest.raises(vas.Violation, match="nesting exceeds 64"):
            vas.validate(write(tmp_path, deep))

    def test_absurd_depth_refused_not_crashed(self, tmp_path, capsys):
        # A ~1200-deep value under a key only walk() reads: on main it dies
        # with a RecursionError traceback out of walk(); with the depth
        # guard it must be a named refusal, not a traceback.
        deep = "[" * 1200 + "]" * 1200
        p = tmp_path / "t9999.json"
        p.write_text('{"soc":"t9999","x":' + deep +
                     ',"boards":[],"sources":[{"id":"s1","kind":"hw-adt",'
                     '"ref":"r","sha256":"' + "a" * 64 + '"}],'
                     '"state":"data-only"}')
        rc = vas.main([str(p)])
        out = capsys.readouterr().out
        assert rc == 1 and "FAIL" in out
