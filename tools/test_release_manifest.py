#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""Unit tests for release_manifest: M1, M2, M3 and M6 are default_on (G48).

test_release_contract runs the generator on this tree. It fails until M3 and
M6 are promoted (docs/promotion.md); do not relax it or hardcode the flags.
"""
import copy
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
FAMILIES = ("M1", "M2", "M3", "M6")
SOC = {"M1": "t8103", "M2": "t8112", "M3": "t8122", "M6": "t8152"}


def generated(*args):
    """The JSON the command line tool prints."""
    run = subprocess.run([sys.executable, str(ROOT / "tools/release_manifest.py"), *map(str, args)],
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def from_states(states, extra=""):
    with tempfile.TemporaryDirectory() as td:
        table = Path(td) / "overlays"
        table.write_text("".join(f"{SOC[f]} {SOC[f]}-ane.dts {s}\n" for f, s in states.items()) + extra)
        data = Path(td) / "ane-soc"
        data.mkdir()
        return generated("--manifest", table, "--data-dir", data)


def assert_contract(manifest):
    bad = {f: manifest["families"].get(f, {}).get("default_on", "missing") for f in FAMILIES}
    bad = {f: v for f, v in bad.items() if v is not True}
    assert not bad, f"families without default_on=true in the release manifest: {bad}"


def assert_rejected(manifest, family):
    try:
        assert_contract(manifest)
    except AssertionError as e:
        assert repr(family) in str(e), e
        return
    raise RuntimeError(f"the contract accepted a manifest without {family} on")


def test_all_four_enabled_pass():
    assert_contract(from_states(dict.fromkeys(FAMILIES, "enabled")))


def test_each_family_false_fails():
    for family in FAMILIES:
        for state in ("opt-in", "disabled"):
            manifest = from_states({**dict.fromkeys(FAMILIES, "enabled"), family: state})
            assert manifest["families"][family]["default_on"] is False
            assert_rejected(manifest, family)


def test_each_family_missing_fails():
    full = from_states(dict.fromkeys(FAMILIES, "enabled"))
    for family in FAMILIES:
        manifest = copy.deepcopy(full)
        del manifest["families"][family]
        assert_rejected(manifest, family)


def gate(text):
    """The exit code and stderr of --check on a manifest file with this text."""
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "release-manifest.json"
        path.write_text(text)
        run = subprocess.run([sys.executable, str(ROOT / "tools/release_manifest.py"), "--check", str(path)],
                             capture_output=True, text=True)
    return run.returncode, run.stderr


def test_gate_passes_only_with_all_four_true():
    full = from_states(dict.fromkeys(FAMILIES, "enabled"))
    assert gate(json.dumps(full)) == (0, ""), gate(json.dumps(full))
    for family in FAMILIES:
        for flag in (False, "true", 1, None):
            manifest = copy.deepcopy(full)
            manifest["families"][family]["default_on"] = flag
            code, err = gate(json.dumps(manifest))
            assert code == 1 and f"{family}={json.dumps(flag)}" in err, (family, flag, code, err)
        manifest = copy.deepcopy(full)
        del manifest["families"][family]
        code, err = gate(json.dumps(manifest))
        assert code == 1 and f'{family}="missing"' in err, (family, code, err)
    for text in ("", "[]", "{}", '{"families": []}'):
        code, err = gate(text)
        assert code == 1 and "FAIL" in err and "Traceback" not in err, (text, code, err)


def test_non_ane_overlay_does_not_count():
    manifest = from_states({"M1": "enabled"}, "t6021 t6021-uboot-serial-stdin.dts enabled\n")
    assert manifest["families"]["M2"] == {"default_on": False, "default_on_socs": []}


def test_release_contract():
    assert_contract(generated())


if __name__ == "__main__":
    failed = 0
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            try:
                test()
                print(f"ok    {name}")
            except (AssertionError, RuntimeError) as e:
                failed += 1
                print(f"FAIL  {name}: {e}")
    sys.exit(1 if failed else 0)
