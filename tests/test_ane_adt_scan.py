#!/usr/bin/env python3
"""Host checks for tools/ane_adt_scan.py. No device.

The ADT layout the parser walks is node = u32 nprops, u32 nchild, then per
property a 32-byte name + u32 size + 4-aligned payload, then the children.
build() below fabricates that layout, so parse/scan/main all run on real
code paths with a synthetic tree.
"""

import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_adt_scan as adt  # noqa: E402


def prop(name: str, data: bytes) -> bytes:
    n = name.encode("latin1")[:32].ljust(32, b"\0")
    body = data + b"\0" * ((4 - len(data) % 4) % 4)
    return n + struct.pack("<I", len(data)) + body


def node(props: dict, kids=()) -> bytes:
    return struct.pack("<II", len(props), len(kids)) + \
        b"".join(prop(k, v) for k, v in props.items()) + b"".join(kids)


def adt_tree():
    """A small tree: root -> chosen + ane node + a non-ane node."""
    ane = node({
        "name": b"ane",
        "compatible": b"ane,t8103\0apple,ane\0",
        "device_type": b"ane\0",
        "reg": struct.pack("<QQ", 0x26B800000, 0x40000),
        "segment-ranges": struct.pack("<QQQQ", 0x100000, 0x200000, 0x300000,
                                      0x4000 | (0x12 << 32)),
        "serial-secret": b"should-never-print\0",
    })
    chosen = node({
        "name": b"chosen",
        "chip-id": struct.pack("<I", 0x8103),
        "board-id": struct.pack("<I", 0x33),
        "system-uuid": b"hidden\0",
    })
    other = node({"name": b"gpio0", "compatible": b"gpio,t8103\0"})
    return node({"name": b"device-tree"}, kids=[chosen, ane, other])


class TestParse:
    def test_round_trip_tree(self):
        root, end = adt.parse(adt_tree())
        assert end == len(adt_tree())
        names = [adt.node_name(k) for k in root["kids"]]
        assert names == ["chosen", "ane", "gpio0"]

    def test_truncated_buffer(self):
        with pytest.raises(adt.ADTError, match="truncated"):
            adt.parse(b"\x01\x00")

    def test_implausible_counts(self):
        with pytest.raises(adt.ADTError, match="implausible"):
            adt.parse(struct.pack("<II", 5000, 0) + b"\0" * 64)

    def test_prop_data_truncated(self):
        bad = struct.pack("<II", 1, 0) + b"name\0" + b"\0" * 28 + \
            struct.pack("<I", 999)
        with pytest.raises(adt.ADTError, match="truncated"):
            adt.parse(bad)


class TestScan:
    def collect(self, blob):
        lines = []
        found = adt.scan(blob, lines.append)
        return found, "\n".join(lines)

    def test_ane_node_and_segments(self):
        found, out = self.collect(adt_tree())
        assert found == 1
        assert "node /ane" in out
        assert "reg[0] = 0x26b800000 +0x40000" in out
        assert "record 0: phys=0x100000" in out
        assert "flags=0x12" in out
        assert "ANE nodes: 1" in out
        assert "ANE nodes with segment-ranges: 1" in out
        assert "/chosen chip-id" in out and "0x8103" in out

    def test_unshown_props_never_printed(self):
        _, out = self.collect(adt_tree())
        assert "should-never-print" not in out
        assert "hidden" not in out  # system-uuid under /chosen is not shown

    def test_no_ane_tree(self):
        blob = node({"name": b"device-tree"},
                    kids=[node({"name": b"uart0"})])
        found, out = self.collect(blob)
        assert found == 0
        assert "ANE nodes: 0" in out


class TestFindMtd:
    def test_single_adt_mtd(self, tmp_path):
        sysfs = tmp_path / "mtd"
        for n, name in ((0, "other"), (1, "adt"), (2, "blorp")):
            d = sysfs / f"mtd{n}"
            d.mkdir(parents=True)
            (d / "name").write_text(name + "\n")
        dev, size = adt.find_mtd(str(sysfs), "/devx")
        assert dev == "/devx/mtd1ro"
        assert size.endswith("mtd1/size")

    def test_zero_or_two_is_an_error(self, tmp_path):
        sysfs = tmp_path / "mtd"
        (sysfs / "mtd0").mkdir(parents=True)
        (sysfs / "mtd0/name").write_text("none\n")
        with pytest.raises(adt.ADTError, match="exactly one"):
            adt.find_mtd(str(sysfs), "/devx")


class TestMain:
    def run_tool(self, *argv, env=None):
        e = dict(**__import__("os").environ)
        if env:
            e.update(env)
        return subprocess.run([sys.executable, str(ROOT / "tools/ane_adt_scan.py"),
                               *[str(a) for a in argv]],
                              capture_output=True, text=True, env=e)

    def test_file_arg_found(self, tmp_path):
        p = tmp_path / "adt.bin"
        p.write_bytes(adt_tree())
        r = self.run_tool(p)
        assert r.returncode == 0, r.stderr
        assert "ANE nodes: 1" in r.stdout

    def test_file_arg_no_ane(self, tmp_path):
        p = tmp_path / "adt.bin"
        p.write_bytes(node({"name": b"device-tree"}))
        r = self.run_tool(p)
        assert r.returncode == 1

    def test_malformed_is_rc2(self, tmp_path):
        p = tmp_path / "adt.bin"
        p.write_bytes(b"not an adt")
        r = self.run_tool(p)
        assert r.returncode == 2

    def test_usage_is_rc2(self):
        r = self.run_tool("-x")
        assert r.returncode == 2
        assert "usage:" in r.stderr
