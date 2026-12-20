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


# --- --installed: ane.ko must come from updates/ on T6001/T6002 ---
#
# The packaged omarchy-ane-modules-aurora-* build installs ane.ko under
# updates/ so depmod prefers it to the kernel's own
# kernel/drivers/accel/ane/ane.ko. A kernel the package does not cover
# silently falls back to the in-tree driver and loses the ANE clock level.

MODINFO_STUB = """\
#!/usr/bin/env bash
# Stub modinfo: resolves -b ROOT -k KVER -F FIELD MODULE the way depmod's
# search order would: updates/ first, then the kernel tree.
shopt -s nullglob
root="" kver="" field="" mod=""
while (($#)); do
  case $1 in
    -b) root=$2; shift 2;;
    -k) kver=$2; shift 2;;
    -F) field=$2; shift 2;;
    *) mod=$1; shift;;
  esac
done
dir=$root/usr/lib/modules/$kver
case $field in
  filename)
    for p in "$dir"/updates/"$mod".ko "$dir"/updates/*/"$mod".ko \\
             "$dir"/kernel/drivers/accel/ane/"$mod".ko; do
      [[ -e $p ]] && { printf '%s\\n' "$p"; exit 0; }
    done
    exit 1
    ;;
  version) printf '1.0-stub\\n';;
esac
"""


def installed_root(tmp_path, soc, updates_ane, intree_ane, kver="7.3.0-6-2-egpu-ARCH"):
    root = tmp_path / "root"
    dt = root / "sys/firmware/devicetree/base"
    dt.mkdir(parents=True)
    (dt / "compatible").write_bytes(soc + b"\0")
    kdir = root / "usr/lib/modules" / kver
    (kdir / "build").mkdir(parents=True)
    if updates_ane:
        (kdir / "updates").mkdir()
        (kdir / "updates" / "ane.ko").touch()
    if intree_ane:
        d = kdir / "kernel/drivers/accel/ane"
        d.mkdir(parents=True)
        (d / "ane.ko").touch()
    (kdir / "kernel/drivers/accel/ane").mkdir(parents=True, exist_ok=True)
    (kdir / "kernel/drivers/accel/ane" / "ane_t6021.ko").touch()
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "modinfo").write_text(MODINFO_STUB)
    (stub / "modinfo").chmod(0o755)
    return root


def run_installed(root, tmp_path):
    env = dict(os.environ, PATH=str(tmp_path / "bin") + ":" + os.environ["PATH"])
    return subprocess.run(["bash", str(CHECK), "--root", str(root), "--installed"],
                          capture_output=True, text=True, timeout=60, env=env)


def test_installed_updates_ane_is_ready_on_t6001(tmp_path):
    root = installed_root(tmp_path, soc=b"apple,t6001", updates_ane=True, intree_ane=True)
    p = run_installed(root, tmp_path)
    assert "updates/ane.ko" in p.stdout
    assert "ready" in p.stdout


def test_installed_intree_ane_fails_on_t6001(tmp_path):
    root = installed_root(tmp_path, soc=b"apple,t6001", updates_ane=False, intree_ane=True)
    p = run_installed(root, tmp_path)
    assert "omarchy-ane-modules-aurora-* package covers" in p.stdout
    assert "FAILED" in p.stdout


def test_installed_intree_ane_still_ok_off_t600x(tmp_path):
    root = installed_root(tmp_path, soc=b"apple,t8112", updates_ane=False, intree_ane=True)
    p = run_installed(root, tmp_path)
    assert "ready" in p.stdout
