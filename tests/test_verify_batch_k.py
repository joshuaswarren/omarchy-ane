#!/usr/bin/env python3
"""Host checks for tools/qwen4/verify_batch_k.py's envelope rung choice.
No device, no libane, no real packs.

Auto mode (the default) picks S from the packs minted under base. The
loader must then run the pack family the pick was made on, and the fat
fallback must not reach the S >= 256 fat packs, which produced wrong
outputs on T6001 ABI-1 (K=1 maxdiff ~0.92).
"""

import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "qwen4"))

with mock.patch("ctypes.CDLL"):
    import verify_batch_k as vbk  # noqa: E402


def _mint(base, *names):
    for name in names:
        out = base / name / "out"
        out.mkdir(parents=True)
        (out / "program-0.anec").write_bytes(b"")


def test_lean_rung_covers_k_up_to_s(tmp_path):
    _mint(tmp_path, "envpack_guN144", "envpack_downK144",
          "envpack_gu128", "envpack_down128")
    assert vbk.pick_envelope_s(128, tmp_path) == 144
    assert vbk.pick_envelope_s(144, tmp_path) == 144
    assert vbk.pick_envelope_s(145, tmp_path) is None


def test_auto_pick_runs_the_lean_gate_up_it_picked(tmp_path):
    # Both families minted at 256: the pick is made on the lean pair,
    # so the gate|up program must be envpack_guN256, not envpack_gu256.
    _mint(tmp_path, "envpack_guN256", "envpack_downK256",
          "envpack_gu256", "envpack_down256")
    s = vbk.pick_envelope_s(200, tmp_path)
    assert s == 256
    assert vbk.gu_pack_path(tmp_path, s).parent.parent.name == "envpack_guN256"


def test_fat_fallback_stops_at_128_rows(tmp_path):
    _mint(tmp_path, "envpack_gu128", "envpack_down128",
          "envpack_gu256", "envpack_down256")
    assert vbk.pick_envelope_s(128, tmp_path) == 128
    assert vbk.pick_envelope_s(200, tmp_path) is None


def test_explicit_fat_only_s_still_loads_fat(tmp_path):
    _mint(tmp_path, "envpack_gu64", "envpack_down64")
    assert vbk.gu_pack_path(tmp_path, 64).parent.parent.name == "envpack_gu64"


def test_k_below_one_is_refused_not_silently_verified(tmp_path):
    # K=0 divides by itself in us_per_candidate; K=-1 slices y[:K] and
    # orc[:K] into S-1 rows and can still pass parity on the wrong set.
    import pytest
    for k in (0, -1, -144):
        with pytest.raises(SystemExit):
            vbk.check_k_positive(k)
    vbk.check_k_positive(1)


def test_rounds_env_var_must_be_a_positive_integer():
    # QWEN4_ROUNDS=0 divides the device sum by itself; a negative count
    # runs the loop zero times and the median indexes an empty list.
    import pytest
    for raw in ("0", "-4", "abc", "", None):
        with pytest.raises(SystemExit):
            vbk.parse_rounds(raw)
    assert vbk.parse_rounds("24") == 24


def test_non_integer_k_and_s_refuse_before_loading(monkeypatch):
    import pytest
    for argv in (["vbk", "abc"], ["vbk", "8", "/tmp", "/tmp", "abc"]):
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit):
            vbk.main()
