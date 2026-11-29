#!/usr/bin/env python3
"""Self-test for tools/aurora_dt.py — the CHIP.dtsi text transforms.

drop_switch (line removal, preceding comment, blank-line collapse,
absent -> Refuse), add_blocks (marketing name + okay blocks), the
REF regex (label vs &{/path} forms), and render's routing/refusals.
Host-run (stdlib only).
"""
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "aurora_dt", REPO / "tools/aurora_dt.py")
ad = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ad)

SW = ad.SWITCH  # "#define APPLE_ANE_UNTESTED"


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    def raises(name, fn, kind=ad.Refuse, needle=None):
        try:
            fn()
        except kind as e:
            if needle is None or needle in str(e):
                return
            print(f"{name}: wrong message: {e}", file=sys.stderr)
        else:
            print(f"{name}: accepted", file=sys.stderr)
        fails.append(name)

    # drop_switch
    text = "line a\n" + SW + "\nline b\n"
    check("drop basic", ad.drop_switch(text) == "line a\nline b\n")
    text = "line a\n/* comment */\n" + SW + "\nline b\n"
    check("drop comment", ad.drop_switch(text) ==
          "line a\nline b\n")
    text = "/* multi\n * line */\n" + SW + "\nnext\n"
    check("drop multiline comment", ad.drop_switch(text) == "next\n")
    raises("drop absent", lambda: ad.drop_switch("x\ny\n"),
           needle="no " + SW)

    # add_blocks
    out = ad.add_blocks("old\n", "t8112", ["&ane", "&{/soc/dart}"])
    check("add marketing", "the M2:" in out)
    check("add blocks", '&ane {\n\tstatus = "okay";\n};' in out and
          '&{/soc/dart} {\n\tstatus = "okay";\n};' in out)
    check("add keeps old", out.startswith("old\n"))
    out = ad.add_blocks("old", "t9999", ["&x"])
    check("add unknown chip", "the T9999:" in out)

    # REF regex
    check("ref label", ad.REF.fullmatch("&ane"))
    check("ref path", ad.REF.fullmatch("&{/soc/ane@400000000}"))
    check("ref dotted path", ad.REF.fullmatch("&{/a/b@c,d.e+f-g}"))
    for bad in ("&", "&9bad", "&ane;", "ane", "&{rel}"):
        check(f"ref {bad!r}", not ad.REF.fullmatch(bad))

    # render routing
    check("render switch", ad.render("a\n" + SW + "\nb\n", "t8112",
                                     "switch", []) == "a\nb\n")
    out = ad.render("a\n", "t6021", "blocks", ["&ane"])
    check("render blocks", '&ane {\n\tstatus = "okay";\n};' in out)
    raises("render bad ref", lambda: ad.render("a", "t8112",
                                              "blocks", ["ane"]))
    raises("render empty blocks", lambda: ad.render(
        "a", "t8112", "blocks", []))
    raises("render unknown how", lambda: ad.render(
        "a", "t8112", "rewrite", ["&ane"]))
    raises("render switch w/ refs", lambda: ad.render(
        SW, "t8112", "switch", ["&ane"]))

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
