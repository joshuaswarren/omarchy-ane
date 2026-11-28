#!/usr/bin/env python3
"""Self-test for ane/h13/ascdbg_regs.py — ARM64 encoders and itr emitters.

Known-answer encodings for mrs/msr/movz/movk/orr/ubfm/add, the itr line
format, exfil's three-line shape, and the line counts of the selftest /
sysregs / gprs emitters. Host-run (stdlib only).
"""
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "ascdbg_regs", REPO / "ane/h13/ascdbg_regs.py")
ar = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ar)


def main():
    fails = []

    def check(name, got, want):
        if got != want:
            fails.append(f"{name}: got {got!r} want {want!r}")

    # known-answer encodings
    check("mrs CurrentEL x18", ar.mrs(18, 3, 0, 4, 2, 2), 0xD5384252)
    check("mrs MIDR x0", ar.mrs(0, 3, 0, 0, 0, 0), 0xD5380000)
    check("mrs TTBR0 x1", ar.mrs(1, 3, 0, 2, 0, 0), 0xD5382001)
    check("msr DBGDTR x18", ar.msr_dbgdtr(18), 0xD5130412)
    check("msr DBGDTR x0", ar.msr_dbgdtr(0), 0xD5130400)
    check("movz x18 imm lsl16", ar.movz(18, 0x1234, 16), 0xD2A24692)
    check("movz x0 imm 0", ar.movz(0, 1, 0), 0xD2800020)
    check("movk x18 low", ar.movk(18, 0x5678, 0), 0xF28ACF12)
    check("orr x18 xzr x5", ar.orr_reg(18, 31, 5), 0xAA0503F2)
    check("ubfm lsl32 x18 x5", ar.lsl32(18, 5), 0xD3607CB2)
    check("add x18 sp 0", ar.mov_from_sp(18), 0x910003F2)

    # every SYSREGS tuple encodes and keeps MRS opcode + rt fields
    for name, tup in ar.SYSREGS.items():
        ins = ar.mrs(18, *tup)
        if ins & 0xFFE00000 != 0xD5200000:
            fails.append(f"mrs {name}: {ins:#x} lost the MRS opcode field")
        if ins & 0x1F != 18:
            fails.append(f"mrs {name}: rt field wrong")

    # itr line format
    line = ar.itr(0xD5384252, "tag")
    check("itr shape", line.startswith("itr 0x1010000 0xd5384252 500"), True)
    check("itr tag", line.endswith("# tag"), True)
    check("itr no tag", "#" not in ar.itr(0xD5384252), True)

    # exfil emits itr + two r32 reads, hi then lo
    e = ar.exfil("x")
    check("exfil count", len(e), 3)
    check("exfil itr", e[0].startswith("itr 0x1010000 0xd5130412 500"), True)
    check("exfil hi", f"r32 {ar.DTRRX:#x}" in e[1] and "63:32" in e[1], True)
    check("exfil lo", f"r32 {ar.DTRTX:#x}" in e[2] and "31:0" in e[2], True)

    # emitter line counts
    check("selftest lines", len(ar.selftest()), 7)
    check("probe sysregs", len(ar.sysregs(["MIDR_EL1", "MPIDR_EL1"])), 8)
    check("all sysregs", len(ar.sysregs(list(ar.SYSREGS))), 4 * len(ar.SYSREGS))
    check("gprs lines", len(ar.gprs()), 4 * (18 + 12) + 4)

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
