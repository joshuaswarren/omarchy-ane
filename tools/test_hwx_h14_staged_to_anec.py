#!/usr/bin/env python3
"""Self-test for tools/hwx_h14_staged_to_anec.py — HWX->ANEC
converter for staged H14 programs.

Synthetic HWX (TEXT text+const, FVMLIB allocations, kind-3 tensors,
kind-4 descriptor) -> convert() header/layout/channel plan checked
field by field; split_tasks' walk rules; every Refuse path.
Host-run (stdlib only).
"""
import importlib.util
import struct
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "h14c", REPO / "tools/hwx_h14_staged_to_anec.py")
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)

CH = h.CHANNEL_COUNT
LF = h.LAYOUT_FIELDS


def seg(name, sections):
    """LC_SEGMENT_64: (name, [(secname, addr, size, offset)])."""
    out = struct.pack("<2I16s4Q4I", 0x19, 72 + 80 * len(sections),
                      name.encode().ljust(16, b"\0"),
                      0, 0, 0, 0, 0, 0, len(sections), 0)
    for secname, addr, size, offset in sections:
        out += struct.pack("<16s16s2Q8I",
                           secname.encode().ljust(16, b"\0"),
                           name.encode().ljust(16, b"\0"),
                           addr, size, offset, 0, 0, 0, 0, 0, 0,
                           0)
    return out


def tensor(binding, shape, strides, total):
    buf = bytearray(0x78)
    struct.pack_into("<2I", buf, 0, 4, 0x78)   # cmd=4, size
    struct.pack_into("<I", buf, 8, 3)          # kind=3
    struct.pack_into("<I", buf, 0x14, binding)
    struct.pack_into("<I", buf, 0x24, 1)       # element_code
    struct.pack_into("<4I", buf, 0x28, *shape)
    struct.pack_into("<4Q", buf, 0x50, *strides)
    struct.pack_into("<Q", buf, 0x70, total)
    return bytes(buf)


def descriptor(task_count, iovas):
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


DATA_OFF = 0x2000


def hwx(text_stream, const, fvm, tensors, desc, bufrefs=(),
        subtype=5, magic=0xBEEFFACE):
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


# canonical fixture: 1 output (ch4), 1 input (ch5), 2 tasks
OUT_IOVA, IN_IOVA = 0x1000000000, 0x2000000000
STREAM = bytes(16) + task(10) + bytes(8) + task(10)
# task1 40B padded to 16 -> next at 16+48=64; task2 40B -> len 104
CONST = bytes(range(256)) * 4


def fixture():
    return hwx(
        STREAM, CONST,
        [(OUT_IOVA, 0x4000), (IN_IOVA, 0x8000)],
        [tensor(2, [1, 4, 2, 3], [0, 0x100, 0x20, 2], 0x4000),
         tensor(1, [1, 8, 4, 4], [0, 0x200, 0x40, 2], 0x8000)],
        descriptor(2, [OUT_IOVA, IN_IOVA]),
        [bufref(OUT_IOVA, "out"), bufref(IN_IOVA, "in")])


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

    # split_tasks directly
    check("split", h.split_tasks(STREAM) == [40, 40])
    refuses("split empty", lambda: h.split_tasks(b""), "empty")
    refuses("split align", lambda: h.split_tasks(b"\0" * 6),
            "word-aligned")
    refuses("split short", lambda: h.split_tasks(
        bytes(16) + task(5)), "< header")
    refuses("split beyond", lambda: h.split_tasks(
        bytes(16) + struct.pack("<I", 400 << 16) + b"\0" * 8),
        "beyond")
    refuses("split none", lambda: h.split_tasks(bytes(64)),
            "no tasks")

    # convert the fixture
    anec, info = h.convert(fixture())
    const_off = (len(STREAM) + 63) & ~63
    content = const_off + len(CONST)
    tiles = (content + 0x3FFF) // 0x4000
    check("anec size", len(anec) ==
          h.HEADER_BYTES + const_off + len(CONST))
    check("info tasks", info["task_count"] == 2 and
          info["task_sizes"] == [40, 40])
    check("info sizes", info["stream_bytes"] == len(STREAM) and
          info["constant_bytes"] == len(CONST) and
          info["content_bytes"] == content)
    check("info counts", info["input_count"] == 1 and
          info["output_count"] == 1)
    c4, c5 = info["channels"][4], info["channels"][5]
    check("ch4 role", c4["role"] == "output" and
          c4["iova"] == hex(OUT_IOVA) and c4["name"] == "out")
    check("ch5 role", c5["role"] == "input" and c5["name"] == "in")
    check("ch4 shape", c4["shape"] == [1, 4, 2, 3])

    # header fields
    check("hdr content", struct.unpack_from("<Q", anec, 0)[0] ==
          content)
    check("hdr first+ntasks", struct.unpack_from("<II", anec, 8) ==
          (40, 2))
    check("hdr lens", struct.unpack_from("<QQ", anec, 16) ==
          (len(STREAM), len(CONST)))
    check("hdr ninputs", struct.unpack_from("<II", anec, 32) ==
          (1, 1))
    tile_row = struct.unpack_from(f"<{CH}I", anec, 40)
    check("hdr tiles0", tile_row[0] == tiles)
    check("hdr tile4", tile_row[4] == 1)
    check("hdr tile5", tile_row[5] == 2)
    lay = struct.unpack_from(f"<{CH * LF}Q", anec, 40 + CH * 4)
    check("layout ch4", lay[4 * LF:4 * LF + 6] ==
          (1, 4, 2, 3, 0x100, 0x20))
    check("layout ch5", lay[5 * LF:5 * LF + 6] ==
          (1, 8, 4, 4, 0x200, 0x40))
    check("stream at hdr end",
          anec[h.HEADER_BYTES:h.HEADER_BYTES + len(STREAM)] ==
          STREAM)
    check("const at offset",
          anec[h.HEADER_BYTES + const_off:] == CONST)
    check("ambiguities", info["ambiguities"] == [])

    # shared allocation size -> ambiguity note
    anec2, info2 = h.convert(hwx(
        STREAM, CONST,
        [(OUT_IOVA, 0x4000), (IN_IOVA, 0x4000)],
        [tensor(2, [1, 4, 2, 3], [0, 0x100, 0x20, 2], 0x4000),
         tensor(1, [1, 4, 2, 3], [0, 0x100, 0x20, 2], 0x4000)],
        descriptor(2, [OUT_IOVA, IN_IOVA])))
    check("ambiguity noted", len(info2["ambiguities"]) == 1)

    # refusal paths
    refuses("magic", lambda: h.convert(fixture().replace(
        struct.pack("<I", 0xBEEFFACE), b"BAD!", 1)), "not an HWX")
    refuses("subtype", lambda: h.convert(hwx(
        STREAM, CONST, [], [], descriptor(0, []), subtype=7)),
        "not H14")
    refuses("no text", lambda: h.convert(hwx(
        b"", CONST, [], [], descriptor(0, []))), "prefix frame")
    refuses("task count", lambda: h.convert(hwx(
        STREAM, CONST,
        [(OUT_IOVA, 0x4000), (IN_IOVA, 0x8000)],
        [tensor(2, [1, 1, 1, 1], [0, 1, 1, 1], 0x4000),
         tensor(1, [1, 1, 1, 1], [0, 1, 1, 1], 0x8000)],
        descriptor(3, [OUT_IOVA, IN_IOVA]))), "tasks")
    refuses("no fvmlib", lambda: h.convert(hwx(
        STREAM, CONST, [(OUT_IOVA, 0x4000)],
        [tensor(2, [1, 1, 1, 1], [0, 1, 1, 1], 0x4000),
         tensor(1, [1, 1, 1, 1], [0, 1, 1, 1], 0x8000)],
        descriptor(2, [OUT_IOVA, IN_IOVA]))), "__FVMLIB")
    refuses("size mismatch", lambda: h.convert(hwx(
        STREAM, CONST,
        [(OUT_IOVA, 0x4000), (IN_IOVA, 0x9999)],
        [tensor(2, [1, 1, 1, 1], [0, 1, 1, 1], 0x4000),
         tensor(1, [1, 1, 1, 1], [0, 1, 1, 1], 0x8000)],
        descriptor(2, [OUT_IOVA, IN_IOVA]))), "no buffer")

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
