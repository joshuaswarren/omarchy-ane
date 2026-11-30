#!/usr/bin/env python3
"""Self-test for ane/h13/ascdbg_probe.py — probe-line emitters.

mov_imm's movz + conditional movk chain (one per nonzero 16-bit
chunk), and probe()'s full line sequence: ldr at the probed address,
ESR/FAR exfil pairs, and the ESR clear. Host-run (stdlib only).
"""
import importlib.util
import sys
from pathlib import Path

H13 = Path(__file__).resolve().parent
sys.path.insert(0, str(H13))
import ascdbg_regs as a

spec = importlib.util.spec_from_file_location(
    "ascdbg_probe", H13 / "ascdbg_probe.py")
ap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ap)


def main():
    fails = []

    def check(name, got, want):
        if got != want:
            fails.append(f"{name}: got {got!r} want {want!r}")

    # mov_imm: movz always; movk only for nonzero 16-bit chunks
    lines = ap.mov_imm(19, 0x1234)
    check("imm16 count", len(lines), 1)
    check("movz low", a.movz(19, 0x1234, 0) in
          [int(x.split()[2], 16) for x in lines], True)
    check("imm one line", lines[0].endswith("# x19 = 0x1234"), True)

    lines = ap.mov_imm(19, 0x2b400000)  # nonzero only at bit 30-ish
    check("imm hi count", len(lines), 2)
    enc = [int(x.split()[2], 16) for x in lines]
    check("imm hi enc", enc, [a.movz(19, 0, 0), a.movk(19, 0x2b40, 16)])

    lines = ap.mov_imm(19, 0x1deadbeefcafe)
    check("imm full count", len(lines), 4)

    # probe(): mov_imm + ldr + ESR read/exfil + FAR read/exfil + clear
    lines = ap.probe(0x204000000)
    n_addr = len(ap.mov_imm(19, 0x204000000))
    check("probe count", len(lines), n_addr + 1 + 1 + 3 + 1 + 3 + 1)
    check("ldr line", f"itr 0x1010000 0xb9400260 500  # ldr w0, [0x204000000]"
          in lines, True)
    check("esr mrs", any("mrs x18, ESR_EL1" in x for x in lines), True)
    check("esr exfil", any("ESR@" in x and "0x204000000" in x and
                           "[63:32]" in x for x in lines), True)
    check("far exfil", any("FAR@" in x and "0x204000000" in x and
                           "[31:0]" in x for x in lines), True)
    check("esr clear", lines[-1].endswith("# msr ESR_EL1, xzr"), True)

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
