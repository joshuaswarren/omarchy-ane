#!/usr/bin/env python3
"""Self-test for tools/promote_chip.py — the default-on/opt-in flip.

insert_on seating, join_names, edit_overlays row+header edits and
refusals, state_line's one-line rule, edit_dts both directions and
its refusal paths, and edit_check's case-list edits incl. the
collapsed-arm rebuild. Host-run (stdlib only).
"""
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "promote_chip", REPO / "tools/promote_chip.py")
pc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pc)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    def raises(name, fn, needle=None):
        try:
            fn()
        except pc.Refuse as e:
            if needle is None or needle in str(e):
                return
            print(f"{name}: wrong message: {e}", file=sys.stderr)
        else:
            print(f"{name}: accepted", file=sys.stderr)
        fails.append(name)

    # insert_on: FIRST_CLASS keep order, promoted chips sort after
    on = ["t8103", "t6001", "t6021"]
    pc.insert_on(on, "t8112")
    check("insert tail", on == ["t8103", "t6001", "t6021", "t8112"])
    pc.insert_on(on, "t6000")
    check("insert sorted", on == ["t8103", "t6001", "t6021",
                                  "t6000", "t8112"])
    on = ["t8112"]
    pc.insert_on(on, "t6001")
    check("insert first-class", on == ["t6001", "t8112"])
    on = ["T8103", "T6021"]
    pc.insert_on(on, "T6001")
    check("insert case kept", on == ["T8103", "T6001", "T6021"])

    # join_names
    check("join 0", pc.join_names([]) == "")
    check("join 1", pc.join_names(["a"]) == "a")
    check("join 3", pc.join_names(["a", "b", "c"]) == "a, b and c")

    # edit_overlays on synthetic text
    overlays = (
        "# Tested SoCs are enabled (T8103, T6001, T6021).\n"
        "t8103 t8103-ane.dts enabled\n"
        "t8112 t8112-ane.dts opt-in\n"
        "t6001 t6001-ane.dts enabled\n"
        "t6021 t6021-ane.dts enabled\n")
    out = pc.edit_overlays(overlays, "t8112", True)
    check("ov promote row", "t8112 t8112-ane.dts enabled" in out)
    check("ov promote header",
          "(T8103, T6001, T6021, T8112)" in out)
    out = pc.edit_overlays(overlays.replace(
        "t8112 t8112-ane.dts opt-in",
        "t8112 t8112-ane.dts enabled").replace(
            "(T8103, T6001, T6021)", "(T8103, T6001, T6021, T8112)"),
        "t8112", False)
    check("ov optin row", "t8112 t8112-ane.dts opt-in" in out)
    check("ov optin header", "(T8103, T6001, T6021)" in out)
    raises("ov no row", lambda: pc.edit_overlays(overlays, "t9999",
                                                 True), "no row")
    raises("ov disabled", lambda: pc.edit_overlays(
        overlays + "t9000 t9000-ane.dts disabled\n", "t9000", True),
        "disabled")
    raises("ov no header", lambda: pc.edit_overlays(
        "t8112 t8112-ane.dts opt-in\n", "t8112", True), "header")

    # state_line
    dts = ("x\n * Overlay state: opt-in (\"ane-t8112\" in /etc/x).\n"
           "y\n")
    check("state_line", pc.state_line(dts, "t8112").startswith(
        " * Overlay state:"))
    raises("state none", lambda: pc.state_line("x\ny\n", "t8112"),
           "exactly one")
    raises("state two", lambda: pc.state_line(
        " * Overlay state: a\n * Overlay state: b\n", "t8112"),
        "exactly one")

    # edit_dts: promote removes marker + rewrites state
    marker = pc.MARKER.format(chip="t8112")
    dts_opt = ("hdr\n * Overlay state: opt-in (\"ane-t8112\" in "
               "/etc/x).\n" + marker + "tail\n")
    out = pc.edit_dts(dts_opt, "t8112", True, note="PR #1")
    check("dts promote marker", "omarchy,opt-in" not in out)
    check("dts promote state", "on by default (PR #1)." in out)
    out = pc.edit_dts(dts_opt, "t8112", True)
    check("dts promote no-note", "on by default." in out)
    # already enabled -> no-op
    check("dts promote noop",
          pc.edit_dts("no marker here\n * Overlay state: x\n",
                      "t8112", True) == "no marker here\n"
              " * Overlay state: x\n")
    # opt-in: marker inserted after skip-if-compatible
    dts_on = ("hdr\n * Overlay state: on by default.\n"
              '\tomarchy,skip-if-compatible = "apple,t8112-ane";\n'
              "tail\n")
    out = pc.edit_dts(dts_on, "t8112", False)
    check("dts optin marker", marker in out)
    check("dts optin order",
          out.index("skip-if-compatible") <
          out.index("omarchy,opt-in"))
    check("dts optin state", 'opt-in ("ane-t8112"' in out)
    # already opt-in -> no-op
    check("dts optin noop",
          pc.edit_dts(dts_opt, "t8112", False) == dts_opt)
    raises("dts bad marker", lambda: pc.edit_dts(
        'x\nomarchy,opt-in = "ane-t8112";\n * Overlay state: s\n',
        "t8112", True), "expected shape")
    raises("dts no anchor", lambda: pc.edit_dts(
        " * Overlay state: on by default.\nnothing\n", "t8112",
        False), "skip-if-compatible")

    # edit_check: synthetic case arms
    check_text = ("case x in\n"
                  '  t8103|t6001|t6021|"") ;;\n'
                  "  t8112|t6000)\n"
                  "    echo UNTESTED;;\n"
                  "esac\n")
    out = pc.edit_check(check_text, "t8112", True)
    check("check promote on", 't8103|t6001|t6021|t8112|"") ;;' in out)
    check("check promote off", "  t6000)\n" in out)
    out2 = pc.edit_check(out, "t8112", False)
    check("check optin back", "  t6000|t8112)\n" in out2 and
          't8103|t6001|t6021|"") ;;' in out2)
    raises("check no arms", lambda: pc.edit_check(
        "nothing here\n", "t8112", True), "expected shape")

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
