#!/usr/bin/env python3
"""Self-test for tools/hwx_h15_staged_to_anec.py — HWX->ANEC
converter for staged H15 programs.

Synthetic subtype-6 HWX bound by tensor symbol name: convert()'s
header/layout/channel plan, then every Refuse path (iovas present,
missing FVMLIB, duplicate addresses/names, symbol not found,
allocation mismatch, no outputs, bad name offset). Host-run.
"""
import hashlib
import importlib.util
import json
import struct
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "h15c", REPO / "tools/hwx_h15_staged_to_anec.py")
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)

CH = h.CHANNEL_COUNT
LF = h.LAYOUT_FIELDS
DATA_OFF = 0x2000


def seg(name, sections):
    out = struct.pack("<2I16s4Q4I", 0x19, 72 + 80 * len(sections),
                      name.encode().ljust(16, b"\0"),
                      0, 0, 0, 0, 0, 0, len(sections), 0)
    for secname, addr, size, offset in sections:
        out += struct.pack("<16s16s2Q8I",
                           secname.encode().ljust(16, b"\0"),
                           name.encode().ljust(16, b"\0"),
                           addr, size, offset, 0, 0, 0, 0, 0, 0, 0)
    return out


def tensor(binding, shape, strides, total, name):
    raw = name.encode() + b"\0"
    buf = bytearray(0x78 + len(raw))
    struct.pack_into("<2I", buf, 0, 4, len(buf))
    struct.pack_into("<I", buf, 8, 3)          # kind=3
    struct.pack_into("<I", buf, 0x14, binding)
    struct.pack_into("<I", buf, 0x20, 0x78)    # name offset
    struct.pack_into("<I", buf, 0x24, 1)       # element_code
    struct.pack_into("<4I", buf, 0x28, *shape)
    struct.pack_into("<4Q", buf, 0x50, *strides)
    struct.pack_into("<Q", buf, 0x70, total)
    buf[0x78:] = raw
    return bytes(buf)


def descriptor(task_count, iovas=()):
    buf = bytearray(0x840)
    struct.pack_into("<2I", buf, 0, 4, len(buf))
    struct.pack_into("<I", buf, 8, 4)          # kind=4
    for i, iova in enumerate(iovas):
        struct.pack_into("<Q", buf, 0x50 + i * 0x10, iova)
    struct.pack_into("<I", buf, 0x830, task_count)
    return bytes(buf)


def bufref(addr, name):
    buf = bytearray(0x20)
    struct.pack_into("<2I", buf, 0, 0x40, 0x20)
    struct.pack_into("<Q", buf, 0x10, addr)
    buf[0x18:0x18 + len(name)] = name.encode()
    return bytes(buf)


def task(words):
    body = bytearray(words * 4)
    struct.pack_into("<I", body, 0, words << 16)
    return bytes(body)


def hwx(text_stream, const, fvm, tensors, desc, bufrefs=(),
        subtype=6, magic=0xBEEFFACE):
    cmds = b"".join(bufrefs) + desc + b"".join(tensors)
    segs = seg("__TEXT", [("__text", 0, len(text_stream), DATA_OFF),
                          ("__const", 0, len(const), DATA_OFF +
                           len(text_stream))])
    if fvm:
        segs += seg("__FVMLIB", [(f"s{i}", a, s, 0)
                                 for i, (a, s) in enumerate(fvm)])
    cmds += segs
    blob = struct.pack("<8I", magic, 0, subtype, 0, 4,
                       len(cmds), 0, 0)
    pad = DATA_OFF - len(blob) - len(cmds)
    return blob + cmds + bytes(pad) + text_stream + const


OUT_IOVA, IN_IOVA = 0x1000000000, 0x2000000000
STREAM = bytes(16) + task(10) + bytes(8) + task(10)
CONST = bytes(range(256)) * 4


def fixture():
    return hwx(
        STREAM, CONST,
        [(OUT_IOVA, 0x4000), (IN_IOVA, 0x8000)],
        [tensor(2, [1, 4, 2, 3], [0, 0x100, 0x20, 2], 0x4000, "y"),
         tensor(1, [1, 8, 4, 4], [0, 0x200, 0x40, 2], 0x8000, "a")],
        descriptor(2),
        [bufref(OUT_IOVA, "y"), bufref(IN_IOVA, "a")])


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    def refuses(name, fn, needle=None):
        try:
            fn()
        except h.Refuse as e:
            if needle is None or needle in str(e):
                return
            print(f"{name}: wrong refusal: {e}", file=sys.stderr)
        except Exception as e:
            print(f"{name}: {e!r}", file=sys.stderr)
        else:
            print(f"{name}: converted", file=sys.stderr)
        fails.append(name)

    # tensor_symbols directly
    check("symbols", h.tensor_symbols(fixture()) == ["y", "a"])
    check("symbol at-suffix", h.tensor_symbols(hwx(
        STREAM, CONST, [], [tensor(2, [1] * 4, [0] * 4, 8,
                                   "y@output")], descriptor(0))) ==
        ["y"])
    refuses("bad nameoff", lambda: h.tensor_symbols(
        fixture().replace(
            struct.pack("<I", 0x78), struct.pack("<I", 0x10), 1)),
        "outside the command")

    # convert the fixture
    anec, info = h.convert(fixture())
    const_off = (len(STREAM) + 63) & ~63
    content = const_off + len(CONST)
    tiles = (content + 0x3FFF) // 0x4000
    check("anec size", len(anec) ==
          0x1000 + const_off + len(CONST))
    check("info tasks", info["task_count"] == 2 and
          info["first_task_bytes"] == 40)
    check("info counts", info["input_count"] == 1 and
          info["output_count"] == 1)
    check("h15 ambiguity", "structural only" in
          info["ambiguities"][0])
    c4, c5 = info["channels"][4], info["channels"][5]
    check("ch4", c4["role"] == "output" and c4["name"] == "y" and
          c4["iova"] == hex(OUT_IOVA))
    check("ch5", c5["role"] == "input" and c5["name"] == "a" and
          c5["iova"] == hex(IN_IOVA))
    check("hdr content", struct.unpack_from("<Q", anec, 0)[0] ==
          content)
    check("hdr tiles", struct.unpack_from(f"<{CH}I", anec, 40)[0]
          == tiles)
    lay = struct.unpack_from(f"<{CH * LF}Q", anec, 40 + CH * 4)
    check("layout ch4", lay[4 * LF:4 * LF + 6] ==
          (1, 4, 2, 3, 0x100, 0x20))
    check("const", anec[0x1000 + const_off:] == CONST)

    # name binding beats size: two same-size buffers still bind right
    anec2, info2 = h.convert(hwx(
        STREAM, CONST,
        [(OUT_IOVA, 0x4000), (IN_IOVA, 0x4000)],
        [tensor(2, [1, 1, 1, 1], [0, 1, 1, 1], 0x4000, "y"),
         tensor(1, [1, 1, 1, 1], [0, 1, 1, 1], 0x4000, "a")],
        descriptor(2),
        # swap order: input buffer listed first, output second
        [bufref(IN_IOVA, "a"), bufref(OUT_IOVA, "y")]))
    check("name bind", info2["channels"][4]["name"] == "y" and
          info2["channels"][5]["name"] == "a")

    # Q-87: golden-file channel checks over the staged H15 fixtures.
    # add and mul allocate a, b and y at the same size, so an address or
    # size match misbinds every channel; matvec allocates a at 0x8000 and
    # b, y at 0x2000 each: a sorted-address size match binds the output
    # channel to 'b' and the second input to 'y'. The digest field pins
    # each golden to its binary.
    GOLD = REPO / "fixtures/h15-hwx"
    for fam in ("add", "mul", "matvec"):
        d = GOLD / fam
        if not (d / "model.hwx").exists():
            continue
        golden = json.loads((d / "golden-channels.json").read_text())
        hwxb = (d / "model.hwx").read_bytes()
        check(f"golden {fam} sha",
              hashlib.sha256(hwxb).hexdigest()[:12] ==
              golden["model_hwx_sha256_12"])
        _, ginfo = h.convert(hwxb)
        for field in ("input_count", "task_count", "stream_bytes",
                      "constant_bytes", "content_bytes"):
            check(f"golden {fam} {field}", ginfo[field] == golden[field])
        check(f"golden {fam} channels",
              {str(ch): rec for ch, rec in ginfo["channels"].items()} ==
              golden["channels"])

    # refusal paths
    refuses("iovas", lambda: h.convert(hwx(
        STREAM, CONST, [(OUT_IOVA, 0x4000), (IN_IOVA, 0x8000)],
        [tensor(2, [1, 1, 1, 1], [0, 1, 1, 1], 0x4000, "y"),
         tensor(1, [1, 1, 1, 1], [0, 1, 1, 1], 0x8000, "a")],
        descriptor(2, [OUT_IOVA, IN_IOVA]),
        [bufref(OUT_IOVA, "y"), bufref(IN_IOVA, "a")])),
        "IOVA array")
    refuses("no fvmlib", lambda: h.convert(hwx(
        STREAM, CONST, [(OUT_IOVA, 0x4000)],
        [tensor(2, [1, 1, 1, 1], [0, 1, 1, 1], 0x4000, "y"),
         tensor(1, [1, 1, 1, 1], [0, 1, 1, 1], 0x8000, "a")],
        descriptor(2),
        [bufref(OUT_IOVA, "y"), bufref(IN_IOVA, "a")])),
        "no __FVMLIB")
    refuses("dup name", lambda: h.convert(hwx(
        STREAM, CONST,
        [(OUT_IOVA, 0x4000), (IN_IOVA, 0x8000)],
        [tensor(2, [1, 1, 1, 1], [0, 1, 1, 1], 0x4000, "y"),
         tensor(1, [1, 1, 1, 1], [0, 1, 1, 1], 0x8000, "a")],
        descriptor(2),
        [bufref(OUT_IOVA, "y"), bufref(IN_IOVA, "y")])),
        "duplicate LC 0x40")
    refuses("no symbol", lambda: h.convert(hwx(
        STREAM, CONST,
        [(OUT_IOVA, 0x4000), (IN_IOVA, 0x8000)],
        [tensor(2, [1, 1, 1, 1], [0, 1, 1, 1], 0x4000, "y"),
         tensor(1, [1, 1, 1, 1], [0, 1, 1, 1], 0x8000, "b")],
        descriptor(2),
        [bufref(OUT_IOVA, "y"), bufref(IN_IOVA, "a")])),
        "no buffer named b")
    refuses("alloc mismatch", lambda: h.convert(hwx(
        STREAM, CONST,
        [(OUT_IOVA, 0x4000), (IN_IOVA, 0x4000)],
        [tensor(2, [1, 1, 1, 1], [0, 1, 1, 1], 0x4000, "y"),
         tensor(1, [1, 1, 1, 1], [0, 1, 1, 1], 0x8000, "a")],
        descriptor(2),
        [bufref(OUT_IOVA, "y"), bufref(IN_IOVA, "a")])),
        "allocates")
    refuses("no outputs", lambda: h.convert(hwx(
        STREAM, CONST, [(IN_IOVA, 0x8000)],
        [tensor(1, [1, 1, 1, 1], [0, 1, 1, 1], 0x8000, "a")],
        descriptor(2), [bufref(IN_IOVA, "a")])),
        "no output tensors")
    refuses("bad subtype", lambda: h.convert(fixture().replace(
        struct.pack("<I", 6), struct.pack("<I", 5), 1)),
        "not H15")

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
