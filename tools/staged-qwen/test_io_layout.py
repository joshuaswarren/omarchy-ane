#!/usr/bin/env python3
"""Self-test for tools/staged-qwen/io_layout.py pure functions.

anec_geometry layout constraints, walk_tasks selector/BAR walking over a
synthetic task stream, libane_bind's derived role lists, read_anec_header
+ header_bytes round-trip, and parse_hwx over a synthetic HWX (LC_SEGMENT
sections, LC_THREAD channel table, LC_SYMTAB names/stabs). Host-run
(stdlib only).
"""
import importlib.util
import struct
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "io_layout", REPO / "tools/staged-qwen/io_layout.py")
il = importlib.util.module_from_spec(spec)
spec.loader.exec_module(il)

ANEC_HDR = il.ANEC_HEADER
HDR_SIZE = il.ANEC_HEADER_SIZE
DMA_DISABLED = il.DMA_DISABLED


def task_stream(tasks):
    """tasks: list of dicts {words: int, sel: int, ext: bool, regs: [(base, val)], next_off, next_words}."""
    buf = bytearray()
    for i, t in enumerate(tasks):
        w = [0] * t["words"]
        w[8] = t.get("sel", 0)
        w[9] = 3 if t.get("ext") else 0
        idx = 10 + (1 if t.get("ext") else 0)
        for base, val in t["regs"]:
            # emit a single-word dense record (n=1): head = base | ((1-1)<<26)
            w[idx] = base
            w[idx + 1] = val
            idx += 2
        assert idx <= t["words"], "records overflow the task"
        if i + 1 < len(tasks):
            w[1] = ((tasks[i + 1]["words"] - 1) & 0x1FF) << 16
            w[7] = len(buf) + t["words"] * 4
        for j, word in enumerate(w):
            buf += struct.pack("<I", word)
        buf += b"\0" * (((len(buf) + 15) & ~15) - len(buf))
    return bytes(buf)


def anec_file(tiles=None, nchw=None, tsk=b"", src=0, dst=0, td_size=0, td_count=0):
    tiles = list(tiles) if tiles else [0] * 32
    nchw = nchw or [[0] * 6 for _ in range(32)]
    flat = [x for row in nchw for x in row]
    raw = struct.pack(ANEC_HDR, 0, td_size, td_count, len(tsk), 0, src, dst,
                      *tiles, *flat)
    return raw.ljust(HDR_SIZE, b"\0") + bytes(tsk)


def hwx_file(sections, bars, syms, strtab, text, with_bars=True, with_symtab=True):
    """sections: [(seg, sect, addr, size)] — file offsets assigned;
    bars: [u64]; syms: [(strx, ntype, value)]; strtab/text: bytes."""
    cmds = []
    segs = {}
    for seg, sect, addr, size in sections:
        segs.setdefault(seg, []).append((sect, addr, size))
    for seg, items in segs.items():
        size = 72 + 80 * len(items)
        b = bytearray(size)
        struct.pack_into("<II", b, 0, 0x19, size)
        b[8:8 + len(seg)] = seg.encode()
        struct.pack_into("<I", b, 64, len(items))
        for i, (sect, addr, ssize) in enumerate(items):
            so = 72 + 80 * i
            b[so:so + len(sect)] = sect.encode()
            struct.pack_into("<QQI", b, so + 32, addr, ssize, 0)
        cmds.append(bytes(b))
    size = 16 + 8 * len(bars)
    b = bytearray(size)
    struct.pack_into("<II", b, 0, 0x4, size)
    struct.pack_into("<II", b, 8, 1, 2 * len(bars))
    for i, v in enumerate(bars):
        struct.pack_into("<Q", b, 16 + 8 * i, v)
    if with_bars:
        cmds.append(bytes(b))
    symoff = nsyms = stroff = strsize = 0
    b = bytearray(24)
    struct.pack_into("<II", b, 0, 0x2, 24)
    if with_symtab:
        cmds.append(bytes(b))
    sizeofcmds = sum(len(c) for c in cmds)
    symoff = 32 + sizeofcmds
    stroff = symoff + 16 * len(syms)
    textoff = stroff + len(strtab)
    struct.pack_into("<IIII", b, 8, symoff, len(syms), stroff, len(strtab))
    cmds[-1] = bytes(b)
    # patch __text foff into its section record
    out = bytearray(32)
    struct.pack_into("<IiiIIIII", out, 0, 0xBEEFFACE, 0, 0, 0, len(cmds), sizeofcmds, 0, 0)
    body = bytearray(b"".join(cmds))
    # text section's foff lives inside its LC_SEGMENT record — caller gave size;
    # find it and patch: we re-pack the section entry carrying foff=textoff
    # (sections were packed with foff=0 above; locate __TEXT,__text entry)
    off = 0
    for _ in range(len(cmds)):
        cmd, size = struct.unpack_from("<II", body, off)
        if cmd == 0x19 and body[off + 8:off + 14] == b"__TEXT":
            nsects = struct.unpack_from("<I", body, off + 64)[0]
            for s in range(nsects):
                so = off + 72 + 80 * s
                if body[so:so + 7] == b"__text\0":
                    struct.pack_into("<I", body, so + 48, textoff)
        off += size
    out += body
    out += b"".join(struct.pack("<IBBHQ", *s) for s in syms)
    out += strtab
    out += text
    return bytes(out)


def main():
    fails = []

    def check(name, got, want):
        if got != want:
            fails.append(f"{name}: got {got!r} want {want!r}")

    def raise_(name, fn, *subs):
        try:
            fn()
        except ValueError as e:
            if any(s not in str(e) for s in subs):
                fails.append(f"{name}: {e!r} lacks {subs}")
            return
        fails.append(f"{name}: no ValueError")

    # anec_geometry: nchw expressible -> [n, c, h, w, sc, sh]
    good = {"name": "x", "dims": "nchw", "shape": [1, 8, 4, 64],
            "strides": [8 * 4 * 64 * 2, 4 * 64 * 2, 64 * 2, 2], "element_size": 2}
    check("geom", il.anec_geometry(good), [1, 8, 4, 64, 4 * 64 * 2, 64 * 2])
    batched = dict(good, shape=[2, 8, 4, 64], strides=[8 * 512, 512, 128, 2])
    check("geom batched", il.anec_geometry(batched), [2, 8, 4, 64, 512, 128])
    raise_("geom dims", lambda: il.anec_geometry(dict(good, dims="nc")), "not expressible")
    raise_("geom elem", lambda: il.anec_geometry(dict(good, element_size=4)), "not expressible")
    raise_("geom sh<w*sw", lambda: il.anec_geometry(
        dict(good, strides=[4096, 512, 100, 2])), "not expressible")
    raise_("geom sc%sh", lambda: il.anec_geometry(
        dict(good, strides=[4096, 500, 128, 2])), "not expressible")
    raise_("geom planes<h", lambda: il.anec_geometry(
        dict(good, strides=[4096, 256, 128, 2])), "not expressible")
    raise_("geom sn!=c*sc", lambda: il.anec_geometry(
        dict(good, shape=[2, 8, 4, 64], strides=[999, 512, 128, 2])), "not expressible")

    # walk_tasks: selector channels + DMA liveness
    sel = 4 | (5 << 6) | (6 << 12)
    st = task_stream([{"words": 16, "sel": sel,
                       "regs": [(0x13800, 0x1234), (0x13804, 0x5678), (0x17800, 0x9ABC)]}])
    out = il.walk_tasks(st, 16 * 4, 1)
    check("one task", len(out), 1)
    check("task off/size", out[0][:2], (0, 64))
    check("slots live", out[0][2], {0: (4, True), 1: (5, True), 2: (6, True)})

    # DMA_DISABLED register value -> live False
    st = task_stream([{"words": 16, "sel": sel,
                       "regs": [(0x13800, DMA_DISABLED), (0x13804, 0x1), (0x17800, 0x1)]}])
    out = il.walk_tasks(st, 64, 1)
    check("disabled src slot", out[0][2][0], (4, False))

    # missing register reads as disabled
    st = task_stream([{"words": 16, "sel": sel, "regs": [(0x17800, 0x1)]}])
    out = il.walk_tasks(st, 64, 1)
    check("absent regs disabled", out[0][2], {0: (4, False), 1: (5, False), 2: (6, True)})

    # extended task (word9 & 3 == 3) starts records at index 11
    st = task_stream([{"words": 17, "sel": sel, "ext": True,
                       "regs": [(0x13800, 0xABCD)]}])
    out = il.walk_tasks(st, 17 * 4, 1)
    check("ext task live", out[0][2][0], (4, True))

    # two tasks chained by w[1] size / w[7] offset
    st = task_stream([
        {"words": 16, "sel": sel, "regs": [(0x13800, 0x1)]},
        {"words": 16, "sel": 7 | (8 << 6) | (9 << 12), "regs": [(0x13800, 0x2)]}])
    out = il.walk_tasks(st, 64, 2)
    check("two tasks", len(out), 2)
    check("task1 slots", out[1][2], {0: (7, True), 1: (8, False), 2: (9, False)})

    # libane_bind: live dst/src channels split by selector role
    st = task_stream([{"words": 16, "sel": sel,
                       "regs": [(0x13800, 0x1), (0x13804, 0x1), (0x17800, 0x1)]}])
    out_bind = il.walk_tasks(st, 64, 1)
    tiles = [0] * 32
    for c in (4, 5, 6):
        tiles[c] = 8
    hdr = {"tiles": tiles, "src_count": 2, "dst_count": 1}
    bind = il.libane_bind(hdr, out_bind)
    check("bind split", bind, {"src": [4, 5], "dst": [6]})

    # unmet counts -> None
    check("bind short", il.libane_bind(
        dict(hdr, dst_count=2), out_bind), None)

    # unfilled roles draw from remaining nonzero tiles
    tiles2 = list(tiles)
    tiles2[7] = 4
    st = task_stream([{"words": 16, "sel": sel, "regs": [(0x17800, 0x1)]}])
    out2 = il.walk_tasks(st, 64, 1)
    bind2 = il.libane_bind({"tiles": tiles2, "src_count": 1, "dst_count": 1}, out2)
    check("bind fill", bind2, {"src": [4], "dst": [6]})

    # read_anec_header + header_bytes round-trip
    tiles = [1] * 32
    nchw = [[1, 2, 3, 4, 5, 6] for _ in range(32)]
    data = anec_file(tiles=tiles, nchw=nchw, tsk=b"\xAA" * 32, src=2, dst=1)
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "a.anec"
        p.write_bytes(data)
        hdr, raw, stream = il.read_anec_header(p)
    check("hdr counts", (hdr["src_count"], hdr["dst_count"]), (2, 1))
    check("hdr tiles", hdr["tiles"], tiles)
    check("hdr nchw", hdr["nchw"], nchw)
    check("hdr stream", stream, b"\xAA" * 32)
    check("header round-trip", il.header_bytes(hdr), raw)

    # parse_hwx: synthetic HWX with a __text stream, two FVMLIB surfaces,
    # channel table, symtab names + stabs
    def stab(shape, strides, dims, elem="5"):
        body = "".join(f"ar1;0;{s};9=s{st}{d}:" for s, st, d in zip(shape, strides, dims))
        return body + elem

    strtab_names = {}
    strtab = b"\0"
    def intern(s):
        nonlocal strtab
        off = len(strtab)
        strtab += s.encode() + b"\0"
        return off

    str_in = intern("in0")
    str_in_stab = intern("in0:" + stab([1, 8, 4, 64], [4096, 512, 128, 2], "nchw"))
    str_out = intern("out0")
    str_out_stab = intern("out0:" + stab([1, 1], [2, 2], "nc"))
    text_bytes = b"\x00" * 16
    syms = [
        (str_in, 0xF, 0, 0, 0x30000),
        (str_in_stab, 0x20, 0, 0, 0),
        (str_out, 0xF, 0, 0, 0x40000),
        (str_out_stab, 0x20, 0, 0, 0),
    ]
    sections = [
        ("__TEXT", "__text", 0x10000, len(text_bytes)),
        ("__FVMLIB", "__const", 0x30000, 8192),
        ("__FVMLIB", "__data", 0x40000, 4096),
    ]
    bars = [0x10000, 0x20000, 0, 0, 0x30000, 0x40000] + [0] * 26
    blob = hwx_file(sections, bars, syms, strtab, text_bytes)
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "p.hwx"
        p.write_bytes(blob)
        surfaces, stream = il.parse_hwx(p)
    check("stream", stream, text_bytes)
    check("two surfaces", len(surfaces), 2)
    by_name = {s["name"]: s for s in surfaces}
    check("in role", by_name["in0"]["role"], "in")
    check("out role", by_name["out0"]["role"], "out")
    check("in channel", by_name["in0"]["apple_channel"], 4)
    check("in dtype", by_name["in0"]["dtype"], "float16")
    check("in dims", by_name["in0"]["dims"], "nchw")
    check("in shape", by_name["in0"]["shape"], [1, 8, 4, 64])
    check("in strides", by_name["in0"]["strides"], [4096, 512, 128, 2])
    check("in section bytes", by_name["in0"]["section_bytes"], 8192)
    check("out shape", by_name["out0"]["shape"], [1, 1])

    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "bad.hwx"
        p.write_bytes(b"\0" * 64)
        raise_("hwx magic", lambda: il.parse_hwx(p), "not an ANE HWX")

        # omit the LC_SYMTAB command -> the missing-parts refusal
        p.write_bytes(hwx_file(sections, bars, syms, strtab, text_bytes,
                               with_symtab=False))
        raise_("hwx no symtab", lambda: il.parse_hwx(p), "missing")

        # omit the LC_THREAD channel table -> same refusal
        p.write_bytes(hwx_file(sections, bars, syms, strtab, text_bytes,
                               with_bars=False))
        raise_("hwx no bars", lambda: il.parse_hwx(p), "missing")

        # surface without a name symbol -> KeyError-free path? names[addr] raises KeyError
        try:
            syms2 = [(str_in, 0xF, 0, 0, 0x30000),
                     (str_in_stab, 0x20, 0, 0, 0)]
            p.write_bytes(hwx_file(sections, bars, syms2, strtab, text_bytes))
            il.parse_hwx(p)
            fails.append("hwx unnamed surface: no exception")
        except KeyError:
            pass

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
