#!/usr/bin/env python3
"""Self-test for tools/check_no_macos_read_methods.py.

line_hits on known triggers for each pattern kind, clean lines, the
wrapped-line rule (a match starting on a line and wrapping to the
next counts on the first line; the macOS-word-plus-hex rule stays
per line), then scan() over this worktree (expect no findings) and
scan_captured's frozen count for the grandfathered H17 ledger.
Host-run.
"""
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "nomac", REPO / "tools/check_no_macos_read_methods.py")
nm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nm)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    def kinds(lines):
        return {k for _, k in nm.line_hits(lines)}

    # one trigger per representative kind
    check("code offset", "code offset" in kinds(["kc + 0x1a4f0"]))
    check("tool or command", "tool or command" in kinds(
        ["run ghidra on it"]))
    check("restore locator", "restore-image locator" in kinds(
        ["the __PRELINK_INFO section"]))
    check("apple symbol", "Apple symbol or bundle" in kinds(
        ["AppleANE driver"]))
    check("macOS value", "macOS-sourced value" in kinds(
        ["the macOS register is 0x4000"]))
    check("driver fn", "Apple driver function" in kinds(
        ["calls ANE_Init(...)"]))
    check("kc address", "kernelcache address" in kinds(
        ["at 0xfffffe007000"]))
    check("struct offset", "driver struct offset or operand" in
          kinds(["dev + 0x38 holds it"]))
    check("decoded", "decoded provenance" in kinds(
        ["DeviceTree.arm-io.ane"]))
    check("kc locator", "restore-image or kernelcache locator" in
          kinds(["read the kernelcache"]))
    check("27.0", "macOS 27.0 provenance" in kinds(
        ["from macOS 27.0"]))
    check("vendor type", "vendor type, class or instruction quote" in
          kinds(["the blraa instruction"]))
    check("decode wording", "decode wording" in kinds(
        ["from the static decode"]))

    # clean lines produce nothing
    check("clean", nm.line_hits([
        "the register at 0x4000 powers the block",
        "lane 3 finished in 1234 ns",
        "apple pie is not a driver symbol",
    ]) == [])

    # wrap rule: match spanning a comment continuation counts on line 1
    hits = nm.line_hits(["# decoded", "#   statically by hand"])
    check("wrap first-line", hits and hits[0][0] == 1)

    # macOS-word-plus-hex stays per line: word on line 1, hex on
    # line 2 joined across lines must NOT match
    check("macos per-line", "macOS-sourced value" not in
          kinds(["the macOS boot", "value 0x4000"]))

    # line numbers are 1-based and per-line
    hits = nm.line_hits(["clean", "ghidra here", "clean"])
    check("line numbers", hits == [(2, "tool or command")])

    # the ratchet: findings must equal the baseline exactly, and the
    # captured count must equal its frozen number -> main() rc 0
    import contextlib, io
    buf = io.StringIO()
    sys.argv = ["check_no_macos_read_methods.py"]
    with contextlib.redirect_stdout(buf):
        rc = nm.main()
    check("main rc", rc == 0)
    check("main ok", "ok:" in buf.getvalue())
    counts = nm.scan_captured(str(REPO))
    check("captured", counts == {"data/h17/t8140-stage4.json": 121})

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
