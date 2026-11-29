#!/usr/bin/env python3
"""Self-test for ane/h17/preflight.py — the J700 device-tree gate.

Builds a synthetic /proc/device-tree + pm_genpd summary in a temp
dir, points the module's DT/GENPD at it, and runs main(): full PASS,
then REFUSED mutations (ane status, missing dart reg, wrong iommus
link, wrong board). Host-run.
"""
import contextlib
import importlib.util
import io
import json
import struct
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "preflight", REPO / "ane/h17/preflight.py")
pf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pf)

ANE = "soc/ane@400000000"
PMGR = "soc/power-management@300700000/power-controller@290"
DARTS = pf.DARTS


def w32(*words):
    return b"".join(struct.pack(">I", w) for w in words)


def build(root, *, ane_status=b"disabled\0", board=b"apple,j700\0",
          drop_dart_reg=False, iommus=None):
    def put(node, key, data):
        p = root / node / key
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    put("", "compatible", board)
    put(ANE, "compatible", b"apple,t8140-ane\0")
    put(ANE, "status", ane_status)
    put(ANE, "reg", w32(4, 0, 0, 0x2000000))
    put(ANE, "interrupts", w32(0, 655, 4, 0, 668, 4))
    put(ANE, "power-domains", w32(0x99))
    put(PMGR, "status", b"okay\0")
    put(PMGR, "reg", w32(0x290, 4))
    put(PMGR, "phandle", w32(0x99))
    phs = [0x51, 0x52, 0x53]
    for (node, base, size), ph in zip(DARTS, phs):
        n = node.lstrip("/")
        put(n, "compatible", b"apple,t8140-dart\0apple,t8110-dart\0")
        put(n, "status", b"disabled\0")
        if not drop_dart_reg:
            put(n, "reg", w32(base >> 32, base & 0xFFFFFFFF, 0, size))
        else:
            (root / n / "reg").unlink(missing_ok=True)
        put(n, "power-domains", w32(0x99))
        put(n, "phandle", w32(ph))
    put(ANE, "iommus", iommus if iommus is not None else
        w32(0x51, 0, 0x52, 0, 0x53, 0))


def run(root, genpd_lines=("ane_sys  off  0\n",)):
    g = root / "genpd"
    if genpd_lines is None:
        g.unlink(missing_ok=True)
    else:
        g.write_text("".join(genpd_lines))
    old = pf.DT, pf.GENPD
    pf.DT, pf.GENPD = root, g
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = pf.main()
    finally:
        pf.DT, pf.GENPD = old
    return rc, json.loads(buf.getvalue())


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        build(root)
        rc, out = run(root)
        check("pass rc", rc == 0)
        check("pass verdict", out["verdict"] == "PASS")
        check("all checks pass", all(c["pass"] for c in out["checks"]))
        check("genpd read", out["genpd_ane_sys"] == "off")
        names = {c["name"] for c in out["checks"]}
        check("check names", names == {
            "board-j700", "ane-compatible", "ane-disabled",
            "ane-window", "ane-irqs", "ane-sys-pmgr",
            "ane-power-domain", "ane-dart-links",
            "dart-401800000", "dart-401820000", "dart-401840000"})

        # mutation: ane already enabled -> REFUSED
        build(root, ane_status=b"okay\0")
        rc, out = run(root)
        check("enabled refused", rc == 2 and out["verdict"] == "REFUSED")
        failed = {c["name"] for c in out["checks"] if not c["pass"]}
        check("enabled names", failed == {"ane-disabled"})

        # mutation: missing dart reg -> that dart's check fails
        build(root, drop_dart_reg=True)
        rc, out = run(root)
        failed = {c["name"] for c in out["checks"] if not c["pass"]}
        if not (rc == 2 and failed == {"dart-401800000",
                                       "dart-401820000",
                                       "dart-401840000"}):
            print("dart-refusal actual:", rc, sorted(failed),
                  file=sys.stderr)
            fails.append("dart reg refused")

        # mutation: wrong iommus link
        build(root, iommus=w32(0x51, 0, 0x52, 0, 0x54, 0))
        rc, out = run(root)
        failed = {c["name"] for c in out["checks"] if not c["pass"]}
        check("iommus refused", failed == {"ane-dart-links"})

        # mutation: wrong board
        build(root, board=b"apple,j313\0")
        rc, out = run(root)
        failed = {c["name"] for c in out["checks"] if not c["pass"]}
        check("board refused", failed == {"board-j700"})

        # genpd file absent -> observed only, still PASS
        build(root)
        rc, out = run(root, genpd_lines=None)
        check("genpd absent passes", rc == 0 and
              out["genpd_ane_sys"] is None)

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
