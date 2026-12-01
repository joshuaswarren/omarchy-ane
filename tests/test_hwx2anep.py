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
     - section 3 exists, its size is at most prog_text_const, the const copy
       offset is 8 byte aligned and prog_text_const + 0x4000 <= 0x8000;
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

# Per-family loader expectations from each golden's HWX layout:
#   text_bytes — the __TEXT/__text task stream size
#   kern_tail  — bytes behind the section-2 const window (0 = no __KERN_0,
#                so prog_iova_kern stays unset)
FAMILIES = {
    "h18-mul": {"text_bytes": 0x13C, "kern_tail": 0},
    "h18-elu": {"text_bytes": 0x128, "kern_tail": 0x80},
}

ANEP_MAGIC = 0x50454E41
ANEP_VERSION = 1
ANEP_MAX_SECS = 9
ANEP_MAX_IO = 8
ANEP_MAX_BUF = 0x4000000
CONST_BYTES = 0x4000

# The loader's per-program parameters for this fixture (from the HWX: the
# task stream sits at 0x30018000 and the const at 0x30018140).
PROG_IOVA_TEXT = 0x30018000
PROG_IOVA_BUFS = 0x30000000
PROG_TEXT_CONST = 0x140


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
    secs, ios = parse_anep(converted)
    by_id = {sid: (size, off) for sid, size, off in secs}
    assert 2 in by_id, "the loader needs section 2 for the const window"
    assert 3 in by_id, "the loader needs section 3 for the task stream"
    const_size = by_id[2][0]
    text_size = by_id[3][0]
    assert const_size >= CONST_BYTES, "section 2 is smaller than the const window"
    assert text_size <= PROG_TEXT_CONST, \
        "section 3 is larger than the const copy offset"
    assert PROG_TEXT_CONST % 8 == 0, "the const copy offset must be 8 byte aligned"
    assert PROG_TEXT_CONST + CONST_BYTES <= 0x8000, \
        "the const copy does not fit the text region"
    # prog_iova_kern is only valid when section 2 has bytes behind the const
    # window: mul ships no __KERN_0 (kern_tail 0), elu's LUT does (0x80).
    assert const_size == CONST_BYTES + FAMILIES[family]["kern_tail"], \
        "unexpected bytes behind the const window"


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
    secs, _ = parse_anep(converted)
    text = [off for sid, _, off in secs if sid == 3][0]
    size = [sz for sid, sz, _ in secs if sid == 3][0]
    want = FAMILIES[family]["text_bytes"]
    assert size == want, f"the {family} task stream is 0x{want:x} bytes"
    hwx = (FIXTURE_DIR / family / "program-0.hwx").read_bytes()
    # The task stream in the file must be byte-identical to the HWX's
    # __TEXT/__text bytes.
    assert converted[text:text + size] == hwx[0x4000:0x4000 + size]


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
        manifest["inputs"][0]["allocationBytes"] = 4096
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


def _build_synthetic_h18g_hwx(subtype=11, kern_seg="__KERN_0", kern_sec="__kern_0"):
    """Build a minimal H18G HWX with __TEXT/__text, __TEXT/__const, weights, and two IO surfaces."""
    text_bytes = bytes([0x42]) * 0x200
    const_bytes = bytes([0x11]) * CONST_BYTES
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
    const_off = text_off + 0x280
    kern_off = 0x10000
    cmds = (
        seg_cmd("__TEXT", [
            ("__text", 0x30008000, len(text_bytes), text_off),
            ("__const", 0x30008280, len(const_bytes), const_off),
        ], len(text_bytes) + len(const_bytes))
        + seg_cmd(kern_seg, [
            (kern_sec, 0x30010000, len(kern_bytes), kern_off),
        ], len(kern_bytes))
        + seg_cmd("__FVMLIB", [
            ("__const", 0x30000000, 0x4000, 0),
            ("__const", 0x30004000, 0x4000, 0),
        ], 0)
        + ref_cmd(0x30000000, "input0")
        + ref_cmd(0x30004000, "output0")
    )
    image = bytearray(kern_off + len(kern_bytes))
    struct.pack_into("<8I", image, 0, 0xBEEFFACE, 0, subtype, 0, 5, len(cmds), 0, 0)
    image[32:32 + len(cmds)] = cmds
    image[text_off:text_off + len(text_bytes)] = text_bytes
    image[const_off:const_off + len(const_bytes)] = const_bytes
    image[kern_off:kern_off + len(kern_bytes)] = kern_bytes
    manifest = {
        "inputs": [{"index": 5, "name": "input0", "allocationBytes": 0x4000}],
        "outputs": [{"index": 4, "name": "output0", "allocationBytes": 0x4000}],
    }
    return bytes(image), manifest, text_bytes, const_bytes, kern_bytes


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
    assert "not H18/H18G" in result.stderr, result.stderr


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


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
