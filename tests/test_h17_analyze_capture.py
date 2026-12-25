#!/usr/bin/env python3
"""analyze-macos-capture.py (ane/h17) used to die outside its own named
refusals: an ANE registry node that does not publish clock-gates /
power-gates / clock-ids (capture variance across SoC and macOS builds) was
a raw KeyError, a SHA256SUMS line with only a hash was an unpack ValueError,
a listed-but-missing file was a FileNotFoundError - and main() had no error
contract at all, so even the well-named ValueErrors inside analyze()
surfaced as tracebacks. A capture whose summary is reportable must be
reported (missing properties read as null), and a broken bundle must be
refused by name with a clean exit."""
import hashlib
import importlib.util
import pathlib
import plistlib
import subprocess
import sys
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "ane" / "h17" / "analyze-macos-capture.py"
spec = importlib.util.spec_from_file_location("analyze_capture", SCRIPT)
ac = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ac)


def ane_node(**extra):
    base = {"IORegistryEntryName": "ane"}
    base.update(extra)
    return base


def tree(ane, pmgr_name="pmgr"):
    return {"IORegistryEntryName": "root",
            "IORegistryEntryChildren": [
                {"IORegistryEntryName": "H11ANE", "DeviceProperties": {}},
                ane,
                {"IORegistryEntryName": pmgr_name, "IOObjectClass": "IOService"},
            ]}


def write_bundle(root, ane, files=None):
    root.mkdir(parents=True, exist_ok=True)
    blobs = {"service-tree.plist": plistlib.dumps(tree(ane)),
             "device-tree.plist": plistlib.dumps({"IORegistryEntryName": "device"}),
             "os.txt": b"Darwin 25.2.0\n", "model.txt": b"Mac16,1\n"}
    blobs.update(files or {})
    lines = []
    for name, data in blobs.items():
        (root / name).write_bytes(data)
        lines.append(f"{hashlib.sha256(data).hexdigest()}  {name}")
    (root / "SHA256SUMS").write_text("\n".join(lines) + "\n")
    return root


def test_a_full_bundle_summarizes(tmp_path):
    ane = ane_node(**{"clock-gates": (4).to_bytes(4, "little"),
                      "power-gates": (5).to_bytes(4, "little"),
                      "clock-ids": (6).to_bytes(4, "little")})
    report = ac.analyze(write_bundle(tmp_path, ane), "pmgr")
    assert report["ane"]["clock_gate_ids"] == [4]
    assert report["ane"]["power_gate_ids"] == [5]
    assert report["pmgr_class"] == "IOService"


def test_a_capture_without_gate_properties_reports_null_not_crash(tmp_path):
    report = ac.analyze(write_bundle(tmp_path, ane_node()), "pmgr")
    assert report["ane"]["clock_gate_ids"] is None
    assert report["ane"]["power_gate_ids"] is None
    assert report["ane"]["clock_ids"] is None


def test_a_partial_capture_keeps_the_properties_it_has(tmp_path):
    ane = ane_node(**{"clock-gates": (4).to_bytes(4, "little")})
    report = ac.analyze(write_bundle(tmp_path, ane), "pmgr")
    assert report["ane"]["clock_gate_ids"] == [4]
    assert report["ane"]["power_gate_ids"] is None


def test_a_hash_only_sums_line_is_refused_by_name(tmp_path):
    ane = ane_node(**{"clock-gates": (4).to_bytes(4, "little")})
    root = write_bundle(tmp_path, ane)
    sums = root / "SHA256SUMS"
    sums.write_text(sums.read_text() + hashlib.sha256(b"x").hexdigest() + "\n")
    with pytest.raises(ValueError, match="SHA256SUMS line 5"):
        ac.analyze(root, "pmgr")


def test_a_listed_but_missing_file_is_refused_by_name(tmp_path):
    ane = ane_node(**{"clock-gates": (4).to_bytes(4, "little")})
    root = write_bundle(tmp_path, ane)
    (root / "model.txt").unlink()
    with pytest.raises(ValueError, match="bundle does not contain"):
        ac.analyze(root, "pmgr")


def test_a_checksum_mismatch_is_refused_by_name(tmp_path):
    ane = ane_node(**{"clock-gates": (4).to_bytes(4, "little")})
    root = write_bundle(tmp_path, ane)
    (root / "os.txt").write_bytes(b"tampered\n")
    with pytest.raises(ValueError, match="Checksum mismatch: os.txt"):
        ac.analyze(root, "pmgr")


def test_a_broken_bundle_exits_cleanly(tmp_path):
    """The __main__ contract: a named stderr line and exit 1, no traceback."""
    write_bundle(tmp_path, ane_node())
    sums = tmp_path / "SHA256SUMS"
    # every listed file still matches; one required file is simply not listed
    sums.write_text("".join(line + "\n" for line in
                            sums.read_text().splitlines()
                            if not line.endswith("model.txt")))
    r = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path),
                        "--pmgr-name", "pmgr"], capture_output=True,
                       text=True, check=False, timeout=120)
    assert r.returncode == 1
    assert "analyze-macos-capture: Missing checksum: model.txt" in r.stderr
    assert "Traceback" not in r.stderr
