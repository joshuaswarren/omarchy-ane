"""Run tools/test_libane_bind_safety.c: libane's ABI-1 size and bounds checks, against a fake DRM node.

The harness links the real libane sources and answers open/close/ioctl/mmap itself, so it needs no
device. It is also `make -C tools test_libane_bind_safety`; this file is what runs it in CI.
"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LIBANE = ["ane.c", "ane_m2.c", "ane_v3.c", "ane_sha256.c", "ane_h18res.c"]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs the Linux DRM headers and ld --wrap")
def test_libane_bind_safety(tmp_path):
    cc = shutil.which("cc") or shutil.which("gcc")
    if cc is None:
        pytest.skip("no C compiler available")
    binary = tmp_path / "test_libane_bind_safety"
    # drm.h is in one of these two: the kernel headers (linux-libc-dev) or libdrm.
    build = subprocess.run(
        [cc, "-std=gnu99", "-O2", "-U_FORTIFY_SOURCE",
         "-I", str(ROOT / "libane"), "-I", str(ROOT / "ane/src/uapi/drm"),
         "-I", "/usr/include/libdrm", "-I", "/usr/include/drm",
         "-Wl,--wrap=open,--wrap=close,--wrap=ioctl,--wrap=mmap",
         "-o", str(binary), str(ROOT / "tools/test_libane_bind_safety.c"),
         *(str(ROOT / "libane" / name) for name in LIBANE), "-lm"],
        capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(binary)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    assert "PASS libane-bind-safety" in run.stdout
