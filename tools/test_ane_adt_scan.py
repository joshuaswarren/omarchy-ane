#!/usr/bin/env python3
"""Self-test for tools/ane_adt_scan.py — the ADT scanner's parser
and formatters.

parse over a synthetic tree (bounds errors: truncated header/data,
implausible counts, nesting depth), node_name/strings/is_ane/walk
on that tree, show_value's per-property formats, and scan's chosen
+ ane output over a small fixture. Host-run (stdlib only).
"""
import importlib.util
import struct
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "adtscan", REPO / "tools/ane_adt_scan.py")
ads = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ads)


def node(props, kids):
    out = struct.pack("<II", len(props), len(kids))
    for name, data in props:
        out += name.encode().ljust(32, b"\0")[:32]
        out += struct.pack("<I", len(data))
        out += data + bytes(-len(data) % 4)
    for k in kids:
        out += k
    return out


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    def raises(name, fn, needle=None):
        try:
            fn()
        except ads.ADTError as e:
            if needle is None or needle in str(e):
                return
            print(f"{name}: wrong error: {e}", file=sys.stderr)
        except Exception as e:
            print(f"{name}: wrong exception: {e!r}", file=sys.stderr)
        else:
            print(f"{name}: parsed", file=sys.stderr)
        fails.append(name)

    ane = node([("name", b"ane0\0"),
                ("compatible", b"apple,t6000-ane\0"),
                ("reg", struct.pack("<QQ", 0x400000000, 0x40000))], [])
    root = node(
        [("name", b"device-tree\0")],
        [node([("name", b"arm-io\0")], [ane]),
         node([("name", b"chosen\0"),
               ("chip-id", struct.pack("<I", 0x8152)),
               ("board-id", struct.pack("<I", 0x0c))], [])])
    tree, end = ads.parse(root)
    check("parse end", end == len(root))

    # bounds errors
    raises("empty", lambda: ads.parse(b""), "truncated")
    raises("short header", lambda: ads.parse(b"\x01\x00\x00"),
           "truncated")
    raises("counts", lambda: ads.parse(struct.pack("<II", 99999, 0)),
           "implausible")
    raises("prop trunc", lambda: ads.parse(
        struct.pack("<II", 1, 0) + b"ab"), "property header")
    raises("data trunc", lambda: ads.parse(
        struct.pack("<II", 1, 0) + b"prop".ljust(32, b"\0") +
        struct.pack("<I", 0x100)), "property data")

    # depth: nest deeper than DEPTH_MAX
    deep = node([("name", b"leaf\0")], [])
    for _ in range(ads.DEPTH_MAX + 1):
        deep = node([("name", b"x\0")], [deep])
    raises("depth", lambda: ads.parse(deep), "nesting")

    # helpers over the parsed tree
    names = [p for p, _ in ads.walk(tree)]
    check("walk paths", names == [
        "/", "/arm-io", "/arm-io/ane0", "/chosen"])
    pane = tree["kids"][0]["kids"][0]
    check("node_name", ads.node_name(pane) == "ane0")
    check("strings", ads.strings(b"a\0b\0\0") == ["a", "b"])
    check("is_ane name", ads.is_ane(pane))
    anon, _ = ads.parse(node(
        [("name", b"foo\0"), ("compatible", b"apple,ane-thing\0")],
        []))
    check("is_ane compat", ads.is_ane(anon))
    notane, _ = ads.parse(node(
        [("name", b"uart0\0"), ("compatible", b"apple,uart\0")], []))
    check("not ane", not ads.is_ane(notane))

    # show_value formats
    check("sv compatible", ads.show_value(
        "compatible", b"apple,x\0apple,y\0") == ["apple,x, apple,y"])
    check("sv reg", ads.show_value(
        "reg", struct.pack("<QQ", 0x4000, 0x100)) ==
        ["reg[0] = 0x4000 +0x100"])
    seg = struct.pack("<QQQQ", 0x800, 0, 0x100000000, 0x4000 | (1 << 32))
    check("sv seg", ads.show_value("segment-ranges", seg)[0] ==
          "record 0: phys=0x800 iova_offset=0x0 "
          "remap=0x100000000 size=0x4000 flags=0x1")
    check("sv words", ads.show_value(
        "interrupts", struct.pack("<II", 5, 0)) == ["words 0x5 0x0"])
    check("sv blob", ads.show_value(
        "firmware", b"\x01" * 10)[0].startswith(
            "10 bytes: 01010101010101010101"))

    # scan output
    lines = []
    ads.scan(root, lines.append)
    joined = "\n".join(lines)
    check("scan chosen", "/chosen chip-id: words 0x8152" in joined
          and "/chosen board-id:" in joined)
    check("scan ane", "node /arm-io/ane0" in joined)
    check("scan props", "compatible" in joined and "reg" in joined)
    check("scan not-ane skipped", "uart" not in joined)

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
