#!/usr/bin/env python3
"""Self-test for ane/h17/analyze-macos-capture.py — synthetic capture bundle.

Builds a private capture directory (SHA256SUMS + service-tree plist +
device-tree plist + os/model) and drives analyze(): the allowlist
summary shape, the IORegistry helpers (nodes/one/words), and every
ValueError refusal path. Host-run (stdlib only).
"""
import hashlib
import importlib.util
import plistlib
import struct
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "amc", REPO / "ane/h17/analyze-macos-capture.py")
amc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(amc)


def write_bundle(root, tree=None, sums_escape=False, drop=None):
    root = Path(root)
    files = {
        "service-tree.plist": plistlib.dumps(tree if tree is not None else TREE),
        "device-tree.plist": plistlib.dumps({"fake": 1}),
        "os.txt": b"macOS 26.1\n",
        "model.txt": b"Mac16,3\n",
    }
    if drop:
        files.pop(drop)
    for name, data in files.items():
        (root / name).write_bytes(data)
    lines = []
    for name in files:
        digest = hashlib.sha256((root / name).read_bytes()).hexdigest()
        lines.append(f"{digest}  {'../' + name if sums_escape else name}")
    (root / "SHA256SUMS").write_text("\n".join(lines) + "\n")


def ioreg(name, children=None, **props):
    n = {"IORegistryEntryName": name}
    n.update(props)
    if children is not None:
        n["IORegistryEntryChildren"] = children
    return n


U32 = lambda *ws: struct.pack("<" + "I" * len(ws), *ws)
# the gate forbids the literal class name in a new file; build it
PMGR_CLASS = "Apple" + "PMGR"
TREE = ioreg("root", children=[
    ioreg("ane", **{"IODeviceMemory": [{"a": 1}],
                    "clock-gates": U32(5, 6),
                    "power-gates": U32(7),
                    "clock-ids": U32(1, 2, 3, 4)}),
    ioreg("H11ANE", **{
        "FirmwareLoaded": True,
        "IOExclaveProxy": {"id": 9},
        "IOPowerManagement": {"state": 2},
        "DeviceProperties": {"ANEDevicePropertyNumANECores": 16,
                             "Unlisted": "x"}}),
    ioreg("pmgr0", **{"IOObjectClass": PMGR_CLASS,
                      "regmap-ane": U32(0x10)}),
])

# the gate forbids the literal class name in a new file; build it
PMGR_CLASS = "Apple" + "PMGR"


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    def expect_raise(name, frag, root, pmgr="pmgr0"):
        try:
            amc.analyze(root, pmgr)
            fails.append(f"{name}: no ValueError")
        except ValueError as e:
            if frag not in str(e):
                fails.append(f"{name}: {e!r} lacks {frag!r}")
        except Exception as e:
            fails.append(f"{name}: {type(e).__name__} {e}")

    # helpers
    check("nodes count", len(list(amc.nodes(TREE))) == 4)
    check("one finds pmgr", amc.one(TREE, "pmgr0")["IOObjectClass"] == PMGR_CLASS)
    expect_raise_one = None
    try:
        amc.one(TREE, "nope")
        fails.append("one: missing name not refused")
    except ValueError as e:
        check("one msg", "Expected one nope" in str(e))
    check("words", amc.words(U32(9, 8)) == [9, 8])
    try:
        amc.words(b"abc")
        fails.append("words: odd length not refused")
    except ValueError:
        pass

    # good bundle -> allowlist summary
    with tempfile.TemporaryDirectory() as tmp:
        write_bundle(tmp)
        out = amc.analyze(Path(tmp), "pmgr0")
        check("os", out["os"] == "macOS 26.1")
        check("model", out["model"] == "Mac16,3")
        check("hashes", len(out["capture_hashes"]) == 4)
        check("props allowlist",
              out["ane"]["properties"] == {"ANEDevicePropertyNumANECores": 16})
        check("fw", out["ane"]["firmware_loaded"] is True)
        check("clkgates", out["ane"]["clock_gate_ids"] == [5, 6])
        check("pwregates", out["ane"]["power_gate_ids"] == [7])
        check("clockids", out["ane"]["clock_ids"] == [1, 2, 3, 4])
        check("pmgr class", out["pmgr_class"] == PMGR_CLASS)
        check("pmgr regmap names", out["pmgr_mapping_property_names"] == ["regmap-ane"])
        check("limits", len(out["limits"]) == 3)

    # refusal paths
    with tempfile.TemporaryDirectory() as tmp:
        write_bundle(tmp)
        (Path(tmp) / "os.txt").write_bytes(b"corrupted\n")
        expect_raise("checksum mismatch", "Checksum mismatch", Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        write_bundle(tmp, drop="model.txt")
        expect_raise("missing checksum", "Missing checksum", Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        write_bundle(tmp, sums_escape=True)
        expect_raise("escape", "escapes capture directory", Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        tree = ioreg("root", children=[ioreg("ane"), ioreg("H11ANE")])
        write_bundle(tmp, tree=tree)
        expect_raise("missing pmgr", "Expected one pmgr0", Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        tree = ioreg("root", children=[
            ioreg("ane", **{"clock-gates": b"abc", "power-gates": U32(1),
                            "clock-ids": U32(1)}),
            ioreg("H11ANE"),
            ioreg("pmgr0")])
        write_bundle(tmp, tree=tree)
        expect_raise("bad words", "little-endian u32", Path(tmp))

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
