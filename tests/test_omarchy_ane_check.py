#!/usr/bin/env python3
"""packaging/omarchy-ane-check --root runs for issue #869.

fw 27.2 iBoot preload stubs carry the ANE firmware in OF reserved memory
(ane-firmware-data@/ane-firmware-text@), so a missing
/usr/lib/firmware blob is a note, not a FAIL.
"""
import os
import subprocess
import platform
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "packaging" / "omarchy-ane-check"


def fake_root(tmp_path, reserved_mem=True):
    root = tmp_path / "root"
    dt = root / "sys/firmware/devicetree/base"
    dt.mkdir(parents=True)
    (dt / "compatible").write_bytes(b"apple,j413\0apple,t8112\0")
    ane = dt / "ane@26a000000"
    ane.mkdir()
    (ane / "compatible").write_bytes(b"apple,t8112-ane\0")
    (ane / "status").write_bytes(b"okay\0")
    if reserved_mem:
        for name in ("ane-firmware-data@801610000", "ane-firmware-text@80093c000"):
            d = dt / "reserved-memory" / name
            d.mkdir(parents=True)
            (d / "reg").write_bytes(b"\x00" * 16)
    kver = platform.release()
    kdir = root / "usr/lib/modules" / kver / "kernel/drivers/accel/ane"
    kdir.mkdir(parents=True)
    (kdir / "ane_t6021.ko").touch()
    mod = root / "sys/module/ane_t6021"
    mod.mkdir(parents=True)
    drv = root / "sys/bus/platform/drivers/ane_t6021"
    drv.mkdir(parents=True)
    dev = root / "sys/devices/platform/26a000000.ane"
    dev.mkdir(parents=True)
    os.symlink(dev, drv / "26a000000.ane")
    of = dev / "of_node"
    of.mkdir()
    (of / "reg").write_bytes(b"\x00\x00\x00\x00\x26\xa0\x00\x00")
    return root


def run_check(root):
    return subprocess.run(["bash", str(CHECK), "--root", str(root)],
                          capture_output=True, text=True, timeout=60)


def test_preloaded_firmware_is_a_note_not_a_fail(tmp_path):
    p = run_check(fake_root(tmp_path))
    assert "note  ANE firmware is iBoot-preloaded" in p.stdout
    assert "h14_ane_fw_bia_j4xx.macho is missing" not in p.stdout


def test_missing_firmware_without_preload_still_fails(tmp_path):
    p = run_check(fake_root(tmp_path, reserved_mem=False))
    assert "note  ANE firmware is iBoot-preloaded" not in p.stdout
    assert "FAIL" in p.stdout
