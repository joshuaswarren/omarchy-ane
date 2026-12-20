#!/usr/bin/env python3
"""CPU-only unit tests for session_wide_block's covering-lean-rung
dispatch (pick_pack_rung) and the LUT bridge width safety guards
(select_bridge). No ANE device, no packs: a fake pack tree under a
tmp dir stands in for the minted envpacks.

Guards under test (do not regress):
  * the covering rung never goes BELOW S (r >= S -- a smaller rung would
    drop real rows, not bit-exact);
  * the covering rung never exceeds max(144, 2*S) pad rows (the DMA cost
    of padding past 2x outweighs the lean constants);
  * exact-S lean pair is preferred over any covering rung;
  * --exact-pack falls back to the fat envpack_gu{S}/envpack_down{S}
    family, then gu{S}/down{S};
  * QWEN4_DOWN_PACK overrides the down pack and errors when missing;
  * select_bridge: width == 1024 -> non-strided f64; width > 1024 ->
    strided f64s; width < 1024 -> numpy fallback (never read past the
    row: both C kernels always read 1024 lanes per row).

Run: python3 tools/qwen4/test_session_wide_block_rung.py
"""
import os
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

# CPU-only: stub ane_direct (it dlopens libane.so at import time) so the
# dispatch/guard functions can be tested without a device or libane build.
_fake = types.ModuleType("ane_direct")
_fake.Prog = object
_fake.SubmitWorker = object
_fake.colocate_fast_cpu = lambda *a, **k: None
_fake.link_resident = lambda *a, **k: None
_fake.resident_enabled = lambda *a, **k: False
sys.modules["ane_direct"] = _fake

import session_wide_block as swb


def mint(base: Path, name: str):
    p = base / name / "out"
    p.mkdir(parents=True, exist_ok=True)
    (p / "program-0.anec").write_bytes(b"\0" * 16)


def make_tree(names):
    tmp = tempfile.mkdtemp(prefix="swb-rung-test-")
    base = Path(tmp)
    for n in names:
        mint(base, n)
    return base


FAILS = []


def check(cond, msg):
    if cond:
        print(f"  ok: {msg}")
    else:
        print(f"  FAIL: {msg}")
        FAILS.append(msg)


def test_exact_lean_preferred():
    print("test_exact_lean_preferred")
    base = make_tree(["envpack_guN128", "envpack_downK128",
                      "envpack_guN144", "envpack_downK144"])
    rows, gu, dn, covering = swb.pick_pack_rung(base, 128)
    check(rows == 128 and not covering, "exact-S lean pair wins over rung 144")
    check(gu.parent.parent.name == "envpack_guN128"
          and dn.parent.parent.name == "envpack_downK128", "lean paths")


def test_covering_rung_bounds():
    print("test_covering_rung_bounds")
    base = make_tree(["envpack_guN144", "envpack_downK144",
                      "envpack_guN256", "envpack_downK256"])
    # S=128: no exact lean pair -> smallest rung >= S within max(144, 2S)
    rows, gu, dn, covering = swb.pick_pack_rung(base, 128)
    check(covering and rows == 144, f"S=128 -> rung 144 (got {rows})")
    check(128 <= rows <= max(144, 2 * 128), "rung within [S, max(144,2S)]")
    # S=200: rung 256, bound max(144,400)=400
    rows, _, _, covering = swb.pick_pack_rung(base, 200)
    check(covering and rows == 256, f"S=200 -> rung 256 (got {rows})")
    check(200 <= rows <= max(144, 2 * 200), "S=200 rung within bounds")
    # S=64: smallest rung >= 64 is 144, bound max(144,128)=144 -> 144
    rows, _, _, covering = swb.pick_pack_rung(base, 64)
    check(covering and rows == 144, f"S=64 -> rung 144 (got {rows})")
    # with rung 128 minted it wins the cover for S <= 128 requests
    base128 = make_tree(["envpack_guN128", "envpack_downK128",
                         "envpack_guN144", "envpack_downK144"])
    rows, gu, _, covering = swb.pick_pack_rung(base128, 96)
    check(covering and rows == 128
          and gu.parent.parent.name == "envpack_guN128",
          f"S=96 -> rung 128 (got {rows})")
    rows, _, _, covering = swb.pick_pack_rung(base128, 64)
    check(covering and rows == 128, f"S=64 -> rung 128 (got {rows})")
    # with rung 64 minted it wins the cover for S <= 64 requests
    base64 = make_tree(["envpack_guN64", "envpack_downK64",
                        "envpack_guN128", "envpack_downK128"])
    rows, gu, _, covering = swb.pick_pack_rung(base64, 32)
    check(covering and rows == 64
          and gu.parent.parent.name == "envpack_guN64",
          f"S=32 -> rung 64 (got {rows})")
    rows, _, _, covering = swb.pick_pack_rung(base64, 64)
    check(not covering and rows == 64, f"S=64 -> exact lean (got {rows})")
    # with rung 32 minted it wins the cover for S <= 32 requests
    base32 = make_tree(["envpack_guN32", "envpack_downK32",
                        "envpack_guN64", "envpack_downK64"])
    rows, gu, _, covering = swb.pick_pack_rung(base32, 16)
    check(covering and rows == 32
          and gu.parent.parent.name == "envpack_guN32",
          f"S=16 -> rung 32 (got {rows})")
    rows, _, _, covering = swb.pick_pack_rung(base32, 32)
    check(not covering and rows == 32,
          f"S=32 -> exact lean (got {rows})")
    # with rung 96 minted it wins the cover for 64 < S <= 96 requests
    base96 = make_tree(["envpack_guN96", "envpack_downK96",
                        "envpack_guN128", "envpack_downK128"])
    rows, gu, _, covering = swb.pick_pack_rung(base96, 80)
    check(covering and rows == 96
          and gu.parent.parent.name == "envpack_guN96",
          f"S=80 -> rung 96 (got {rows})")
    rows, _, _, covering = swb.pick_pack_rung(base96, 96)
    check(not covering and rows == 96,
          f"S=96 -> exact lean (got {rows})")
    # lower-bound guard: the covering loop must never return r < S. With
    # only rung 144 minted and S=200, no rung covers S within the bound
    # (256 > max(144,400)? no -- 256 <= 400 covers; use S=300 where the
    # only rung 144 < S and 256 < S -> no covering rung -> exact arm
    # falls to fat, default arm finds nothing -> SystemExit)
    base3 = make_tree(["envpack_guN144", "envpack_downK144"])
    try:
        swb.pick_pack_rung(base3, 300)
        check(False, "S=300 with only rung 144 must raise (no below-S rung)")
    except SystemExit:
        check(True, "no covering rung >= S -> SystemExit, never r < S")
    # exact arm with no exact pack also raises rather than picking a rung
    try:
        swb.pick_pack_rung(base3, 100, exact_pack=True)
        check(False, "exact_pack with no exact pack should raise")
    except SystemExit:
        check(True, "exact_pack with no exact pack raises SystemExit")


def test_fat_fallback():
    print("test_fat_fallback")
    base = make_tree(["envpack_gu128", "envpack_down128"])
    rows, gu, dn, covering = swb.pick_pack_rung(base, 128, exact_pack=True)
    check(rows == 128 and not covering
          and gu.parent.parent.name == "envpack_gu128"
          and dn.parent.parent.name == "envpack_down128",
          "exact_pack falls back to fat envpack family")
    base2 = make_tree(["gu64", "down64"])
    rows, gu, dn, covering = swb.pick_pack_rung(base2, 64, exact_pack=True)
    check(gu.parent.parent.name == "gu64" and dn.parent.parent.name == "down64",
          "bare gu{S}/down{S} fallback")


def test_down_override():
    print("test_down_override")
    # the override binds on the exact/fat fallback path (the covering
    # lean branch returns before it): exact_pack S=128 with only the
    # fat gu pack minted + override down pack
    base = make_tree(["envpack_gu128", "envpack_down256"])
    os.environ["QWEN4_DOWN_PACK"] = "envpack_down256"
    try:
        rows, gu, dn, covering = swb.pick_pack_rung(base, 128, exact_pack=True)
        check(dn.parent.parent.name == "envpack_down256"
              and gu.parent.parent.name == "envpack_gu128",
              "QWEN4_DOWN_PACK overrides the down pack on the fat path")
        os.environ["QWEN4_DOWN_PACK"] = "envpack_missing"
        try:
            swb.pick_pack_rung(base, 128)
            check(False, "missing override should raise")
        except SystemExit:
            check(True, "missing QWEN4_DOWN_PACK raises SystemExit")
    finally:
        os.environ.pop("QWEN4_DOWN_PACK", None)


def test_no_pack():
    print("test_no_pack")
    base = make_tree([])
    try:
        swb.pick_pack_rung(base, 128)
        check(False, "empty tree should raise")
    except SystemExit:
        check(True, "empty tree raises SystemExit")


class FakeLib:
    def __init__(self, syms):
        self._syms = syms

    def __getattr__(self, name):
        if name in self._syms:
            return object()
        raise AttributeError(name)


def test_bridge_width_guards():
    print("test_bridge_width_guards")
    lib = FakeLib({"lut_swiglu_bridge_f64", "lut_swiglu_bridge_f64s"})
    sym, strided = swb.select_bridge(lib, 1024)
    check(sym == "lut_swiglu_bridge_f64" and not strided,
          "width 1024 -> non-strided f64")
    sym, strided = swb.select_bridge(lib, 2048)
    check(sym == "lut_swiglu_bridge_f64s" and strided,
          "width 2048 -> strided f64s")
    # lower-bound width guard: narrower than 1024 must fall back to
    # numpy -- both C kernels read 1024 lanes per row
    sym, strided = swb.select_bridge(lib, 512)
    check(sym is None and not strided, "width 512 -> numpy fallback")
    sym, strided = swb.select_bridge(None, 2048)
    check(sym is None and not strided, "no lib -> numpy fallback")
    lib2 = FakeLib({"lut_swiglu_bridge_f64"})  # no strided symbol
    sym, strided = swb.select_bridge(lib2, 2048)
    check(sym is None and not strided,
          "wide surface without strided symbol -> numpy fallback")


def main():
    test_exact_lean_preferred()
    test_covering_rung_bounds()
    test_fat_fallback()
    test_down_override()
    test_no_pack()
    test_bridge_width_guards()
    if FAILS:
        print(f"\n{len(FAILS)} FAILURES")
        sys.exit(1)
    print("\nall CPU-only rung/bridge guard tests passed")


if __name__ == "__main__":
    main()
