#!/usr/bin/env python3
"""Self-test for tools/hwx_ports.py pure functions.

round_up tile rounding, register_class BAR-word classes, parse_hwx load-
command decoding (LC_SEGMENT sections, LC 0x40 names, kind-4 slot IOVAs,
kind-3 tensor descriptors) over a synthetic HWX, task_records BAR-ref and
unbarred-TileDMA decode over a synthetic ANEC task stream, _mil_dtypes
signature + inline declarations, and ambiguity's discriminator dict.
Host-run (stdlib only).
"""
import importlib.util
import struct
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("hwx_ports", REPO / "tools/hwx_ports.py")
hp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hp)

TILE = 0x4000
ANEC_HEADER = 0x1000


def lc_slots(iovas):
    size = 0x10 + 64 * 0x10
    b = bytearray(size)
    struct.pack_into("<2I", b, 0, 4, size)
    struct.pack_into("<I", b, 8, 4)
    slots = list(iovas) + [0] * (64 - len(iovas))
    for i, v in enumerate(slots):
        struct.pack_into("<Q", b, 0x10 + 0x10 * i, v)
    return bytes(b)


def lc_segment(segname, sections):
    size = 72 + 80 * len(sections)
    b = bytearray(size)
    struct.pack_into("<2I", b, 0, 0x19, size)
    b[8:8 + len(segname)] = segname.encode()
    struct.pack_into("<I", b, 64, len(sections))
    for i, (nm, ad, ln) in enumerate(sections):
        struct.pack_into("<16s16s2Q", b, 72 + 80 * i, nm.encode().ljust(16, b"\0"), b"", ad, ln)
    return bytes(b)


def lc_name(addr, name):
    size = max(0x18 + len(name) + 1, 0x20)
    b = bytearray(size)
    struct.pack_into("<2I", b, 0, 0x40, size)
    struct.pack_into("<Q", b, 0x10, addr)
    b[0x18:0x18 + len(name)] = name.encode()
    return bytes(b)


def lc_tensor(symbol, binding, ecode, shape, strides, surface, kind=3):
    size = 0x78 + 64
    b = bytearray(size)
    struct.pack_into("<2I", b, 0, 4, size)
    struct.pack_into("<I", b, 8, kind)
    struct.pack_into("<I", b, 0x14, binding)
    struct.pack_into("<I", b, 0x20, 0x78)
    struct.pack_into("<I", b, 0x24, ecode)
    struct.pack_into("<4I", b, 0x28, *shape)
    struct.pack_into("<4Q", b, 0x50, *strides)
    struct.pack_into("<Q", b, 0x70, surface)
    b[0x78:0x78 + len(symbol)] = symbol.encode()
    return bytes(b)


def hwx(*cmds):
    hdr = struct.pack("<5I", 0xBEEFFACE, 0, 5, 0, len(cmds)).ljust(32, b"\0")
    return hdr + b"".join(cmds)


def anec(stream):
    hdr = bytearray(ANEC_HEADER)
    struct.pack_into("<Q", hdr, 0x10, len(stream))
    return bytes(hdr) + bytes(stream)


def task_record(tw):
    # u16 at +2 carries the 32-bit word count (11 bits)
    body = bytearray(b"\0" * (4 * len(tw)))
    for i, w in enumerate(tw):
        struct.pack_into("<I", body, 4 * i, w)
    struct.pack_into("<H", body, 2, len(tw) & 0x7FF)
    pad = (-len(body)) % 16
    return bytes(body) + b"\0" * pad


def main():
    fails = []

    def check(name, got, want):
        if got != want:
            fails.append(f"{name}: got {got!r} want {want!r}")

    # round_up: 16 KiB tile ceiling
    check("round_up 0", hp.round_up(0), 0)
    check("round_up 1", hp.round_up(1), TILE)
    check("round_up exact", hp.round_up(TILE), TILE)
    check("round_up over", hp.round_up(TILE + 1), 2 * TILE)

    # register_class
    check("class kdma lo", hp.register_class(0x1900), "kdma")
    check("class kdma hi", hp.register_class(0x1A3C), "kdma")
    check("class kdma end", hp.register_class(0x1A40), None)
    check("class srcA", hp.register_class(0x1110), "srcA")
    check("class srcB", hp.register_class(0x1128), "srcB")
    check("class dst", hp.register_class(0x1508), "dst")
    check("class odd", hp.register_class(0x1114), None)

    # parse_hwx
    parsed = hp.parse_hwx(hwx(
        lc_segment("__TEXT", [("__text", 0x10000, 0x800), ("__const", 0x20000, 0x400)]),
        lc_name(0x30000, "in_tensor"),
        lc_name(0x40000, "out_tensor"),
        lc_slots([0x10000, 0x20000, 0, 0, 0x30000, 0x40000]),
        lc_tensor("in_tensor", 1, 5, [1, 375, 640, 1], [240000, 640, 1, 1], 480000),
        lc_tensor("out_tensor@output", 2, 5, [1, 375, 640, 1], [240000, 640, 1, 1], 480000),
    ))
    check("slots trimmed at first empty", parsed["slots"], [0x10000, 0x20000, 0, 0, 0x30000, 0x40000])
    check("sections by address", parsed["sections"], {
        0x10000: ("__TEXT", "__text", 0x800),
        0x20000: ("__TEXT", "__const", 0x400)})
    check("lc40 names", parsed["names"], {0x30000: "in_tensor", 0x40000: "out_tensor"})
    check("tensor input", parsed["tensors"]["in_tensor"]["binding"], 1)
    check("tensor output strips suffix", "out_tensor" in parsed["tensors"], True)
    check("tensor output flag", parsed["tensors"]["out_tensor"]["output_symbol"], True)
    check("tensor shape", parsed["tensors"]["in_tensor"]["shape"], [1, 375, 640, 1])
    check("tensor strides", parsed["tensors"]["in_tensor"]["strides"], [240000, 640, 1, 1])
    check("tensor surface", parsed["tensors"]["in_tensor"]["surface_bytes"], 480000)

    # slots run to 64 when no trailing zero appears
    parsed64 = hp.parse_hwx(hwx(lc_slots([0x10000 + i * 0x4000 for i in range(64)])))
    check("slots full 64", len(parsed64["slots"]), 64)

    # a non-H14 header and a slot-less command list refuse
    try:
        hp.parse_hwx(b"\0" * 64)
        fails.append("bad magic: no ValueError")
    except ValueError:
        pass
    try:
        hp.parse_hwx(hwx(lc_segment("__TEXT", [])))
        fails.append("no slots: no ValueError")
    except ValueError:
        pass

    # task_records: task 0 = one BAR ref; task 1 = one unbarred TileDMA write
    bar_hdr = 0x20000000 | (5 << 23) | (1 << 15) | (0x1908 >> 2)
    rec0 = task_record([11 << 16 | 0, 0, 0, 0, 0, 0, 0, 0, bar_hdr, 0x1234, 0xAB])
    dma_hdr = 0x1110 >> 2  # count 1, register 0x1110, dense, no BAR
    rec1 = task_record([10 << 16 | 0, 0, 0, 0, 0, 0, 0, 0, dma_hdr, 0xDEAD])
    recs = list(hp.task_records(anec(rec0 + rec1)))
    check("task count", len(recs), 2)
    check("task0 refs", recs[0][1], [(5, 0x1908, 0xAB << 32 | 0x1234)])
    check("task0 unbarred", recs[0][2], [])
    check("task1 unbarred srcA", recs[1][2], [0x1110])
    check("task1 refs", recs[1][1], [])

    # extended record (tw[7] & 3 == 3) starts the payload scan at index 9
    rec2 = task_record([11 << 16 | 0, 0, 0, 0, 0, 0, 0, 3, 0, dma_hdr, 0xBEEF])
    recs = list(hp.task_records(anec(rec2)))
    check("extended index unbarred", recs[0][2], [0x1110])

    # a zero-words record is skipped and the next task still parses
    recs = list(hp.task_records(anec(b"\0" * 16 + rec1)))
    check("gap record skipped", [t for t, _, _ in recs], [0])
    check("gap then parse", recs[0][2], [0x1110])

    # dense multi-word write covers base+4 words too
    dma_hdr2 = ((2 - 1) << 15) | (0x1110 >> 2)  # count 2 at register 0x1110
    rec3 = task_record([11 << 16 | 0, 0, 0, 0, 0, 0, 0, 0, dma_hdr2, 0x1, 0x2])
    recs = list(hp.task_records(anec(rec3)))
    check("dense pair unbarred", recs[0][2], [0x1110, 0x1114])

    # _mil_dtypes: signature and inline declarations
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "m.mil"
        p.write_text(
            "program(1.0)\n{\n    func main<ios16>(tensor<fp16, [2, 2]> x, "
            "tensor<fp16, [4]> b) {\n        fp16 y = add(x = x, y = b)[];\n"
            "        tensor<fp16, [8]> z = reshape(x = x)[];\n    }\n}\n")
        check("mil dtypes", hp._mil_dtypes(p), {"x": "fp16", "b": "fp16", "z": "fp16"})
        p.write_text("program(1.0) {}\n")
        try:
            hp._mil_dtypes(p)
            fails.append("mil no-main: no ValueError")
        except ValueError:
            pass

    # ambiguity dict
    group = [{"name": "a", "bar_slot": 4}, {"name": "b", "bar_slot": 5}]
    amb = hp.ambiguity("prog_x", "input", [1, 2], [2, 1], group)
    check("amb direction", amb["direction"], "input")
    check("amb ports", amb["ports"], ["a", "b"])
    check("amb slots", amb["bar_slots"], [4, 5])
    check("amb shape", amb["shape"], [1, 2])
    check("amb discriminator names swap", "run B swaps" in amb["discriminator"], True)
    amb_o = hp.ambiguity("prog_020", "output", [1], [1], group)
    check("amb output test", "golden inputs" in amb_o["discriminator"], True)
    check("amb resolved_by", "Prog20Map" in amb_o["resolved_by"], True)

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
