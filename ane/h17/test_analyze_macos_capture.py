import hashlib
import importlib.util
import json
from pathlib import Path
import plistlib
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "analyze_macos_capture", Path(__file__).resolve().parent / "analyze-macos-capture.py")
amc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(amc)

U32 = b"\x01\x00\x00\x00\x02\x00\x00\x00"


def bundle(files, plist_obj):
    d = Path(tempfile.mkdtemp())
    for name, data in files.items():
        (d / name).write_bytes(data)
    (d / "service-tree.plist").write_bytes(plistlib.dumps(plist_obj))
    sums = []
    for p in sorted(d.iterdir()):
        if p.name != "SHA256SUMS":
            sums.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}")
    (d / "SHA256SUMS").write_text("\n".join(sums) + "\n")
    return d


def registry(children):
    return {"IORegistryEntryName": "Root", "IORegistryEntryChildren": children}


def good_tree():
    return registry([
        {"IORegistryEntryName": "ane", "IODeviceMemory": [1, 2],
         "clock-gates": U32, "power-gates": U32, "clock-ids": U32},
        {"IORegistryEntryName": "H11ANE",
         "DeviceProperties": {"ANEDevicePropertyANEVersion": 4,
                              "ANEDevicePropertyNumANECores": 16},
         "FirmwareLoaded": True, "IOExclaveProxy": 7,
         "IOPowerManagement": {"x": 1}},
        {"IORegistryEntryName": "pmgr0", "IOObjectClass": "ApplePMGR",
         "regmap-ane": b"\x00", "reggroup-ps": b"\x00"},
    ])


class AnalyzeMacosCapture(unittest.TestCase):
    def files(self):
        return {"os.txt": b"macOS 26.1\n", "model.txt": "Mac16,3\n".encode(),
                "device-tree.plist": plistlib.dumps({"x": 1})}

    def test_happy_path(self):
        d = bundle(self.files(), good_tree())
        out = amc.analyze(d, "pmgr0")
        self.assertEqual(out["os"], "macOS 26.1")
        self.assertEqual(out["model"], "Mac16,3")
        self.assertEqual(out["ane"]["clock_gate_ids"], [1, 2])
        self.assertEqual(out["ane"]["firmware_loaded"], True)
        self.assertEqual(out["ane"]["properties"]["ANEDevicePropertyANEVersion"], 4)
        self.assertNotIn("BadKey", out["ane"]["properties"])
        self.assertEqual(out["pmgr_class"], "ApplePMGR")
        self.assertEqual(sorted(out["pmgr_mapping_property_names"]),
                         ["reggroup-ps", "regmap-ane"])
        self.assertEqual(len(out["capture_hashes"]), 4)
        self.assertEqual(len(out["limits"]), 3)

    def test_checksum_mismatch_refused(self):
        d = bundle(self.files(), good_tree())
        (d / "os.txt").write_bytes(b"changed after sums\n")
        with self.assertRaises(ValueError):
            amc.analyze(d, "pmgr0")

    def test_escape_filename_refused(self):
        d = bundle(self.files(), good_tree())
        with open(d / "SHA256SUMS", "a") as f:
            f.write(f"{hashlib.sha256(b'x').hexdigest()}  ../escape\n")
        with self.assertRaises(ValueError):
            amc.analyze(d, "pmgr0")

    def test_missing_required_checksum(self):
        d = bundle(self.files(), good_tree())
        lines = (d / "SHA256SUMS").read_text().splitlines()
        (d / "SHA256SUMS").write_text(
            "\n".join(l for l in lines if "model.txt" not in l) + "\n")
        with self.assertRaises(ValueError):
            amc.analyze(d, "pmgr0")

    def test_duplicate_registry_names_refused(self):
        t = good_tree()
        t["IORegistryEntryChildren"].append(
            {"IORegistryEntryName": "ane", "clock-gates": U32,
             "power-gates": U32, "clock-ids": U32})
        d = bundle(self.files(), t)
        with self.assertRaises(ValueError):
            amc.analyze(d, "pmgr0")

    def test_bad_word_blob_refused(self):
        t = good_tree()
        for n in t["IORegistryEntryChildren"]:
            if n.get("IORegistryEntryName") == "ane":
                n["clock-gates"] = b"\x01\x02\x03"  # not a u32 multiple
        d = bundle(self.files(), t)
        with self.assertRaises(ValueError):
            amc.analyze(d, "pmgr0")


if __name__ == "__main__":
    unittest.main()
