#!/usr/bin/env python3
"""Host checks for tools/qwen4/session_wide_block.py's dispatch-flag
parsing and covering-lean-rung pack selection. No device, no libane, no
real packs.

Pipelined double-buffered dispatch is the DEFAULT on the envelope arm;
--no-pipeline selects the serial ABBA arm; --matvec stays serial, but an
explicit --pipeline together with --matvec must error instead of
silently running serial. Pack selection defaults to the covering lean
rung (smallest envpack_guN{r}/envpack_downK{r} pair with r >= S); the
--exact-pack flag forces exact-S packs for the ABBA arm.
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
    matvec, pipeline, exact = swb.parse_dispatch_flags(BASE)
    assert (matvec, pipeline, exact) == (False, True, False)


def test_no_pipeline_opt_out():
    matvec, pipeline, exact = swb.parse_dispatch_flags(BASE + ["--no-pipeline"])
    assert (matvec, pipeline, exact) == (False, False, False)


def test_explicit_pipeline():
    _, pipeline, _ = swb.parse_dispatch_flags(BASE + ["--pipeline"])
    assert pipeline is True


def test_matvec_stays_serial():
    matvec, pipeline, _ = swb.parse_dispatch_flags(BASE + ["--matvec"])
    assert (matvec, pipeline) == (True, False)


def test_pipeline_and_matvec_is_an_explicit_error():
    with pytest.raises(SystemExit, match="envelope arm only"):
        swb.parse_dispatch_flags(BASE + ["--pipeline", "--matvec"])


def test_no_pipeline_and_matvec_stays_serial_without_error():
    matvec, pipeline, _ = swb.parse_dispatch_flags(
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


@pytest.mark.parametrize("pitch", [1024, 2048])
def test_f64_bridge_bit_identical_to_numpy_chain(tmp_path, pitch):
    """CPU-only: compile lut_bridge.c and check lut_swiglu_bridge_f64
    (and its strided f64s form at a padded pitch) against the numpy
    fp64 LUT chain on random data plus NaN/inf/denormal lanes -- 0
    mismatched lanes. On aarch64 this exercises the NEON pair path;
    elsewhere the scalar path."""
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
    lib.lut_swiglu_bridge_f64.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_long, ctypes.c_long]
    lib.lut_swiglu_bridge_f64s.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_long, ctypes.c_long, ctypes.c_long]

    rng = np.random.default_rng(23)
    S, W = 37, pitch
    gu = rng.standard_normal((S, W)).astype("<f2")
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
    if pitch == 1024:
        lib.lut_swiglu_bridge_f64(gu.ctypes.data, lut.ctypes.data,
                                   got.ctypes.data, S, W)
    else:
        lib.lut_swiglu_bridge_f64s(gu.ctypes.data, lut.ctypes.data,
                                   got.ctypes.data, S, W, W)
    mism = int((got[:, :512].view(np.uint16)
                != ref[:, :512].view(np.uint16)).sum())
    assert mism == 0


def test_scalar_env_compiles_bridge_with_scalar_define(tmp_path, monkeypatch):
    """QWEN4_BRIDGE=scalar builds a separate scalar-only .so with
    -DQWEN4_BRIDGE_SCALAR (the ABBA arm against the default NEON path)."""
    import numpy as np
    cmds = []
    # a previous smoke run may have left the built .so behind -- force
    # the compile path
    for nm in ("lut_bridge.so", "lut_bridge_scalar.so",
               "lut_bridge_pair.so", "lut_bridge_x8.so"):
        try:
            (swb.HERE / nm).unlink()
        except FileNotFoundError:
            pass

    class _RecRun:
        def __call__(self, cmd, **kw):
            cmds.append(list(cmd))
            # pretend the build produced the .so
            Path(cmd[cmd.index("-o") + 1]).write_bytes(b"x")

            class _R:
                returncode = 0
            return _R()

    class _FakeLib:
        def __getattr__(self, nm):
            f = lambda *a: None
            f.argtypes = []
            return f

    monkeypatch.setattr(swb.subprocess, "run", _RecRun())
    monkeypatch.setattr(swb.ctypes, "CDLL", lambda p: _FakeLib())
    monkeypatch.setenv("QWEN4_BRIDGE", "scalar")
    swb._load_lut_bridge("lut_swiglu_bridge_f64")
    assert len(cmds) == 1
    assert "-DQWEN4_BRIDGE_SCALAR" in cmds[0]
    assert cmds[0][cmds[0].index("-o") + 1].endswith("lut_bridge_scalar.so")

    cmds.clear()
    monkeypatch.setenv("QWEN4_BRIDGE", "numpy")
    assert swb._load_lut_bridge("lut_swiglu_bridge_f64") is None
    monkeypatch.setenv("QWEN4_BRIDGE", "pair")
    swb._load_lut_bridge("lut_swiglu_bridge_f64")
    assert len(cmds) == 1
    assert "-DQWEN4_BRIDGE_PAIR" in cmds[0]
    assert cmds[0][cmds[0].index("-o") + 1].endswith("lut_bridge_pair.so")
    cmds.clear()
    monkeypatch.setenv("QWEN4_BRIDGE", "x8")
    swb._load_lut_bridge("lut_swiglu_bridge_f64")
    assert len(cmds) == 1
    assert "-DQWEN4_BRIDGE_X8" in cmds[0]
    assert cmds[0][cmds[0].index("-o") + 1].endswith("lut_bridge_x8.so")
    cmds.clear()
    monkeypatch.delenv("QWEN4_BRIDGE")
    swb._load_lut_bridge("lut_swiglu_bridge_f64")
    assert len(cmds) == 1
    assert "-DQWEN4_BRIDGE_SCALAR" not in cmds[0]
    assert "-DQWEN4_BRIDGE_PAIR" not in cmds[0]
    assert "-DQWEN4_BRIDGE_X8" not in cmds[0]
    assert cmds[0][cmds[0].index("-o") + 1].endswith("lut_bridge.so")


def test_bridge_rows_skips_pad_by_default(monkeypatch):
    """bridge_rows returns the S live rows on a covering rung (pad rows
    are zero end to end, so skipping them is bit-exact) and the full
    rung under QWEN4_BRIDGE_ROWS=all (the ABBA arm); exact packs and
    S >= rows are unchanged."""
    monkeypatch.delenv("QWEN4_BRIDGE_ROWS", raising=False)
    assert swb.bridge_rows(144, 128) == 128
    assert swb.bridge_rows(128, 128) == 128
    assert swb.bridge_rows(256, 128) == 128
    monkeypatch.setenv("QWEN4_BRIDGE_ROWS", "all")
    assert swb.bridge_rows(144, 128) == 144


@pytest.mark.parametrize("rows", [128, 144])
def test_neon_bridge_no_overread_past_guard_page(tmp_path, rows):
    """aarch64-only: build the lut_bridge guard harness for every kernel
    variant (default NEON 16-lane, -DQWEN4_BRIDGE_SCALAR, -DQWEN4_
    BRIDGE_PAIR, -DQWEN4_BRIDGE_X8) and run each under qemu-aarch64. The gu
    surface ends exactly at a PROT_NONE page, so the NEON pair loader must
    not read past the final u16 -- the old vld1_u16 faulted here. Both
    builds must exit 0 with 0 mismatched lanes vs the scalar lane_f64
    reference and produce bit-identical output."""
    import shutil
    import subprocess
    cc = shutil.which("aarch64-linux-gnu-gcc")
    qemu = shutil.which("qemu-aarch64") or shutil.which("qemu-aarch64-static")
    sysroot = "/usr/aarch64-linux-gnu"
    harness = ROOT / "tests" / "lut_bridge_guard_harness.c"
    if cc is None or qemu is None or not Path(sysroot).is_dir():
        pytest.skip("needs aarch64-linux-gnu-gcc + qemu-aarch64 + sysroot")

    outs = []
    for tag, extra in (("neon", []), ("scalar", ["-DQWEN4_BRIDGE_SCALAR"]),
                       ("pair", ["-DQWEN4_BRIDGE_PAIR"]),
                       ("x8", ["-DQWEN4_BRIDGE_X8"])):
        exe = tmp_path / f"guard_{tag}"
        out = tmp_path / f"out_{tag}.bin"
        subprocess.run(
            [cc, "-O2", "-I", str(ROOT / "tools" / "qwen4"), *extra,
             "-o", str(exe), str(harness), "-lm"],
            check=True, capture_output=True, timeout=120)
        r = subprocess.run(
            [qemu, "-L", sysroot, str(exe), str(rows), str(out)],
            capture_output=True, timeout=120)
        assert r.returncode == 0, (
            f"{tag} build died (rc={r.returncode}): "
            f"{r.stderr.decode(errors='replace')[:400]}")
        assert f"S={rows} mism=0".encode() in r.stdout
        outs.append(out.read_bytes())
    for o in outs[1:]:
        assert outs[0] == o


def test_exact_pack_flag():
    _, _, exact = swb.parse_dispatch_flags(BASE + ["--exact-pack"])
    assert exact is True


def test_exact_pack_and_matvec_is_an_explicit_error():
    with pytest.raises(SystemExit, match="envelope arm only"):
        swb.parse_dispatch_flags(BASE + ["--exact-pack", "--matvec"])


def _mint(base, *names):
    for nm in names:
        p = base / nm / "out"
        p.mkdir(parents=True, exist_ok=True)
        (p / "program-0.anec").write_bytes(b"x")


def test_rung_exact_lean_when_minted(tmp_path, monkeypatch):
    monkeypatch.delenv("QWEN4_DOWN_PACK", raising=False)
    _mint(tmp_path, "envpack_guN256", "envpack_downK256")
    rows, gu, dn, covering = swb.pick_pack_rung(tmp_path, 256)
    assert (rows, covering) == (256, False)
    assert gu.parent.parent.name == "envpack_guN256"
    assert dn.parent.parent.name == "envpack_downK256"


def test_rung_covering_144_for_S128(tmp_path, monkeypatch):
    monkeypatch.delenv("QWEN4_DOWN_PACK", raising=False)
    _mint(tmp_path, "envpack_gu128", "envpack_down128",
          "envpack_guN144", "envpack_downK144")
    rows, gu, dn, covering = swb.pick_pack_rung(tmp_path, 128)
    assert (rows, covering) == (144, True)
    assert gu.parent.parent.name == "envpack_guN144"
    assert dn.parent.parent.name == "envpack_downK144"


def test_rung_exact_pack_flag_forces_fat(tmp_path, monkeypatch):
    monkeypatch.delenv("QWEN4_DOWN_PACK", raising=False)
    _mint(tmp_path, "envpack_gu128", "envpack_down128",
          "envpack_guN144", "envpack_downK144")
    rows, gu, dn, covering = swb.pick_pack_rung(tmp_path, 128, exact_pack=True)
    assert (rows, covering) == (128, False)
    assert gu.parent.parent.name == "envpack_gu128"
    assert dn.parent.parent.name == "envpack_down128"


def test_rung_pad_bound_max144_2S(tmp_path, monkeypatch):
    monkeypatch.delenv("QWEN4_DOWN_PACK", raising=False)
    # S=100: r=144 <= max(144, 200) -> covering allowed
    _mint(tmp_path, "envpack_guN144", "envpack_downK144")
    rows, _, _, covering = swb.pick_pack_rung(tmp_path, 100)
    assert (rows, covering) == (144, True)
    # S=80: r=144 > max(144, 160)? 144 <= 160 -> allowed
    rows, _, _, covering = swb.pick_pack_rung(tmp_path, 80)
    assert (rows, covering) == (144, True)


def test_rung_falls_back_to_exact_when_no_covering_pair(tmp_path, monkeypatch):
    monkeypatch.delenv("QWEN4_DOWN_PACK", raising=False)
    _mint(tmp_path, "envpack_gu64", "envpack_down64")  # fat exact pair only
    rows, gu, dn, covering = swb.pick_pack_rung(tmp_path, 64)
    assert (rows, covering) == (64, False)
    assert gu.parent.parent.name == "envpack_gu64"


def test_rung_no_pack_is_an_error(tmp_path, monkeypatch):
    monkeypatch.delenv("QWEN4_DOWN_PACK", raising=False)
    with pytest.raises(SystemExit, match="no pack"):
        swb.pick_pack_rung(tmp_path, 128)


def _ane_direct_stub(weights):
    """Stub Prog/SubmitWorker pair that computes the block in numpy, so
    main() runs end-to-end on a host with no ANE hardware. gu packs map
    x -> gate/up f16 lanes, down packs map the bridged input -> y."""
    import numpy as np

    class _StubProg:
        def __init__(self, path, share=None):
            self.path = str(path)
            self._srcs = {}
            self._dsts = {}

        def src_view(self, idx, shape):
            return self._srcs.setdefault((idx, shape),
                                         np.zeros(shape, "<f2"))

        def dst_view(self, idx, shape):
            is_gu = "gu" in Path(self.path).parent.parent.name
            dt = "<f2" if is_gu else np.float64
            return self._dsts.setdefault((idx, shape), np.zeros(shape, dt))

        def exec_only(self):
            name = Path(self.path).parent.parent.name
            if "gu" in name:
                inp = next(v for (i, sh), v in self._srcs.items()
                           if sh[1] == 2048)
                out = next(v for (i, sh), v in self._dsts.items()
                           if sh[1] == 2048)
                x = inp.astype(np.float64)
                out[:] = 0
                out[:, :512] = (x @ weights["wg"].T).astype("<f2")
                out[:, 512:1024] = (x @ weights["wu"].T).astype("<f2")
            else:
                inp = next(v for (i, sh), v in self._srcs.items()
                           if sh[1] == 512)
                out = next(v for (i, sh), v in self._dsts.items()
                           if sh[1] == 2048)
                out[:] = inp.astype(np.float64) @ weights["wd"].T
            return 0.0

    class _StubWorker:
        def __init__(self, path, share=None):
            self.prog = _StubProg(path, share)

        def submit(self):
            self.prog.exec_only()

        def wait(self):
            return 0.0

        def free(self):
            pass

    return _StubProg, _StubWorker


@pytest.mark.parametrize("flags,bridge_env", [
    ([], "numpy"), (["--exact-pack"], "numpy"),
    (["--no-pipeline"], "numpy"), (["--no-pipeline", "--exact-pack"], "numpy"),
    ([], "scalar"), (["--no-pipeline"], "scalar"),
])
def test_main_all_four_modes_smoke(tmp_path, monkeypatch, capsys, flags,
                                   bridge_env):
    """Stubbed ane_direct: main() runs clean on all four dispatch modes
    (regression: the serial arm crashed with UnboundLocalError on x_pad)
    and emits the exact [:S] output slice of the selected rung. The
    scalar-bridge env runs both the pipelined and the --no-pipeline arm
    with the scalar C bridge selected (QWEN4_BRIDGE=scalar)."""
    import numpy as np
    rng = np.random.default_rng(3)
    wdir = tmp_path / "weights"
    wdir.mkdir()
    weights = {
        "wg": rng.standard_normal((512, 2048)) * 0.02,
        "wu": rng.standard_normal((512, 2048)) * 0.02,
        "wd": rng.standard_normal((2048, 512)) * 0.02,
    }
    for nm, fname in (("wg", "gate"), ("wu", "up"), ("wd", "down")):
        np.save(wdir / f"{fname}.npy", weights[nm])
    base = tmp_path / "packs"
    _mint(base, "envpack_gu128", "envpack_down128",
          "envpack_guN144", "envpack_downK144")
    stub_prog, stub_worker = _ane_direct_stub(weights)
    monkeypatch.setattr(swb, "Prog", stub_prog)
    monkeypatch.setattr(swb, "SubmitWorker", stub_worker)
    linked = []
    monkeypatch.setattr(swb, "resident_enabled", lambda: True)
    monkeypatch.setattr(swb, "link_resident",
                        lambda progs: linked.append(len(list(progs))) or 0)
    monkeypatch.setenv("QWEN4_BRIDGE", bridge_env)
    monkeypatch.delenv("QWEN4_DOWN_PACK", raising=False)
    tag = "-".join(f.lstrip("-") for f in flags) or "default"
    tag += f"-{bridge_env}"
    dump = tmp_path / f"y-{tag}.npy"
    monkeypatch.setenv("QWEN4_DUMP_Y", str(dump))
    monkeypatch.setattr(sys, "argv",
                        ["session_wide_block.py", "session.bin", str(base),
                         "128", "3", "--weights", str(wdir)] + flags)
    swb.main()
    assert "PARITY-OK" in capsys.readouterr().out
    # the programs that alternate on the device keep each other's buffers in
    # the DART: four in the pipelined arm (two gu + two down), two otherwise
    assert linked == ([2] if "--no-pipeline" in flags else [4])
    y = np.load(dump)
    assert y.shape == (128, 2048)  # exact [:S] slice of the rung output


def test_main_colocates_before_it_starts_its_workers():
    """The workers inherit the narrowed mask only if it is set before they exist; the check is the order of the two calls in main()."""
    import ast
    tree = ast.parse((ROOT / "tools" / "qwen4" / "session_wide_block.py").read_text())
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    first = {}
    for n in ast.walk(main):
        if isinstance(n, ast.Call):
            name = getattr(n.func, "id", getattr(n.func, "attr", None))
            if name in ("colocate_fast_cpu", "SubmitWorker"):
                first[name] = min(first.get(name, n.lineno), n.lineno)
    assert set(first) == {"colocate_fast_cpu", "SubmitWorker"}
    assert first["colocate_fast_cpu"] < first["SubmitWorker"]


def _argv(*args):
    return mock.patch.object(
        sys, "argv", ["session_wide_block.py", "session.bin", "packs", *args])


def test_main_missing_args_is_a_usage_error():
    with mock.patch.object(sys, "argv", ["session_wide_block.py"]), \
            pytest.raises(SystemExit, match="usage"):
        swb.main()


def test_main_non_integer_s_refused():
    with _argv("abc"), pytest.raises(SystemExit, match="integer"):
        swb.main()


def test_main_zero_s_refused():
    # S=0 reached the summary's mean_ms / S and S * 1000 / mean_ms divides
    with _argv("0"), pytest.raises(SystemExit, match=">= 1"):
        swb.main()


def test_main_non_integer_and_negative_rounds_refused():
    # "-1", "abc" and "1.5" all fail isdigit(), so each silently became
    # rounds=20 instead of being refused.
    for rounds in ("-1", "abc", "1.5"):
        with _argv("128", rounds), pytest.raises(SystemExit, match="integer|>= 1"):
            swb.main()


def test_main_zero_rounds_refused():
    # "0".isdigit() parsed as rounds=0 -> wall_ms / rounds after the arm ran
    with _argv("128", "0"), pytest.raises(SystemExit, match=">= 1"):
        swb.main()


def test_main_trailing_weights_flag_refused():
    with _argv("128", "20", "--weights"), \
            pytest.raises(SystemExit, match="--weights"):
        swb.main()
