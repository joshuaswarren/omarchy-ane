#!/usr/bin/env python3
"""Host checks for tools/qwen4/session_wide_block.py's dispatch-flag
parsing. No device, no libane, no real packs.

Pipelined double-buffered dispatch is the DEFAULT on the envelope arm;
--no-pipeline selects the serial ABBA arm; --matvec stays serial, but an
explicit --pipeline together with --matvec must error instead of
silently running serial.
"""

import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "qwen4"))

with mock.patch("ctypes.CDLL"):
    import session_wide_block as swb  # noqa: E402

BASE = ["session_wide_block.py", "session.bin", "packs", "128", "20"]


def test_default_is_pipeline():
    matvec, pipeline = swb.parse_dispatch_flags(BASE)
    assert matvec is False
    assert pipeline is True


def test_no_pipeline_opt_out():
    matvec, pipeline = swb.parse_dispatch_flags(BASE + ["--no-pipeline"])
    assert matvec is False
    assert pipeline is False


def test_explicit_pipeline():
    _, pipeline = swb.parse_dispatch_flags(BASE + ["--pipeline"])
    assert pipeline is True


def test_matvec_stays_serial():
    matvec, pipeline = swb.parse_dispatch_flags(BASE + ["--matvec"])
    assert matvec is True
    assert pipeline is False


def test_pipeline_and_matvec_is_an_explicit_error():
    with pytest.raises(SystemExit, match="envelope arm only"):
        swb.parse_dispatch_flags(BASE + ["--pipeline", "--matvec"])


def test_no_pipeline_and_matvec_stays_serial_without_error():
    matvec, pipeline = swb.parse_dispatch_flags(
        BASE + ["--no-pipeline", "--matvec"])
    assert (matvec, pipeline) == (True, False)


def test_pipeline_and_no_pipeline_conflict_is_an_error():
    with pytest.raises(SystemExit, match="mutually exclusive"):
        swb.parse_dispatch_flags(BASE + ["--pipeline", "--no-pipeline"])


class _FakeLib:
    """Stand-in for the CDLL handle: only the named symbols exist."""

    def __init__(self, *symbols):
        for s in symbols:
            setattr(self, s, object())


def test_select_bridge_none_lib_falls_back_to_numpy():
    assert swb.select_bridge(None, 1024) == (None, False)
    assert swb.select_bridge(None, 2048) == (None, False)


def test_select_bridge_1024_uses_fused_kernel():
    lib = _FakeLib("lut_swiglu_bridge_f64", "lut_swiglu_bridge_f64s")
    assert swb.select_bridge(lib, 1024) == ("lut_swiglu_bridge_f64", False)


def test_select_bridge_wide_surface_uses_strided_kernel():
    lib = _FakeLib("lut_swiglu_bridge_f64", "lut_swiglu_bridge_f64s")
    assert swb.select_bridge(lib, 2048) == ("lut_swiglu_bridge_f64s", True)


def test_select_bridge_wide_surface_without_strided_falls_back():
    lib = _FakeLib("lut_swiglu_bridge_f64")
    assert swb.select_bridge(lib, 2048) == (None, False)


def test_select_bridge_1024_without_fused_falls_back():
    lib = _FakeLib("lut_swiglu_bridge_f64s")
    assert swb.select_bridge(lib, 1024) == (None, False)


def test_select_bridge_narrower_than_1024_falls_back_to_numpy():
    # The kernels always read 1024 lanes per row, so any row pitch below
    # 1024 must not take the strided branch (memory-safety guard).
    lib = _FakeLib("lut_swiglu_bridge_f64", "lut_swiglu_bridge_f64s")
    assert swb.select_bridge(lib, 512) == (None, False)
    assert swb.select_bridge(lib, 1023) == (None, False)


class _RecordingLib:
    def __init__(self):
        self.calls = []

    def lut_swiglu_bridge_f64(self, *args):
        self.calls.append(("f64", args))

    def lut_swiglu_bridge_f64s(self, *args):
        self.calls.append(("f64s", args))


class _FakeView:
    def __init__(self, width, stride):
        self.shape = (4, width)
        self.strides = (stride * 2, 2)
        self.ctypes = type("C", (), {"data": 0x1000})()


def test_run_bridge_strided_passes_gu_stride():
    import numpy as np
    lib = _RecordingLib()
    gu = _FakeView(2048, 2048)
    dn = _FakeView(2048, 2048)
    lut = np.zeros(65536)
    swb.run_bridge(lib, "lut_swiglu_bridge_f64s", True, gu, lut, dn, 4)
    name, args = lib.calls[0]
    assert name == "f64s"
    assert args[3:] == (4, 2048, 2048)  # rows, gu_stride, xp_stride


def test_run_bridge_compact_omits_gu_stride():
    import numpy as np
    lib = _RecordingLib()
    gu = _FakeView(1024, 1024)
    dn = _FakeView(512, 512)
    lut = np.zeros(65536)
    swb.run_bridge(lib, "lut_swiglu_bridge_f64", False, gu, lut, dn, 4)
    name, args = lib.calls[0]
    assert name == "f64"
    assert args[3:] == (4, 512)  # rows, xp_stride


@pytest.mark.parametrize("pitch", [2048, 1536])
def test_strided_bridge_bit_identical_to_numpy_chain(tmp_path, pitch):
    """CPU-only: compile lut_bridge.c and check lut_swiglu_bridge_f64s
    against the numpy fp64 LUT chain on random data (plus NaN/inf lanes),
    over a padded gu surface walked at the row pitch -- 2048 (multiple of
    1024) and 1536 (non-multiple) -- 0 mismatched lanes."""
    import shutil
    import subprocess
    import numpy as np
    cc = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if cc is None:
        pytest.skip("no C compiler available")
    src = ROOT / "tools" / "qwen4" / "lut_bridge.c"
    so = tmp_path / "lut_bridge.so"
    subprocess.run([cc, "-O3", "-shared", "-fPIC", "-o", str(so), str(src)],
                   check=True, capture_output=True, timeout=120)
    import ctypes
    lib = ctypes.CDLL(str(so))
    lib.lut_swiglu_bridge_f64s.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_long, ctypes.c_long, ctypes.c_long]

    rng = np.random.default_rng(11)
    S, W = 37, pitch
    gu = rng.standard_normal((S, W)).astype("<f2")
    # sprinkle non-finite patterns through the gate/up lanes
    bits = gu.view(np.uint16)
    bits[0, 0] = 0x7c00  # +inf gate
    bits[1, 1] = 0xfc00  # -inf gate
    bits[2, 512] = 0x7e00  # NaN up
    bits[3, 2] = 0x0001  # denormal gate

    bits64 = np.arange(65536, dtype=np.uint16)
    g = bits64.view("<f2").astype(np.float64)
    lut = np.empty(65536, np.float64)
    with np.errstate(all="ignore"):
        np.negative(g, out=lut)
        np.exp(lut, out=lut)
        np.add(lut, 1.0, out=lut)
        np.divide(g, lut, out=lut)

    sig = np.empty((S, 512), np.float64)
    u64 = np.empty((S, 512), np.float64)
    np.take(lut, gu[:, :512].view(np.uint16), out=sig)
    np.copyto(u64, gu[:, 512:1024])
    ref = np.empty((S, W), "<f2")
    np.multiply(sig, u64, out=ref[:, :512])

    got = np.zeros((S, W), "<f2")
    lib.lut_swiglu_bridge_f64s(gu.ctypes.data, lut.ctypes.data,
                               got.ctypes.data, S, W, W)
    mism = int((got[:, :512].view(np.uint16)
                != ref[:, :512].view(np.uint16)).sum())
    assert mism == 0
