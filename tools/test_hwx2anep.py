#!/usr/bin/env python3
"""Self-test for tools/hwx2anep.py: HWX -> ANEP program file.

Builds a synthetic H18/H17 HWX (LC_SEGMENT_64 map, LC 0x40 buffer references)
plus a manifest and checks the ANEP the tool emits: header fields, the
section-2 layout (const window first, weights behind), section-3 task
stream, io records in loader order, zero-filled buffer data sizes, and
every refusal (bad magic or subtype, short const, ref without a manifest
entry or a surface, size or address-ladder mismatch, bad direction name).
"""
import json
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TOOL = REPO / "tools/hwx2anep.py"

MAGIC, SUBTYPE_H18 = 0xBEEFFACE, 10
TEXT_OFF, CONST_OFF, IN_OFF, OUT_OFF, KERN_OFF = 0x1000, 0x2000, 0x4000, 0x8000, 0xA000


def segment(segname, sections):
    # one LC_SEGMENT_64 per segment name: the parser keys sections by the
    # command-level segment field, not the per-record segname
    body = bytearray(72 + 80 * len(sections))
    struct.pack_into("<2I16s4Q4I", body, 0, 0x19, len(body),
                     segname.encode(), 0, 0, 0, 0, 0, 0, len(sections), 0)
    for i, (seg, sec, addr, size, off) in enumerate(sections):
        struct.pack_into("<16s16s2Q8I", body, 72 + i * 80,
                         sec.encode(), seg.encode(), addr, size, off,
                         0, 0, 0, 0, 0, 0, 0)
    return bytes(body)


def ref(address, name):
    return struct.pack("<2I", 0x40, 0x20) + bytes(8) + struct.pack("<Q", address) + name.encode().ljust(8, b"\0")


def hwx(subtype=SUBTYPE_H18, sections=None, refs=(), payloads=None):
    sections = sections or []
    groups = []
    for seg, sec, addr, size, off in sections:
        if groups and groups[-1][0] == seg:
            groups[-1][1].append((seg, sec, addr, size, off))
        else:
            groups.append((seg, [(seg, sec, addr, size, off)]))
    cmds = [segment(name, group) for name, group in groups] + [ref(a, n) for a, n in refs]
    blob = b"".join(cmds)
    head = struct.pack("<8I", MAGIC, 0, subtype, 0, len(cmds), len(blob), 0, 0)
    data = bytearray(32 + len(blob))
    data[:32] = head
    data[32:] = blob
    for off, content in (payloads or {}).items():
        data += bytes(off - len(data)) + content
    return bytes(data)


def base_sections(const_size=0x4000, buffers=((IN_OFF, 0x4000), (OUT_OFF, 0x8000)), kern=False):
    sections = [("__TEXT", "__text", 0x40000000, 0x100, TEXT_OFF),
                ("__TEXT", "__const", 0x40001000, const_size, CONST_OFF)]
    for i, (addr, size) in enumerate(buffers):
        sections.append(("__FVMLIB", f"__buf{i}", addr, size, {IN_OFF: IN_OFF, OUT_OFF: OUT_OFF}.get(addr, addr)))
    if kern:
        sections.append(("__KERN_0", "__kern_0", 0x50000000, 0x80, KERN_OFF))
    return sections


def stage(tmp, sections=None, refs=None, manifest=None, subtype=SUBTYPE_H18, payloads=None):
    sections = base_sections() if sections is None else sections
    refs = [(0x4000, "input0"), (0x8000, "output0")] if refs is None else refs
    payloads = payloads or {TEXT_OFF: b"TASKSTREAM".ljust(0x100, b"\x11"),
                            CONST_OFF: b"CONST".ljust(0x4000, b"\x22")}
    manifest = manifest or {"inputs": [{"index": 1, "allocationBytes": 0x4000, "name": "input0"}],
                            "outputs": [{"index": 4, "allocationBytes": 0x8000, "name": "output0"}]}
    hp, mp = Path(tmp) / "p.hwx", Path(tmp) / "m.json"
    hp.write_bytes(hwx(subtype, sections, refs, payloads))
    mp.write_text(json.dumps(manifest))
    return hp, mp


def run(hp, mp, extra=()):
    return subprocess.run([sys.executable, str(TOOL), "--hwx", str(hp),
                           "--manifest", str(mp), *extra], capture_output=True, text=True)


def parse_anep(data):
    magic, version, nsec, nio = struct.unpack_from("<4I", data, 0)
    secs = [struct.unpack_from("<2I3Q", data, 0x20 + i * 0x20) for i in range(nsec)]
    ios = [struct.unpack_from("<2I4Q", data, 0x20 + nsec * 0x20 + i * 0x20) for i in range(nio)]
    return magic, version, secs, ios


def main():
    fails = []

    def check(name, got, want):
        if got != want:
            fails.append(f"{name}: wanted {want}, got {got}")
            return
        print(f"ok   {name}")

    with tempfile.TemporaryDirectory() as tmp:
        hp, mp = stage(tmp)
        out = Path(tmp) / "p.bin"
        result = run(hp, mp, ("-o", str(out)))
        check("build rc", result.returncode, 0)
        data = out.read_bytes()
        magic, version, secs, ios = parse_anep(data)
        sec = {s[0]: s for s in secs}
        check("magic", magic, 0x50454E41)
        check("version", version, 1)
        check("nsec ids", [s[0] for s in secs], [1, 2, 3, 4, 5, 7])
        check("sec2 size", sec[2][2], 0x4000)
        check("sec3 size", sec[3][2], 0x1000 + 0x4000)
        check("sec3 const", data[sec[3][3] + 0x1000:sec[3][3] + 0x5000],
              data[sec[2][3]:sec[2][3] + 0x4000])
        check("sec offsets aligned", all(s[3] % 16 == 0 for s in secs), True)
        check("sec2 payload", data[sec[2][3]:sec[2][3] + 5], b"CONST")
        check("sec3 payload", data[sec[3][3]:sec[3][3] + 10], b"TASKSTREAM")
        check("io recs", [(i[0], i[1], i[2]) for i in ios], [(1, 0, 0x4000), (4, 1, 0x8000)])
        check("io data sizes zero", all(i[4] == 0 for i in ios), True)

        # Direct-capture naming: refs keep the MIL tensor names and the
        # manifest resolves the direction (the h18-elu fixture's shape).
        hp, mp = stage(
            tmp,
            refs=[(IN_OFF, "a"), (OUT_OFF, "y")],
            manifest={"inputs": [{"index": 1, "allocationBytes": 0x4000, "name": "a"}],
                      "outputs": [{"index": 4, "allocationBytes": 0x8000, "name": "y"}]})
        out = Path(tmp) / "p3.bin"
        result = run(hp, mp, ("-o", str(out)))
        check("mil-name refs rc", result.returncode, 0)
        magic, version, secs, ios = parse_anep(out.read_bytes())
        check("mil-name io recs",
              [(i[0], i[1], i[2]) for i in ios],
              [(1, 0, 0x4000), (4, 1, 0x8000)])

        # with a __KERN_0 section, section 2 carries the weights behind the const
        sections = base_sections(kern=True)
        payloads = {TEXT_OFF: b"TASKSTREAM".ljust(0x100, b"\x11"),
                    CONST_OFF: b"CONST".ljust(0x4000, b"\x22"),
                    KERN_OFF: b"WEIGHTS".ljust(0x80, b"\x33")}
        hp, mp = stage(tmp, sections=sections, payloads=payloads)
        out = Path(tmp) / "p2.bin"
        result = run(hp, mp, ("-o", str(out)))
        check("kern rc", result.returncode, 0)
        magic, version, secs, ios = parse_anep(out.read_bytes())
        sec = {s[0]: s for s in secs}
        check("sec2 with kern", sec[2][2], 0x4000 + 0x80)
        check("kern payload", out.read_bytes()[sec[2][3] + 0x4000:sec[2][3] + 0x4007], b"WEIGHTS")

        # --print-plan writes nothing and lists the buffers
        result = run(hp, mp, ("--print-plan",))
        check("plan rc", result.returncode, 0)
        check("plan buffers", "buffer id=4 dir=1 size=32768 addr=0x8000 name=output0" in result.stdout, True)
        check("plan kern", "prog_kern_slot=1" in result.stdout, True)

        # refusals
        bad = Path(tmp) / "bad.hwx"
        bad.write_bytes(hwx(subtype=5))
        check("subtype rc", run(bad, mp, ("-o", str(Path(tmp) / "x.bin"))).returncode, 1)
        check("subtype reason", "not H17/H18/H18G" in run(bad, mp, ("-o", str(Path(tmp) / "x.bin"))).stderr, True)

        bad.write_bytes(b"\x00" * 64)
        result = run(bad, mp, ("-o", str(Path(tmp) / "x.bin")))
        check("magic rc", result.returncode, 1)
        check("magic reason", "invalid HWX magic" in result.stderr, True)

        hp, mp = stage(tmp, sections=base_sections(const_size=0x100),
                       payloads={TEXT_OFF: b"T".ljust(0x100, b"\x11"),
                                 CONST_OFF: b"C".ljust(0x100, b"\x22")})
        result = run(hp, mp, ("-o", str(Path(tmp) / "x.bin")))
        check("short const rc", result.returncode, 1)
        check("short const reason", "the loader's const window is" in result.stderr, True)

        # a ref that has no manifest entry (two inputs, one manifest input)
        hp, mp = stage(tmp, refs=[(0x4000, "input0"), (0x8000, "input1")],
                       manifest={"inputs": [{"index": 1, "allocationBytes": 0x4000, "name": "input0"}],
                                 "outputs": [{"index": 4, "allocationBytes": 0x8000, "name": "output0"}]})
        result = run(hp, mp, ("-o", str(Path(tmp) / "x.bin")))
        check("ref count rc", result.returncode, 1)
        check("ref count reason", "'input1' has no manifest entry" in result.stderr, True)

        # surface size disagrees with the manifest
        hp, mp = stage(tmp, manifest={"inputs": [{"index": 1, "allocationBytes": 0x4000, "name": "input0"}],
                                      "outputs": [{"index": 4, "allocationBytes": 0x4000, "name": "output0"}]})
        result = run(hp, mp, ("-o", str(Path(tmp) / "x.bin")))
        check("size mismatch rc", result.returncode, 1)
        check("size mismatch reason", "the manifest says" in result.stderr, True)

        # a ref at an address with no __FVMLIB surface
        hp, mp = stage(tmp, refs=[(0x4000, "input0"), (0x9000, "output0")])
        result = run(hp, mp, ("-o", str(Path(tmp) / "x.bin")))
        check("no surface rc", result.returncode, 1)
        check("no surface reason", "has no __FVMLIB surface" in result.stderr, True)

        # a ref whose name names no direction
        hp, mp = stage(tmp, refs=[(0x4000, "input0"), (0x8000, "temp0")])
        result = run(hp, mp, ("-o", str(Path(tmp) / "x.bin")))
        check("no direction rc", result.returncode, 1)
        check("no direction reason", "names no direction" in result.stderr, True)

        # a second buffer off the address ladder
        sections = base_sections(buffers=((IN_OFF, 0x4000), (0x9000, 0x8000)))
        sections = [(s, n, a, z, 0x9000 if a == 0x9000 else o) for s, n, a, z, o in sections]
        hp, mp = stage(tmp, sections=sections, refs=[(0x4000, "input0"), (0x9000, "output0")])
        result = run(hp, mp, ("-o", str(Path(tmp) / "x.bin")))
        check("ladder rc", result.returncode, 1)
        check("ladder reason", "does not follow" in result.stderr, True)

        # H17 (subtype 9): compact __FVMLIB surfaces carry the manifest's
        # logicalBytes while the loader maps the 16 KiB-floored
        # allocationBytes (mil-hwxc --target H17 emits both).
        h17_sections = [("__TEXT", "__text", 0x30008000, 0x100, TEXT_OFF),
                        ("__TEXT", "__const", 0x30008280, 0x4000, CONST_OFF),
                        ("__FVMLIB", "__data", 0x30000000, 0x200, OUT_OFF),
                        ("__FVMLIB", "__const", 0x30004000, 0x200, IN_OFF),
                        ("__KERN_0", "__kern_0", 0x30010000, 0x80, KERN_OFF)]
        payloads = {TEXT_OFF: b"TASKSTREAM".ljust(0x100, b"\x11"),
                    CONST_OFF: b"CONST".ljust(0x4000, b"\x22"),
                    KERN_OFF: b"WEIGHTS".ljust(0x80, b"\x33")}
        h17_manifest = {"operation": "matmul",
                        "inputs": [{"index": 5, "allocationBytes": 0x4000,
                                    "logicalBytes": 0x200, "name": "x"}],
                        "outputs": [{"index": 4, "allocationBytes": 0x4000,
                                     "logicalBytes": 0x200, "name": "product"}]}
        hp, mp = stage(tmp, sections=h17_sections,
                       refs=[(0x30000000, "product"), (0x30004000, "x")],
                       manifest=h17_manifest, subtype=9, payloads=payloads)
        out = Path(tmp) / "h17.bin"
        result = run(hp, mp, ("-o", str(out)))
        check("h17 rc", result.returncode, 0)
        data = out.read_bytes()
        magic, version, secs, ios = parse_anep(data)
        sec = {s[0]: s for s in secs}
        check("h17 stream only", sec[3][2], 0x100)
        check("h17 io sizes", [(i[0], i[1], i[2]) for i in ios],
              [(4, 1, 0x4000), (5, 0, 0x4000)])
        # the device-proven H14 matvec slot order: kern at 1, out at 4, in at 5
        off = sec[4][3]
        count = struct.unpack_from("<I", data, off + 12)[0]
        pairs = [struct.unpack_from("<2I", data, off + 0x10 + i * 8)
                 for i in range(count)]
        check("h17 matvec slots", pairs, [(1, 2), (4, 4), (5, 5)])

        # an H17 elementwise program keeps the elementwise slot order
        hp, mp = stage(tmp, sections=h17_sections,
                       refs=[(0x30000000, "product"), (0x30004000, "x")],
                       manifest={**h17_manifest, "operation": "mul"},
                       subtype=9, payloads=payloads)
        out = Path(tmp) / "h17-mul.bin"
        result = run(hp, mp, ("-o", str(out)))
        check("h17 mul rc", result.returncode, 0)
        magic, version, secs, ios = parse_anep(out.read_bytes())
        sec = {s[0]: s for s in secs}
        off = sec[4][3]
        count = struct.unpack_from("<I", out.read_bytes(), off + 12)[0]
        pairs = [struct.unpack_from("<2I", out.read_bytes(), off + 0x10 + i * 8)
                 for i in range(count)]
        check("h17 mul slots", pairs, [(1, 2), (4, 5), (5, 4)])

        # an H17 surface that matches neither logicalBytes nor
        # allocationBytes still refuses
        bad_sections = [(s, n, a, 0x300 if n == "__const" and s == "__FVMLIB"
                         else z, o) for s, n, a, z, o in h17_sections]
        hp, mp = stage(tmp, sections=bad_sections,
                       refs=[(0x30000000, "product"), (0x30004000, "x")],
                       manifest=h17_manifest, subtype=9, payloads=payloads)
        result = run(hp, mp, ("-o", str(Path(tmp) / "x.bin")))
        check("h17 size mismatch rc", result.returncode, 1)
        check("h17 size mismatch reason",
              "the manifest says" in result.stderr, True)

        # --iova-base: the kern payload is weight data, not a relocation
        # field. A halfword pair there can read as a compiled address
        # (0x0000_0000_5000_0000 == the fixture kern's address) and must
        # not be rewritten, while stream and const-window words still
        # relocate.
        kern_payload = struct.pack("<I", 0x50000000) + b"W" * (0x80 - 4)
        payloads = {TEXT_OFF: struct.pack("<I", 0x40000000) + b"T" * (0x100 - 4),
                    CONST_OFF: struct.pack("<I", 0x40000000) + b"C" * (0x4000 - 4),
                    KERN_OFF: kern_payload}
        hp, mp = stage(tmp, sections=base_sections(kern=True), payloads=payloads)
        out = Path(tmp) / "rb.bin"
        result = run(hp, mp, ("-o", str(out), "--iova-base", "0x10000000"))
        check("rebase rc", result.returncode, 0)
        data = out.read_bytes()
        magic, version, secs, ios = parse_anep(data)
        sec = {s[0]: s for s in secs}
        check("rebase stream word",
              struct.unpack_from("<I", data, sec[3][3])[0], 0x10010000)
        check("rebase const word",
              struct.unpack_from("<I", data, sec[2][3])[0], 0x10010000)
        check("rebase kern data kept",
              struct.unpack_from("<I", data, sec[2][3] + 0x4000)[0], 0x50000000)

    if fails:
        print("---")
        for fail in fails:
            print(f"FAIL {fail}")
        print(f"test_hwx2anep: {len(fails)} failed")
        return 1
    print("test_hwx2anep: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
