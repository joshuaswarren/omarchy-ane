#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""G708: the H18 HWX -> ANEP program file the ane/h18 loader takes.

Two static gates, no silicon:

1. the driver's own file parser (ane_h18_main.c:ane_h18_prog_parse) accepts
   the file - magic 'ANEP' version 1, section and buffer counts in range,
   every id, size and offset inside the file and the limits;
2. the loader's own shape conditions for a fixed-IOVA program
   (ane_h18_main.c, the hs_prog program path) hold:
     - section 2 exists with at least the 0x4000 byte const window;
     - native H18 section 3 holds the task stream and constants at their
       compiled offsets, so the loader needs no second copy;
     - prog_iova_kern is only set when section 2 has bytes behind the const
       window;
     - the buffers are consecutive 16 KiB aligned allocations in file order,
       inputs first, matching the HWX's buffer references.
"""
import json
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CONVERTER = ROOT / "tools" / "hwx2anep.py"
FIXTURE_DIR = ROOT / "tests" / "fixtures"
FIXTURE = FIXTURE_DIR / "h18-mul"
sys.path.insert(0, str(ROOT / "tools"))
import ane_chain
import hwx2anep

# HWX file offset, task bytes, constant offset within __TEXT, kernel bytes.
# The direct matvec capture has scratch before its IO and __TEXT at 0x8000.
FAMILIES = {
    "h18-mul": (0x4000, 0x13C, 0x140, 0),
    "h18-add": (0x4000, 0x13C, 0x140, 0),
    "h18-elu": (0x4000, 0x128, 0x140, 0x80),
    "h18-matvec": (0x8000, 0x330, 0x340, 0),
}

ANEP_MAGIC = 0x50454E41
ANEP_VERSION = 1
ANEP_MAX_SECS = 9
ANEP_MAX_IO = 8
ANEP_MAX_BUF = 0x4000000
CONST_BYTES = 0x4000


def parse_anep(data):
    """The driver's ane_h18_prog_parse, as a checker."""
    assert len(data) >= 0x20, "file shorter than its header"
    magic, version, nsec, nio = struct.unpack_from("<IIII", data, 0)
    fsize = struct.unpack_from("<Q", data, 16)[0]
    assert magic == ANEP_MAGIC and version == ANEP_VERSION, \
        "not an ANEP version 1 file"
    assert fsize == len(data), "the size in the header is not the file size"
    assert 1 <= nsec <= ANEP_MAX_SECS, "section count out of range"
    assert 1 <= nio <= ANEP_MAX_IO, "buffer count out of range"
    pos = 0x20 + (nsec + nio) * 0x20
    assert pos <= len(data), "the record tables do not fit in the file"
    secs, ios = [], []
    for i in range(nsec):
        r = 0x20 + i * 0x20
        sid, = struct.unpack_from("<I", data, r)
        size, off = struct.unpack_from("<QQ", data, r + 8)
        assert 1 <= sid <= ANEP_MAX_SECS and size and size <= ANEP_MAX_BUF, \
            "a section record is out of range"
        assert off % 16 == 0 and pos <= off <= len(data) and size <= len(data) - off, \
            "a section record is out of range"
        assert sid not in [s[0] for s in secs], "two sections with the same id"
        secs.append((sid, size, off))
    for i in range(nio):
        r = 0x20 + (nsec + i) * 0x20
        bid, dirn = struct.unpack_from("<II", data, r)
        size, doff, dsize = struct.unpack_from("<QQQ", data, r + 8)
        assert dirn <= 2 and size and size <= ANEP_MAX_BUF and dsize <= size, \
            "a buffer record is out of range"
        assert bid not in [b[0] for b in ios], "two buffers with the same id"
        ios.append((bid, dirn, size, doff, dsize))
    return secs, ios


@pytest.fixture(scope="module", params=sorted(FAMILIES))
def family(request):
    return request.param


@pytest.fixture(scope="module")
def converted(tmp_path_factory, family):
    d = FIXTURE_DIR / family
    out = tmp_path_factory.mktemp("anep-" + family)
    target = out / "prog.bin"
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(d / "program-0.hwx"),
         "--manifest", str(d / "manifest.json"),
         "-o", str(target)],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    return target.read_bytes()


def test_the_driver_parser_accepts_the_file(converted, family):
    secs, ios = parse_anep(converted)
    manifest = json.loads((FIXTURE_DIR / family / "manifest.json").read_text())
    # Section 2 alone wedges LOAD_PROGRAM (an expected-but-empty record
    # trips the loader's non-empty assert): the pack always carries the
    # four skeleton sections around const+stream: generic 1, operation 4,
    # procedure 5, tdprop 7.
    assert [s[0] for s in secs] == [1, 2, 3, 4, 5, 7]
    assert len(ios) == len(manifest["inputs"]) + len(manifest["outputs"])


def test_the_loader_shape_conditions_hold(converted, family):
    secs, ios = ane_chain.parse_anep(converted)
    _, _, const_offset, kern_tail = FAMILIES[family]
    layout = ane_chain._resolve_layout(family, {}, secs, ios)
    assert layout["text_const"] == 0
    assert layout["kern_slot"] == bool(kern_tail)
    assert len(_section(converted, 2)) == CONST_BYTES + kern_tail
    assert len(_section(converted, 3)) == const_offset + CONST_BYTES


def test_the_buffers_are_the_hwx_buffers_in_order(converted, family):
    secs, ios = parse_anep(converted)
    manifest = json.loads((FIXTURE_DIR / family / "manifest.json").read_text())
    expected = sorted(manifest["inputs"], key=lambda i: i["index"])
    expected += sorted(manifest["outputs"], key=lambda o: o["index"])
    assert len(ios) == len(expected)
    for (bid, dirn, size, _, _), entry in zip(ios, expected):
        assert bid == entry["index"]
        assert size == entry["allocationBytes"]
    assert [d for _, d, _, _, _ in ios] == [0] * len(manifest["inputs"]) \
        + [1] * len(manifest["outputs"])


def test_the_text_region_holds_the_task_stream(converted, family):
    start, stream_size, const_offset, _ = FAMILIES[family]
    hwx = (FIXTURE_DIR / family / "program-0.hwx").read_bytes()
    text = _section(converted, 3)
    assert text == hwx[start:start + const_offset + CONST_BYTES]
    assert text[const_offset:] == _section(converted, 2)[:CONST_BYTES]
    # The task descriptor must not count padding or constants as commands.
    assert struct.unpack_from("<I", _section(converted, 7), 0x20)[0] == stream_size


@pytest.mark.parametrize("family", ["h18-mul", "h18-add"])
@pytest.mark.parametrize("dtype,width", [("float16", 2), ("float32", 4), ("int8", 1), ("uint8", 1)])
def test_h18_tile_surfaces_match_dense_manifest(family, dtype, width):
    d = FIXTURE_DIR / family
    manifest = json.loads((d / "manifest.json").read_text())
    for entry in manifest["inputs"] + manifest["outputs"]:
        entry.update(dtype=dtype, logicalBytes=512 * width, allocationBytes=0x4000)
    blob, plan = hwx2anep.build((d / "program-0.hwx").read_bytes(), manifest)
    _, ios = parse_anep(blob)
    assert [io[:3] for io in ios] == [(5, 0, 0x8000), (6, 0, 0x8000), (4, 1, 0x8000)]
    assert [b["addr"] for b in plan["buffers"]] == [0x30000000, 0x30008000, 0x30010000]
    assert [struct.unpack_from("<I", _section(blob, 1), 0x228 + i * 0x30)[0]
            for i in range(3)] == [0x8000] * 3


@pytest.mark.parametrize("subtype,dtype,logical", [
    (9, "float16", 1024), (11, "float16", 1024), (10, "float16", 1025),
    (10, "float16", 1022), (10, "unknown", 1024), (10, None, 1024),
])
def test_tile_match_requires_h18_and_an_exact_element_count(subtype, dtype, logical):
    entry = {"index": 5, "name": "a", "allocationBytes": 0x4000,
             "logicalBytes": logical, "dtype": dtype}
    sections = {("__FVMLIB", "__const"): [{"addr": 0x30000000, "size": 0x8000}]}
    with pytest.raises(ValueError, match="manifest says"):
        hwx2anep.match_buffers([(0x30000000, "a")], [entry], [], sections, subtype)


def test_print_plan_writes_nothing(tmp_path):
    """wAX's note: --print-plan must not write a file."""
    target = tmp_path / "must-not-exist.bin"
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(FIXTURE / "program-0.hwx"),
         "--manifest", str(FIXTURE / "manifest.json"),
         "--print-plan"],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not target.exists(), "--print-plan wrote a file"
    assert "text IOVA" in result.stdout, result.stdout
    assert "text_const=0" in result.stdout
    assert "const copy     0 bytes" in result.stdout
    # And it must not have created the file named by -o either.
    named = tmp_path / "also-not-written.bin"
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(FIXTURE / "program-0.hwx"),
         "--manifest", str(FIXTURE / "manifest.json"),
         "-o", str(named), "--print-plan"],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not named.exists(), "--print-plan wrote the named output file"


def _tampered_manifest(tmp_path, mutate):
    manifest = json.loads((FIXTURE / "manifest.json").read_text())
    mutate(manifest)
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest))
    return path


def test_a_size_mismatch_is_refused(tmp_path):
    """wAX's note: the HWX and the manifest must be cross-checked, not
    taken by position."""
    def shrink(manifest):
        # Neither the allocation nor the tensor's tile footprint matches.
        manifest["inputs"][0].update(allocationBytes=4096, logicalBytes=128)
    manifest = _tampered_manifest(tmp_path, shrink)
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(FIXTURE / "program-0.hwx"),
         "--manifest", str(manifest),
         "-o", str(tmp_path / "prog.bin")],
        capture_output=True, text=True)
    assert result.returncode != 0, "a mismatched buffer size was accepted"
    assert "manifest says" in result.stderr, result.stderr


def test_a_missing_buffer_is_refused(tmp_path):
    def drop(manifest):
        manifest["inputs"].pop()
    manifest = _tampered_manifest(tmp_path, drop)
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(FIXTURE / "program-0.hwx"),
         "--manifest", str(manifest),
         "-o", str(tmp_path / "prog.bin")],
        capture_output=True, text=True)
    assert result.returncode != 0, "a missing buffer was accepted"
    assert "buffers" in result.stderr, result.stderr


def _build_synthetic_h18g_hwx(subtype=11, kern_seg="__KERN_0",
                              kern_sec="__kern_0", two_inputs=False,
                              text_bytes=None, kern_bytes=None, const_offset=0x280):
    """Build a minimal H18G HWX with __TEXT/__text, __TEXT/__const, weights, and two IO surfaces."""
    if text_bytes is None:
        text_bytes = bytes([0x42]) * 0x200
    const_bytes = bytes([0x11]) * CONST_BYTES
    if kern_bytes is None:
        kern_bytes = bytes((i & 0xff) for i in range(0x4000))

    def seg_cmd(segname, sections, filesize):
        cmd_size = 72 + 80 * len(sections)
        buf = bytearray(cmd_size)
        struct.pack_into("<2I16s4Q4I", buf, 0,
                         0x19, cmd_size, segname.encode("ascii"),
                         0, 0, 0, filesize, 0, 0, len(sections), 0)
        for idx, (secname, addr, size, offset) in enumerate(sections):
            struct.pack_into("<16s16s2Q8I", buf, 72 + idx * 80,
                             secname.encode("ascii"), segname.encode("ascii"),
                             addr, size, offset, 0, 0, 0, 0, 0, 0, 0)
        return bytes(buf)

    def ref_cmd(addr, name):
        buf = bytearray(0x20)
        struct.pack_into("<2I", buf, 0, 0x40, 0x20)
        struct.pack_into("<Q", buf, 0x10, addr)
        encoded = name.encode("ascii")
        buf[0x18:0x18 + len(encoded)] = encoded
        return bytes(buf)

    text_off = 0x4000
    const_off = text_off + const_offset
    kern_off = 0x10000
    cmds = (
        seg_cmd("__TEXT", [
            ("__text", 0x30008000, len(text_bytes), text_off),
            ("__const", 0x30008000 + const_offset, len(const_bytes), const_off),
        ], len(text_bytes) + len(const_bytes))
        + seg_cmd(kern_seg, [
            (kern_sec, 0x30018000 if const_offset > CONST_BYTES else 0x30010000,
             len(kern_bytes), kern_off),
        ], len(kern_bytes))
        + seg_cmd("__FVMLIB", [
            ("__const", 0x30000000, 0x4000, 0),
            ("__const", 0x30004000, 0x4000, 0),
        ] + ([("__const", 0x30008000, 0x4000, 0)] if two_inputs
             else []), 0)
        + ref_cmd(0x30000000, "input0")
        + (ref_cmd(0x30004000, "input1") if two_inputs else b"")
        + ref_cmd(0x30008000 if two_inputs else 0x30004000, "output0")
    )
    image = bytearray(kern_off + len(kern_bytes))
    ncmds = 6 if two_inputs else 5
    struct.pack_into("<8I", image, 0, 0xBEEFFACE, 0, subtype, 0, ncmds,
                     len(cmds), 0, 0)
    image[32:32 + len(cmds)] = cmds
    image[text_off:text_off + len(text_bytes)] = text_bytes
    image[const_off:const_off + len(const_bytes)] = const_bytes
    image[kern_off:kern_off + len(kern_bytes)] = kern_bytes
    manifest = {
        "inputs": [{"index": 5, "name": "input0",
                    "allocationBytes": 0x4000}]
                  + ([{"index": 6, "name": "input1",
                       "allocationBytes": 0x4000}] if two_inputs else []),
        "outputs": [{"index": 4, "name": "output0",
                     "allocationBytes": 0x4000}],
    }
    return bytes(image), manifest, text_bytes, const_bytes, kern_bytes


@pytest.mark.parametrize("subtype", [9, 11])
def test_legacy_stream_at_copy_limit(subtype):
    hwx, manifest, stream, const, kern = _build_synthetic_h18g_hwx(
        subtype=subtype, text_bytes=b"T" * CONST_BYTES, const_offset=CONST_BYTES)
    blob, plan = hwx2anep.build(hwx, manifest)
    assert _section(blob, 2) == const + kern
    assert _section(blob, 3) == stream
    assert plan["const_copy_offset"] == CONST_BYTES
    layout = ane_chain._resolve_layout("limit", {"text_const": hex(CONST_BYTES)},
                                       *ane_chain.parse_anep(blob))
    assert layout["text_const"] == CONST_BYTES


@pytest.mark.parametrize("subtype,h18g", [(9, False), (10, False), (11, False), (10, True)])
@pytest.mark.parametrize("length", [0x4200, 0x4240])
def test_long_stream_keeps_constants_and_weights(tmp_path, subtype, h18g, length):
    hwx, manifest, stream, const, kern = _build_synthetic_h18g_hwx(
        subtype=subtype, text_bytes=b"T" * length, const_offset=0x4240)
    blob, plan = hwx2anep.build(hwx, manifest, h18g=h18g, iova_base=0x30000000)
    assert _section(blob, 2) == const + kern
    assert _section(blob, 3) == stream.ljust(0x4240, b"\0") + const
    assert struct.unpack_from("<I", _section(blob, 7), 0x20)[0] == len(stream)
    assert plan["const_addr"] == plan["text_addr"] + 0x4240
    assert plan["const_copy_offset"] == 0
    path = tmp_path / "long.anep"
    path.write_bytes(blob)
    for secs, ios in (ane_chain.parse_anep(blob), ane_chain.read_anep_metadata(path)):
        layout = ane_chain._resolve_layout("long", {}, secs, ios)
        assert layout["text_const"] == 0
        assert layout["kern"] == plan["kern_addr"] == layout["text"] + 0x10000


def test_long_h18g_tile_uses_packer_copy_offset(tmp_path):
    import ane_shexp_build as build

    hwx, manifest, *_ = _build_synthetic_h18g_hwx(
        subtype=10, text_bytes=b"T" * 0x4200, const_offset=0x4240)
    out = tmp_path / "out"
    out.mkdir()
    (out / "program-0.hwx").write_bytes(hwx)
    (out / "manifest.json").write_text(json.dumps(manifest))
    opts = build.pack_tile(build.PACKER, tmp_path, 0x30000000, tmp_path / "tile.anep")
    assert opts[-1] == build.plan_opts(build.PACKER, tmp_path, 0x30000000)[-1] == "0x0"


@pytest.mark.parametrize("damage", ["stream_only", "corrupt_tail", "tasks_in_tail",
                                    "short_const", "short_descriptor"])
def test_large_text_requires_verified_constants(tmp_path, damage):
    hwx, manifest, *_ = _build_synthetic_h18g_hwx(
        subtype=10, text_bytes=b"T" * 0x4200, const_offset=0x4240)
    blob = bytearray(hwx2anep.build(hwx, manifest)[0])
    secs, _ = parse_anep(blob)
    offsets = {sid: off for sid, _, off in secs}
    if damage == "stream_only":  # Legacy H17/H18G: no constants in section 3.
        struct.pack_into("<Q", blob, 0x68, 0x4200)
    elif damage == "corrupt_tail":
        blob[offsets[3] + 0x823f] ^= 1
    elif damage == "tasks_in_tail":
        struct.pack_into("<I", blob, offsets[7] + 0x20, 0x8240)
    elif damage == "short_const":
        struct.pack_into("<Q", blob, 0x48, CONST_BYTES - 1)
    else:
        struct.pack_into("<Q", blob, 0xc8, 0x23)
    path = tmp_path / "bad.anep"
    path.write_bytes(blob)
    for secs, ios in (parse_anep(blob), ane_chain.parse_anep(blob),
                      ane_chain.read_anep_metadata(path)):
        with pytest.raises(ane_chain.ChainError, match="constant"):
            ane_chain._resolve_layout("bad", {}, secs, ios)


def test_long_stream_refuses_overlapping_constant_offset():
    hwx, manifest, *_ = _build_synthetic_h18g_hwx(subtype=9, text_bytes=b"T" * 0x4200)
    with pytest.raises(ValueError, match="overlap"):
        hwx2anep.build(hwx, manifest)


def test_h18g_kern_port_collision_is_refused(tmp_path):
    """A kern section plus three io refs would bind the third ref to
    port 8, the kern's slot: refuse rather than emit a bad binding."""
    hwx, manifest, _, _, _ = _build_synthetic_h18g_hwx(two_inputs=True)
    hwx_path = tmp_path / "h18g.hwx"
    man_path = tmp_path / "manifest.json"
    hwx_path.write_bytes(hwx)
    man_path.write_text(json.dumps(manifest))
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(hwx_path), "--manifest", str(man_path),
         "--h18g", "-o", str(tmp_path / "prog.bin")],
        capture_output=True, text=True)
    assert result.returncode != 0, "a port-8 collision was packed"
    assert "collide" in result.stderr, result.stderr


def test_short_input_is_refused(tmp_path):
    """--input must fill every declared input buffer; running out of
    data mid-buffer is an error, not a silent truncation."""
    inp = tmp_path / "in.fp16"
    inp.write_bytes(b"\xaa" * 1024)  # needs 2048 for the two mul inputs
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(FIXTURE / "program-0.hwx"),
         "--manifest", str(FIXTURE / "manifest.json"),
         "--input", str(inp), "-o", str(tmp_path / "pack.anep")],
        capture_output=True, text=True)
    assert result.returncode != 0, "a short --input was accepted"
    assert "short for buffer 6" in result.stderr, result.stderr
    # The tile-strided H18G path refuses the same way.
    inp.write_bytes(b"\xaa" * 600)
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(FIXTURE_RELU / "program-0.hwx"),
         "--manifest", str(FIXTURE_RELU / "manifest.json"),
         "--input", str(inp), "--h18g", "-o", str(tmp_path / "p.anep")],
        capture_output=True, text=True)
    assert result.returncode != 0, "a short --input was accepted"
    assert "short for buffer 5" in result.stderr, result.stderr


def test_h18g_subtype_and_kern_0_section(tmp_path):
    """H18G (subtype=11) HWX with (__KERN_0, __kern_0) weights packs cleanly and advertises prog_kern_slot=1."""
    hwx, manifest, text_bytes, const_bytes, kern_bytes = _build_synthetic_h18g_hwx()
    hwx_path = tmp_path / "h18g.hwx"
    man_path = tmp_path / "manifest.json"
    out_path = tmp_path / "prog.bin"
    hwx_path.write_bytes(hwx)
    man_path.write_text(json.dumps(manifest))

    plan_res = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(hwx_path), "--manifest", str(man_path), "--print-plan"],
        capture_output=True, text=True)
    assert plan_res.returncode == 0, plan_res.stdout + plan_res.stderr
    assert "text IOVA      0x30008000" in plan_res.stdout, plan_res.stdout
    assert "kern IOVA      0x30010000 (prog_kern_slot=1)" in plan_res.stdout, plan_res.stdout
    assert not out_path.exists()

    build_res = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(hwx_path), "--manifest", str(man_path), "-o", str(out_path)],
        capture_output=True, text=True)
    assert build_res.returncode == 0, build_res.stdout + build_res.stderr
    blob = out_path.read_bytes()
    secs, ios = parse_anep(blob)
    by_id = {sid: (size, off) for sid, size, off in secs}
    assert by_id[2][0] == CONST_BYTES + len(kern_bytes)
    assert blob[by_id[2][1]:by_id[2][1] + CONST_BYTES] == const_bytes
    assert blob[by_id[2][1] + CONST_BYTES:by_id[2][1] + by_id[2][0]] == kern_bytes
    assert blob[by_id[3][1]:by_id[3][1] + by_id[3][0]] == text_bytes
    assert [(b[0], b[1], b[2]) for b in ios] == [(5, 0, 0x4000), (4, 1, 0x4000)]


def test_h18g_pack_retargets_subtarget_words(tmp_path):
    """H18G packs retarget the H18 PE scatter word 0x80021241 -> 0x80021242.

    The mv18 trap (2026-12-06 receipts): the H18 compiler emits the H18
    subtarget index (0x41) in the PE scatter word; M6/H18G silicon traps
    state-3 on it at every site. The pack pass must flip every site for
    H18G boards and leave everything else byte-identical.
    """
    word = struct.pack("<I", 0x80021241)
    want = struct.pack("<I", 0x80021242)
    near = struct.pack("<I", 0x80021281)     # lookalike family, must survive
    text = bytearray(bytes([0x00]) * 0x200)
    text[0x10:0x14] = word                    # site 1
    text[0x40:0x44] = want                    # already-retargeted site
    text[0x80:0x84] = near                    # near-miss: low byte 0x81
    text[0xc0] = 0x41                          # stray byte, not a word
    hwx, manifest, _, _, _ = _build_synthetic_h18g_hwx(subtype=11, text_bytes=bytes(text))
    hwx_path = tmp_path / "h18g.hwx"
    man_path = tmp_path / "manifest.json"
    out_path = tmp_path / "prog.bin"
    hwx_path.write_bytes(hwx)
    man_path.write_text(json.dumps(manifest))
    plan_res = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(hwx_path), "--manifest", str(man_path), "--print-plan"],
        capture_output=True, text=True)
    assert plan_res.returncode == 0, plan_res.stdout + plan_res.stderr
    assert "subtarget      1 retargeted H18 reg-write word(s)" in plan_res.stdout, plan_res.stdout
    build_res = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(hwx_path), "--manifest", str(man_path), "-o", str(out_path)],
        capture_output=True, text=True)
    assert build_res.returncode == 0, build_res.stdout + build_res.stderr
    blob = out_path.read_bytes()
    secs, ios = parse_anep(blob)
    by_id = {sid: (size, off) for sid, size, off in secs}
    stream = blob[by_id[3][1]:by_id[3][1] + by_id[3][0]]
    assert stream.count(want) == 2, "expected the two 0x80021242 sites"
    assert stream.count(word) == 0, "an H18 subtarget word survived in an H18G pack"
    assert stream[0x10:0x14] == want and stream[0x40:0x44] == want
    assert stream[0x80:0x84] == near, "the near-miss word was rewritten"
    assert stream[0xc0] == 0x41, "a stray byte was rewritten"
    untouched = bytearray(stream)
    untouched[0x10:0x14] = word
    assert bytes(untouched) == text, "the pass changed bytes beyond the two sites"


def test_iova_base_rebases_the_whole_window(tmp_path):
    """--iova-base anchors the program's fixed-IOVA window at a new base.

    The resident session refuses a retain whose fixed ranges overlap a
    live slot (ane_h18_res_check_overlap -> -EBUSY), so packs that must
    stay resident together need disjoint windows. The ladder re-anchors
    at the base, text/kern move above the rebased ladder end, and every
    word equal to a compiled address in the stream or the const/kern
    data shifts to the address the plan reports.
    """
    text = bytearray(bytes([0x00]) * 0x200)
    text[0x10:0x14] = struct.pack("<I", 0x30004000)   # output0's compiled addr
    text[0x40:0x44] = struct.pack("<I", 0x30008000)   # __text's compiled addr
    text[0x80:0x84] = struct.pack("<I", 0x30010000)   # __kern_0's compiled addr
    text[0xc0:0xc4] = struct.pack("<I", 0x30004004)   # near-miss, must survive
    hwx, manifest, _, _, _ = _build_synthetic_h18g_hwx(
        subtype=10, text_bytes=bytes(text))
    hwx_path = tmp_path / "p.hwx"
    man_path = tmp_path / "manifest.json"
    hwx_path.write_bytes(hwx)
    man_path.write_text(json.dumps(manifest))

    plans = {}
    for base in (0x40000000, 0x50000000):
        plan_res = subprocess.run(
            [sys.executable, str(CONVERTER),
             "--hwx", str(hwx_path), "--manifest", str(man_path),
             "--iova-base", hex(base), "--print-plan"],
            capture_output=True, text=True)
        assert plan_res.returncode == 0, plan_res.stdout + plan_res.stderr
        plans[base] = plan_res.stdout

    assert "iova base      0x40000000 (3 baked address word(s) moved)" \
        in plans[0x40000000], plans[0x40000000]
    assert "retain opts    iova_bufs=0x40000000 iova_text=0x40008000 " \
        "iova_kern=0x40010000 kern_slot=1" in plans[0x40000000], \
        plans[0x40000000]
    assert "iova_bufs=0x50000000" in plans[0x50000000], plans[0x50000000]

    # The emitted pack carries the retargeted stream.
    out_path = tmp_path / "prog.bin"
    build_res = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(hwx_path), "--manifest", str(man_path),
         "--iova-base", "0x40000000", "-o", str(out_path)],
        capture_output=True, text=True)
    assert build_res.returncode == 0, build_res.stdout + build_res.stderr
    blob = out_path.read_bytes()
    secs, _ = parse_anep(blob)
    by_id = {sid: (size, off) for sid, size, off in secs}
    stream = blob[by_id[3][1]:by_id[3][1] + by_id[3][0]]
    assert stream[0x10:0x14] == struct.pack("<I", 0x40004000)
    assert stream[0x40:0x44] == struct.pack("<I", 0x40008000)
    assert stream[0x80:0x84] == struct.pack("<I", 0x40010000)
    assert stream[0xc0:0xc4] == struct.pack("<I", 0x30004004), \
        "a non-address word was rewritten"

    # Two bases give disjoint buffer ladders (what res_check_overlap wants).
    def ranges(plan):
        out = []
        for line in plan.splitlines():
            if line.startswith("buffer "):
                addr = int(line.split("addr=")[1].split(" ")[0], 16)
                size = int(line.split("size=")[1].split(" ")[0])
                out.append((addr, (size + 0x3FFF) & ~0x3FFF))
        return out
    a, b = ranges(plans[0x40000000]), ranges(plans[0x50000000])
    for sa, za in a:
        for sb, zb in b:
            assert sa + za <= sb or sb + zb <= sa, "windows overlap"


def test_h18g_pack_retargets_multitask_store_word(tmp_path):
    """Multi-task H18 streams carry 0x80049240 at the second write site.

    The 64-row matvec's 7-task stream (m6 boot 16ce3766): unpatched the
    call returns success but the engine writes nothing; retargeted to
    0x80049241 the stream executes and stores real output. Single-task
    streams (1 task) carry a second 0x80021241 there instead and are
    covered by test_h18g_pack_retargets_subtarget_words.
    """
    word = struct.pack("<I", 0x80049240)
    want = struct.pack("<I", 0x80049241)
    near = struct.pack("<I", 0x80049280)     # same family, other low bits
    keep = struct.pack("<I", 0x80041041)     # 0x8004 record that stays
    text = bytearray(bytes([0x00]) * 0x200)
    text[0x10:0x14] = word                    # the multi-task store site
    text[44:48] = struct.pack("<I", 7)        # stream word 11: task count > 1
    text[0x40:0x44] = near
    text[0x80:0x84] = keep
    text[0xc0:0xc4] = want                    # already-retargeted site
    hwx, manifest, _, _, _ = _build_synthetic_h18g_hwx(subtype=11, text_bytes=bytes(text))
    hwx_path = tmp_path / "h18g.hwx"
    man_path = tmp_path / "manifest.json"
    out_path = tmp_path / "prog.bin"
    hwx_path.write_bytes(hwx)
    man_path.write_text(json.dumps(manifest))
    build_res = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(hwx_path), "--manifest", str(man_path),
         "-o", str(out_path)],
        capture_output=True, text=True)
    assert build_res.returncode == 0, build_res.stdout + build_res.stderr
    blob = out_path.read_bytes()
    secs, ios = parse_anep(blob)
    by_id = {sid: (size, off) for sid, size, off in secs}
    stream = blob[by_id[3][1]:by_id[3][1] + by_id[3][0]]
    assert stream[0x10:0x14] == want, "the multi-task store word was not retargeted"
    assert stream.count(word) == 0, "an H18 multi-task store word survived"
    assert stream.count(want) == 2
    assert stream[0x40:0x44] == near, "the near-miss word was rewritten"
    assert stream[0x80:0x84] == keep, "the unrelated 0x8004 record was rewritten"
    # The same word in a single-task stream stays: clip/elu run it as-is.
    text[44:48] = struct.pack("<I", 1)
    hwx, manifest, _, _, _ = _build_synthetic_h18g_hwx(subtype=11, text_bytes=bytes(text))
    hwx_path.write_bytes(hwx)
    build_res = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(hwx_path), "--manifest", str(man_path),
         "-o", str(out_path)],
        capture_output=True, text=True)
    assert build_res.returncode == 0, build_res.stdout + build_res.stderr
    blob = out_path.read_bytes()
    secs, ios = parse_anep(blob)
    by_id = {sid: (size, off) for sid, size, off in secs}
    stream = blob[by_id[3][1]:by_id[3][1] + by_id[3][0]]
    assert stream[0x10:0x14] == word, "a single-task 0x24900 record was rewritten"


def test_h18_pack_keeps_subtarget_words(tmp_path):
    """H18 (subtype 10) packs pass the task stream through untouched: the gate."""
    word = struct.pack("<I", 0x80021241)
    text = bytearray(bytes([0x00]) * 0x100)
    text[0x10:0x14] = word
    text[0x40:0x44] = word
    hwx, manifest, _, _, _ = _build_synthetic_h18g_hwx(subtype=10, text_bytes=bytes(text))
    hwx_path = tmp_path / "h18.hwx"
    man_path = tmp_path / "manifest.json"
    out_path = tmp_path / "prog.bin"
    hwx_path.write_bytes(hwx)
    man_path.write_text(json.dumps(manifest))
    build_res = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(hwx_path), "--manifest", str(man_path), "-o", str(out_path)],
        capture_output=True, text=True)
    assert build_res.returncode == 0, build_res.stdout + build_res.stderr
    blob = out_path.read_bytes()
    secs, ios = parse_anep(blob)
    by_id = {sid: (size, off) for sid, size, off in secs}
    stream = blob[by_id[3][1]:by_id[3][1] + by_id[3][0]]
    assert stream[:len(text)] == text, "an H18 pack's task stream was modified"


def test_h18_rebases_embedded_const_once_and_keeps_weights_separate():
    kern = struct.pack("<I", 0x30010000)
    hwx, manifest, text, _, _ = _build_synthetic_h18g_hwx(subtype=10, kern_bytes=kern)
    image = bytearray(hwx)
    struct.pack_into("<II", image, 0x4280, 0x30010000, hwx2anep.H18_SUBTARGET_WORD)
    blob, plan = hwx2anep.build(image, manifest, iova_base=0x40000000)
    assert plan["const_copy_offset"] == 0
    assert plan["const_addr"] == plan["text_addr"] + 0x280
    assert plan["rebased_words"] == 1
    const = struct.pack("<II", 0x40010000, hwx2anep.H18_SUBTARGET_WORD) + image[0x4288:0x8280]
    assert _section(blob, 2) == const + kern
    assert _section(blob, 3) == text.ljust(0x280, b"\0") + const


def test_unsupported_subtype_is_refused(tmp_path):
    hwx, manifest, _, _, _ = _build_synthetic_h18g_hwx(subtype=12)
    hwx_path = tmp_path / "bad.hwx"
    man_path = tmp_path / "manifest.json"
    hwx_path.write_bytes(hwx)
    man_path.write_text(json.dumps(manifest))
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(hwx_path), "--manifest", str(man_path),
         "-o", str(tmp_path / "prog.bin")],
        capture_output=True, text=True)
    assert result.returncode != 0, "an unsupported HWX subtype was accepted"
    assert "not H17/H18/H18G" in result.stderr, result.stderr


def test_h18g_dense_manifest_io_is_tile_strided(tmp_path):
    """A manifest that carries logicalBytes is the dense-declared case the
    w82 big-shape packs hit (m6 c8086935): the H18 matvec encoder writes
    allocationBytes == logicalBytes == elements * dtype bytes while the
    H18G engine ios one element per 64-byte sector. The pack must declare
    elements * 64 - for fp16, logical//2*64. A manifest without
    logicalBytes already counts the stride and must not be re-expanded."""
    hwx, manifest, _, _, _ = _build_synthetic_h18g_hwx()
    for entry in manifest["inputs"] + manifest["outputs"]:
        # Dense-declared like the m64 emit: 8192 fp16 elements.
        entry["logicalBytes"] = entry["allocationBytes"]  # 0x4000
        entry["dtype"] = "float16"
    hwx_path = tmp_path / "h18g.hwx"
    man_path = tmp_path / "manifest.json"
    out_path = tmp_path / "prog.bin"
    hwx_path.write_bytes(hwx)
    man_path.write_text(json.dumps(manifest))
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(hwx_path), "--manifest", str(man_path),
         "--h18g", "-o", str(out_path)],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    _, ios = parse_anep(out_path.read_bytes())
    assert [(b[0], b[1], b[2]) for b in ios] == [(5, 0, 0x80000),
                                               (4, 1, 0x80000)]

    # Expansion shifts the loader's ladder off the compiled HWX addresses:
    # the plan reports the mapped positions and flags compiled section
    # IOVAs that now sit inside a buffer's range (ane_h18_io_at maps each
    # buffer after the previous one's aligned ANEP size).
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(hwx_path), "--manifest", str(man_path),
         "--h18g", "--print-plan"],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "addr=0x30080000 (compiled at 0x30004000)" in result.stdout
    assert "inside the buffer range" in result.stdout

    # A dense declaration without a dtype has no element width to size
    # the surface with: fail loud instead of guessing fp16.
    for entry in manifest["inputs"] + manifest["outputs"]:
        entry.pop("dtype", None)
    man_path.write_text(json.dumps(manifest))
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(hwx_path), "--manifest", str(man_path),
         "--h18g", "-o", str(out_path)],
        capture_output=True, text=True)
    assert result.returncode != 0
    assert "names no dtype" in result.stderr

    # The floored case: [1,256] fp16 declares 16 KiB-floored
    # allocationBytes with a 512-byte logical surface - the pack keeps
    # the elements * 64 size (mv18p's 16 KiB), not a re-expansion.
    for entry in manifest["inputs"] + manifest["outputs"]:
        entry["logicalBytes"] = 0x200
        entry["dtype"] = "float16"
    man_path.write_text(json.dumps(manifest))
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(hwx_path), "--manifest", str(man_path),
         "--h18g", "-o", str(out_path)],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    _, ios = parse_anep(out_path.read_bytes())
    assert [(b[0], b[1], b[2]) for b in ios] == [(5, 0, 0x4000),
                                               (4, 1, 0x4000)]


def test_h18g_pack_recipe(tmp_path):
    """--h18g: PE-write retarget, sec4 binds the task's H18 io ports
    (6=load, 7=store), embedded input is written one fp16 per 64-byte
    sector. Proven on relu-c512 (m6 boot 23a8dae9, bit-exact output)."""
    hwx, manifest, _, _, _ = _build_synthetic_h18g_hwx()
    # Two H18 PE-write records in the stream: 0x4904 and 0x4910.
    words = struct.unpack("<%dI" % (0x200 // 4), hwx[0x4000:0x4200])
    words = list(words)
    words[3] = 0x80020000 | (0x4904 // 4)
    words[4] = 0x80020000 | (0x4910 // 4)
    hwx = hwx[:0x4000] + struct.pack("<%dI" % len(words), *words) + hwx[0x4200:]
    hwx_path = tmp_path / "h18g.hwx"
    man_path = tmp_path / "manifest.json"
    out_path = tmp_path / "prog.bin"
    hwx_path.write_bytes(hwx)
    man_path.write_text(json.dumps(manifest))
    inp = b"".join(struct.pack("<e", i * 0.5) for i in range(0x100))
    inp_path = tmp_path / "input.f16"
    inp_path.write_bytes(inp)
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(hwx_path), "--manifest", str(man_path),
         "--h18g", "--input", str(inp_path), "-o", str(out_path)],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    blob = out_path.read_bytes()
    secs, ios = parse_anep(blob)
    by_id = {sid: (size, off) for sid, size, off in secs}
    # 0x4904 -> 0x4908, 0x4910 -> 0x4914 (word + 1 in the reg/4 field).
    stream = struct.unpack("<%dI" % (by_id[3][0] // 4),
                           blob[by_id[3][1]:by_id[3][1] + by_id[3][0]])
    assert stream[3] == 0x80020000 | (0x4908 // 4)
    assert stream[4] == 0x80020000 | (0x4914 // 4)
    # sec4 binds load port 6 -> input buffer 5, store port 7 -> output
    # buffer 4 (and kern at port 8 when the HWX has weights - it does).
    s4 = struct.unpack("<%dI" % (by_id[4][0] // 4),
                       blob[by_id[4][1]:by_id[4][1] + by_id[4][0]])
    pairs = [(s4[4 + 2 * i], s4[5 + 2 * i]) for i in range(s4[3])]
    assert (6, 5) in pairs and (7, 4) in pairs
    # Input is sector-strided: fp16 k at byte k*64.
    buf5 = [b for b in ios if b[0] == 5][0]
    doff, dsize = buf5[3], buf5[4]
    assert dsize == 0x100 * 64
    for k in (0, 1, 0xff):
        got = struct.unpack_from("<e", blob, doff + k * 64)[0]
        assert got == pytest.approx(k * 0.5)


def test_h18g_compiled_pack_sha_is_pinned():
    """mil-hwxc --target H18G (mil-hwx-compiler#41) pack SHA is pinned in m6-ane-stage.sh."""
    stage = (ROOT / "ane" / "h18" / "m6-ane-stage.sh").read_text()
    assert "32e86745d8ab452939efa72f47aaaeeda18a158b4aa49bb9022c6c651c0971cb" in stage
    assert "prog_kern_slot=1" in stage


# The M6 H18 ladder fixtures: mil-hwxc --target H18 emissions of the
# scalar-const c512 ops, repacked with --h18g and a 512-element fp16 ramp
# embedded as the test vector. relu is the proven relu-h18g-v12 recipe
# (m6 boot 23a8dae9); clip-low/high carry the same sec4 layout plus the
# kern slot the __KERN_0 section needs.
FIXTURE_RELU = ROOT / "tests" / "fixtures" / "h18-relu"
FIXTURE_CLIP_LOW = ROOT / "tests" / "fixtures" / "h18-clip-low"
FIXTURE_CLIP_HIGH = ROOT / "tests" / "fixtures" / "h18-clip-high"

H18G_RAMP = struct.pack("<512e", *[i / 512.0 - 0.5 for i in range(512)])

PACK_SHAS = {
    "h18-relu": "11ceaa96427cad049ffbdf1098e36e8c2efab91dd5b3c2db5fd53e440784c95a",
    "h18-clip-low": "51576ed8be2d62d327405a0d5d2abe35483b4b5d76058b96125db43a530766ff",
    "h18-clip-high": "3c13bf706616e98581d77ec619bda87532b29cb12eaf7724dc6246cb1f982832",
}


def _h18g_pack(fixture, tmp_path):
    inp = tmp_path / "in.fp16"
    inp.write_bytes(H18G_RAMP)
    out = tmp_path / "pack.anep"
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(fixture / "program-0.hwx"),
         "--manifest", str(fixture / "manifest.json"),
         "--input", str(inp), "--h18g", "-o", str(out)],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    return out.read_bytes()


def _section(blob, sid):
    secs, _ = parse_anep(blob)
    size, off = next((s, o) for i, s, o in secs if i == sid)
    return blob[off:off + size]


@pytest.mark.parametrize("iova_base", [None, 0x40000000])
def test_chunked_kern_pack_keeps_section_and_input_bytes(iova_base):
    kern_addr = 0x30010000
    # Weight words deliberately look like relocatable addresses, and the
    # unaligned end requires padding between section 2 and the stream.
    kern = struct.pack("<II", kern_addr, 0x01238000) * (64 * 1024) + b"\xF0\x0D"
    text = bytearray(0x200)
    struct.pack_into("<II", text, 0x10, hwx2anep.H18_SUBTARGET_WORD, kern_addr)
    hwx, manifest, _, const, _ = _build_synthetic_h18g_hwx(text_bytes=text, kern_bytes=kern)
    const = bytearray(const)
    struct.pack_into("<I", const, 0, kern_addr)
    _, sections, _ = hwx2anep.parse_hwx(hwx)
    const_off = sections["__TEXT", "__const"][0]["offset"]
    hwx = hwx[:const_off] + const + hwx[const_off + len(const):]

    raw_input = bytes(range(256)) * 2
    blob, plan = hwx2anep.build(hwx, manifest, raw_input, h18g=True, iova_base=iova_base)
    struct.pack_into("<II", text, 0x10, hwx2anep.H18G_SUBTARGET_WORD, plan["kern_addr"])
    struct.pack_into("<I", const, 0, plan["kern_addr"])
    assert isinstance(blob, bytes)
    assert _section(blob, 2) == const + kern
    assert _section(blob, 3) == text
    assert plan["rebased_words"] == (2 if iova_base is not None else 0)

    secs, ios = parse_anep(blob)
    assert plan["sections"] == [{"id": sid, "size": size} for sid, size, _ in secs]
    for (_, size, offset), (_, _, next_offset) in zip(secs, secs[1:]):
        assert blob[offset + size:next_offset] == b"\0" * ((-size) & 15)
    _, _, _, offset, size = ios[0]
    assert size == 0x4000
    assert blob[offset:offset + size] == b"".join(
        raw_input[i:i + 2] + b"\0" * 62 for i in range(0, len(raw_input), 2))


def _sec4_pairs(blob):
    sec = _section(blob, 4)
    n = struct.unpack_from("<I", sec, 0xc)[0]
    return [struct.unpack_from("<II", sec, 0x10 + i * 8)
            for i in range(n)]


def test_h18g_relu_pack_layout(tmp_path):
    """relu-c512: the proven elementwise binding - loads slot 6, stores
    slot 7, no kern section - and the stream's PE write retargeted to the
    H18G register 0x4908."""
    blob = _h18g_pack(FIXTURE_RELU, tmp_path)
    parse_anep(blob)
    assert _sec4_pairs(blob) == [(6, 5), (7, 4)]
    stream = _section(blob, 3)
    words = struct.unpack("<%dI" % (len(stream) // 4), stream)
    assert 0x80021242 in words, "stream lost the retargeted 0x4908 write"
    assert 0x80021241 not in words, "stream still writes the H18 reg 0x4904"


def test_h18g_clip_packs_layout(tmp_path):
    """clip-low/high c512: same elementwise binding as relu plus the kern
    slot (8, 2) the __KERN_0 weight surface binds through."""
    for fixture in (FIXTURE_CLIP_LOW, FIXTURE_CLIP_HIGH):
        blob = _h18g_pack(fixture, tmp_path)
        parse_anep(blob)
        assert _sec4_pairs(blob) == [(8, 2), (6, 5), (7, 4)]
        stream = _section(blob, 3)
        words = struct.unpack("<%dI" % (len(stream) // 4), stream)
        # The clip stream carries no 0x8002-class PE-write record; its one
        # register write is the 0x8004-class record to 0x24900, an H18
        # stream word with no proven H18G retarget. Pin its presence so a
        # retarget change is a visible diff.
        assert 0x80049240 in words, "clip stream lost the 0x24900 record"


def test_h18g_input_is_tile_strided(tmp_path):
    """The embedded input lies one fp16 per 64-byte sector (element k at
    byte k*64), the H18G tile layout the manifest's allocationBytes counts."""
    blob = _h18g_pack(FIXTURE_RELU, tmp_path)
    _, ios = parse_anep(blob)
    bid, dirn, size, doff, dsize = next(b for b in ios if b[1] == 0)
    assert bid == 5 and size == 0x8000 and dsize == 0x8000
    data = blob[doff:doff + dsize]
    for k in range(512):
        assert data[k * 64:k * 64 + 2] == H18G_RAMP[2 * k:2 * k + 2]


def test_h18g_mul_pack_binds_ports_in_stream_order(tmp_path):
    """The two-input mul stream loads through ports 6 and 7 and stores
    through port 8: the H18G sec4 binding follows the stream's buffer
    reference order, not a fixed input-at-6/output-at-7 layout."""
    inp = tmp_path / "in2.fp16"
    inp.write_bytes(H18G_RAMP + H18G_RAMP)
    out = tmp_path / "pack.anep"
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(FIXTURE / "program-0.hwx"),
         "--manifest", str(FIXTURE / "manifest.json"),
         "--input", str(inp), "--h18g", "-o", str(out)],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    blob = out.read_bytes()
    parse_anep(blob)
    assert _sec4_pairs(blob) == [(6, 5), (7, 6), (8, 4)]


def test_embedded_input_splits_on_logical_bytes(tmp_path):
    """--input data splits on each buffer's logicalBytes, not the
    16 KiB-floored allocationBytes: two 1024-byte tensors fill buffers 5
    and 6 one each instead of both landing in buffer 5."""
    inp = tmp_path / "in.fp16"
    inp.write_bytes(b"\xaa" * 1024 + b"\xbb" * 1024)
    out = tmp_path / "pack.anep"
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(FIXTURE / "program-0.hwx"),
         "--manifest", str(FIXTURE / "manifest.json"),
         "--input", str(inp), "-o", str(out)],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    blob = out.read_bytes()
    _, ios = parse_anep(blob)
    data = {bid: blob[doff:doff + dsize]
            for bid, dirn, _, doff, dsize in ios if dirn == 0}
    assert data[5] == b"\xaa" * 1024
    assert data[6] == b"\xbb" * 1024


def test_h18g_fixture_packs_rebuild_identically(tmp_path):
    """The committed pack.anep files are the exact tool output."""
    for name, fixture in (("h18-relu", FIXTURE_RELU),
                          ("h18-clip-low", FIXTURE_CLIP_LOW),
                          ("h18-clip-high", FIXTURE_CLIP_HIGH)):
        blob = _h18g_pack(fixture, tmp_path)
        assert blob == (fixture / "pack.anep").read_bytes(), name
        import hashlib
        assert hashlib.sha256(blob).hexdigest() == PACK_SHAS[name], name


def test_h18g_pack_shas_are_stageable():
    """Every ladder pack's sha256 is in the stage script's pin list."""
    stage = (ROOT / "ane" / "h18" / "m6-ane-stage.sh").read_text()
    for name, sha in PACK_SHAS.items():
        assert sha in stage, name


# NE-05 coverage: the generic relu envelope and the weighted matvec
# through --h18g --input FILE.
FIXTURE_RELU_C256 = ROOT / "tests" / "fixtures" / "h18-relu-c256"
FIXTURE_MATVEC = ROOT / "tests" / "fixtures" / "h18-matvec"


def test_h18g_relu_pack_generalizes_past_the_template_channels(tmp_path):
    """relu-c256 is a mil-hwxc --target H18 generic-unary emit (the
    c%16==0 elementwise envelope of mil-hwx-compiler#91), past the
    c64/c512 template pair. It packs with the same elementwise binding
    and PE-write retarget as the proven c512 recipe, its io surfaces
    stay 64 bytes per element, and --input tiles at the same stride."""
    ramp = struct.pack("<256e", *[i / 256.0 - 0.5 for i in range(256)])
    inp = tmp_path / "in.fp16"
    inp.write_bytes(ramp)
    out = tmp_path / "pack.anep"
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(FIXTURE_RELU_C256 / "program-0.hwx"),
         "--manifest", str(FIXTURE_RELU_C256 / "manifest.json"),
         "--input", str(inp), "--h18g", "-o", str(out)],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    blob = out.read_bytes()
    parse_anep(blob)
    assert _sec4_pairs(blob) == [(6, 5), (7, 4)]
    stream = _section(blob, 3)
    words = struct.unpack("<%dI" % (len(stream) // 4), stream)
    assert 0x80021242 in words, "stream lost the retargeted 0x4908 write"
    assert 0x80021241 not in words, "stream still writes the H18 reg 0x4904"
    _, ios = parse_anep(blob)
    assert [io[:3] for io in ios] == [(5, 0, 0x4000), (4, 1, 0x4000)]
    bid, dirn, _, doff, dsize = ios[0]
    assert bid == 5 and dirn == 0 and dsize == 0x4000
    data = blob[doff:doff + dsize]
    for k in range(256):
        assert data[k * 64:k * 64 + 2] == ramp[2 * k:2 * k + 2]


def _matvec_pack(tmp_path, input_bytes):
    inp = tmp_path / "in.fp16"
    inp.write_bytes(input_bytes)
    out = tmp_path / "pack.anep"
    result = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(FIXTURE_MATVEC / "program-0.hwx"),
         "--manifest", str(FIXTURE_MATVEC / "manifest.json"),
         "--input", str(inp), "--h18g", "-o", str(out)],
        capture_output=True, text=True)
    return result, out


def test_h18g_matvec_expands_dense_declared_io(tmp_path):
    """The ANECCompile matvec capture declares dense allocationBytes for
    both weighted-matvec operands (a: 4096 fp16, b: 64 fp16) and its
    output. --h18g expands every io surface to the 64-byte tile stride
    and binds the ports in stream order (two loads, one store)."""
    result, out = _matvec_pack(tmp_path, b"\x00" * (8192 + 128))
    assert result.returncode == 0, result.stdout + result.stderr
    blob = out.read_bytes()
    parse_anep(blob)
    assert _sec4_pairs(blob) == [(6, 5), (7, 6), (8, 4)]
    _, ios = parse_anep(blob)
    assert [io[:3] for io in ios] == [
        (5, 0, 4096 * 64), (6, 0, 64 * 64), (4, 1, 64 * 64)]


def test_h18g_matvec_input_embeds_each_operand(tmp_path):
    """--input splits on logicalBytes across the matvec's two inputs and
    tiles each fp16 one per 64-byte sector."""
    ramp_a = struct.pack("<4096e", *[i / 4096.0 - 0.5 for i in range(4096)])
    ramp_b = struct.pack("<64e", *[i / 64.0 - 0.5 for i in range(64)])
    result, out = _matvec_pack(tmp_path, ramp_a + ramp_b)
    assert result.returncode == 0, result.stdout + result.stderr
    blob = out.read_bytes()
    _, ios = parse_anep(blob)
    data = {bid: blob[doff:doff + dsize]
            for bid, dirn, _, doff, dsize in ios if dirn == 0}
    for k in range(4096):
        assert data[5][k * 64:k * 64 + 2] == ramp_a[2 * k:2 * k + 2]
    for k in range(64):
        assert data[6][k * 64:k * 64 + 2] == ramp_b[2 * k:2 * k + 2]


def test_h18g_matvec_short_second_operand_is_refused(tmp_path):
    """--input that fills a but not the weight column b is refused."""
    result, _ = _matvec_pack(tmp_path, b"\xaa" * 8192)
    assert result.returncode != 0, "an input covering only a was accepted"


def test_h18_subtype_pack_warns_about_live_trap_words(tmp_path):
    """An H18-subtype stream wrapped without --h18g must not ship silently.

    The Dec-13 w7r shexp tiles went out this way: build.py compiled
    --target H18 (subtype 10) so the retarget never ran, and the pack's
    0x80021241 word trapped H18G silicon at state-3 - the procedure call
    hung. The pack is still valid for H18 targets, so the gate is a
    stderr warning, not a failure.
    """
    word = struct.pack("<I", 0x80021241)
    text = bytearray(bytes([0x00]) * 0x200)
    text[0x10:0x14] = word
    hwx, manifest, _, _, _ = _build_synthetic_h18g_hwx(
        subtype=10, text_bytes=bytes(text))
    hwx_path = tmp_path / "h18.hwx"
    man_path = tmp_path / "manifest.json"
    out_path = tmp_path / "prog.bin"
    hwx_path.write_bytes(hwx)
    man_path.write_text(json.dumps(manifest))

    plain = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(hwx_path), "--manifest", str(man_path),
         "-o", str(out_path)],
        capture_output=True, text=True)
    assert plain.returncode == 0, plain.stdout + plain.stderr
    assert "H18 PE-write record" in plain.stderr, \
        "an unretargeted H18-subtype stream wrapped silently"

    retargeted = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(hwx_path), "--manifest", str(man_path),
         "--h18g", "-o", str(out_path)],
        capture_output=True, text=True)
    assert retargeted.returncode == 0, \
        retargeted.stdout + retargeted.stderr
    assert "H18 PE-write record" not in retargeted.stderr
    stream = _section(out_path.read_bytes(), 3)
    assert stream[0x10:0x14] == struct.pack("<I", 0x80021242)

    clean = subprocess.run(
        [sys.executable, str(CONVERTER),
         "--hwx", str(FIXTURE / "program-0.hwx"),
         "--manifest", str(FIXTURE / "manifest.json"),
         "-o", str(out_path)],
        capture_output=True, text=True)
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert "H18 PE-write record" not in clean.stderr, \
        "the record-free mul stream must not warn"


def test_parse_hwx_refuses_a_truncated_command_header():
    # The command loop read its 8-byte header before checking the cursor:
    # a table whose last command ended 4 bytes short of command_bytes left
    # the next unpack_from touching bytes past the file -> struct.error
    # escaped instead of the module's ValueError refusals.
    cmd = struct.pack("<2I", 0x99, 8)              # one valid unknown command
    table = cmd + b"\x00\x00\x00\x00"             # 4 bytes into the next header
    data = struct.pack("<8I", hwx2anep.HWX_MAGIC, 0, 10, 0, 2,
                       len(table), 0, 0) + table
    with pytest.raises(ValueError):
        hwx2anep.parse_hwx(data)


def test_iova_base_refuses_non_positive_unaligned_and_window_overflow(tmp_path):
    """Fixed-IOVA rebasing must match ane_h18_res_plan_ranges: positive 16 KiB-aligned
    base and the entire rebased window (buffers + text + const + kern) <= 0xe0000000."""
    text = bytearray(bytes([0x00]) * 0x200)
    text[0x10:0x14] = struct.pack("<I", 0x30000000)   # input0's compiled addr
    text[0x40:0x44] = struct.pack("<I", 0x30010000)   # __kern_0's compiled addr
    hwx, manifest, _, _, _ = _build_synthetic_h18g_hwx(
        subtype=10, text_bytes=bytes(text))

    for bad_base in (0, -0x4000, 0x40001000, 0xE0000000, False, True):
        with pytest.raises(ValueError, match="--iova-base"):
            hwx2anep.build(hwx, manifest, iova_base=bad_base)

    # Synthetic H18 layout: 2 x 0x4000 buffers (0x8000), text_span 0x8000, kern 0x4000.
    # At 0xdffec000: ladder ends 0xdfff4000 -> text_addr 0xdfff8000 -> kern_addr 0xe0000000
    # -> window_end 0xe0004000 > 0xe0000000 (the kernel rejects with -EINVAL).
    with pytest.raises(ValueError, match="exceeds the 0xe0000000 limit"):
        hwx2anep.build(hwx, manifest, iova_base=0xDFFEC000)

    # One granule lower (0xdffe8000): ladder 0xdffe8000..0xdfff0000, text 0xdfff0000..0xdfff8000,
    # kern 0xdfff8000..0xdfffc000 <= 0xe0000000 -> valid.
    blob, plan = hwx2anep.build(hwx, manifest, iova_base=0xDFFE8000)
    parse_anep(blob)
    assert plan["buffers"][0]["addr"] == 0xDFFE8000
    assert plan["text_addr"] == 0xDFFF0000
    assert plan["kern_addr"] == 0xDFFF8000

    # Exact-limit boundary on kern-free h18-mul (3 x 0x8000 buffers = 0x18000, text_span 0x8000):
    # At 0xdffe0000: ladder ends 0xdfff8000 -> text_addr 0xdfff8000 -> text_end == 0xe0000000 (valid).
    # At 0xdffe4000: ladder ends 0xdfffc000 -> text_addr 0xe0000000 -> text_end == 0xe0008000 (refused).
    mul_hwx = (FIXTURE / "program-0.hwx").read_bytes()
    mul_man = json.loads((FIXTURE / "manifest.json").read_text())
    blob_exact, plan_exact = hwx2anep.build(mul_hwx, mul_man, iova_base=0xDFFE0000)
    parse_anep(blob_exact)
    assert plan_exact["text_addr"] == 0xDFFF8000
    with pytest.raises(ValueError, match="exceeds the 0xe0000000 limit"):
        hwx2anep.build(mul_hwx, mul_man, iova_base=0xDFFE4000)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
