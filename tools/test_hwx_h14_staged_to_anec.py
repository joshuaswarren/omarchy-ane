#!/usr/bin/env python3
"""Self-test for tools/hwx_h14_staged_to_anec.py: H14 HWX -> ANEC package.

Builds a synthetic H14 HWX (subtype 5, __TEXT/__text task stream, __TEXT/__const,
__FVMLIB allocations, LC 0x40 buffer names, kind-3 tensor descriptors, kind-4
program descriptor with the IOVA array at +0x50 and task count at +0x830) and
checks the emitted ANEC: header fields, tiles[] and layouts[] per bound channel,
the zeroed 16-byte stream prefix, the pad-then-constants tail, plus every
Refuse branch and the --validate byte-diff exit contract.
"""
import json
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TOOL = REPO / "tools/hwx_h14_staged_to_anec.py"

MAGIC, SUBTYPE_H14 = 0xBEEFFACE, 5
TEXT_OFF, CONST_OFF = 0x1000, 0x2000
IOVA_OUT, IOVA_IN = 0x40000, 0x80000  # bufferId 4 (primary output), bufferId 5 (input)


def segment(segname, sections):
    # one LC_SEGMENT_64 per segment name; sections are (sectname, addr, size, off)
    body = bytearray(72 + 80 * len(sections))
    struct.pack_into("<2I16s4Q4I", body, 0, 0x19, len(body),
                     segname.encode(), 0, 0, 0, 0, 0, 0, len(sections), 0)
    for i, (sec, addr, size, off) in enumerate(sections):
        struct.pack_into("<16s16s2Q8I", body, 72 + i * 80,
                         sec.encode(), segname.encode(), addr, size, off,
                         0, 0, 0, 0, 0, 0, 0)
    return bytes(body)


def buffer_ref(address, name):
    # cmd 0x40: u64 address at +0x10, ascii name at +0x18
    return struct.pack("<2I", 0x40, 0x20) + bytes(8) + struct.pack("<Q", address) + name.encode().ljust(8, b"\0")


def tensor(binding, shape, strides, total_bytes, element_code=1):
    body = bytearray(0x78)
    struct.pack_into("<2I", body, 0, 4, 0x78)
    struct.pack_into("<I", body, 8, 3)          # kind 3 = tensor descriptor
    struct.pack_into("<I", body, 0x14, binding)
    struct.pack_into("<I", body, 0x24, element_code)
    struct.pack_into("<4I", body, 0x28, *shape)
    struct.pack_into("<4Q", body, 0x50, *strides)
    struct.pack_into("<Q", body, 0x70, total_bytes)
    return bytes(body)


def descriptor(iovas, task_count):
    body = bytearray(0x840)
    struct.pack_into("<2I", body, 0, 4, 0x840)
    struct.pack_into("<I", body, 8, 4)          # kind 4 = program descriptor
    for i, iova in enumerate(iovas):
        struct.pack_into("<Q", body, 0x50 + i * 0x10, iova)
    struct.pack_into("<I", body, 0x830, task_count)
    return bytes(body)


def task_stream(sizes_words):
    # each record: word0 = words<<16, then words*4 bytes total, 16-aligned advance
    out = bytearray(16)  # the Apple leading frame the converter must zero
    for words in sizes_words:
        start = len(out)
        out += struct.pack("<I", words << 16) + bytes(words * 4 - 4)
        out += bytes((-len(out)) % 16)
    return bytes(out)


def hwx(subtype=SUBTYPE_H14, cmds=(), payloads=None):
    blob = b"".join(cmds)
    data = bytearray(32 + len(blob))
    data[:32] = struct.pack("<8I", MAGIC, 0, subtype, 0, len(cmds), len(blob), 0, 0)
    data[32:] = blob
    for off, content in (payloads or {}).items():
        data += bytes(off - len(data)) + content
    return bytes(data)


STREAM = task_stream([10, 12])
CONST = b"K" * 0x100
OUT_SHAPE, OUT_STRIDES, OUT_BYTES = [1, 1, 8, 4], [0x100, 0x40, 0x8, 0x2], 0x4000
IN_SHAPE, IN_STRIDES, IN_BYTES = [1, 1, 8, 4], [0x80, 0x20, 0x8, 0x2], 0x2000


def base_cmds():
    return [
        segment("__TEXT", [("__text", 0x40000000, len(STREAM), TEXT_OFF),
                           ("__const", 0x40001000, len(CONST), CONST_OFF)]),
        segment("__FVMLIB", [("__b0", IOVA_OUT, OUT_BYTES, 0),
                             ("__b1", IOVA_IN, IN_BYTES, 0)]),
        buffer_ref(IOVA_OUT, "output0"),
        buffer_ref(IOVA_IN, "input0"),
        tensor(2, OUT_SHAPE, OUT_STRIDES, OUT_BYTES),   # binding 2 = output
        tensor(1, IN_SHAPE, IN_STRIDES, IN_BYTES),      # binding 1 = input
        descriptor([IOVA_OUT, IOVA_IN], task_count=2),
    ]


def stage(tmp, cmds=None, payloads=None):
    cmds = base_cmds() if cmds is None else cmds
    payloads = payloads or {TEXT_OFF: STREAM, CONST_OFF: CONST}
    hp, ap = Path(tmp) / "p.hwx", Path(tmp) / "out.anec"
    hp.write_bytes(hwx(cmds=cmds, payloads=payloads))
    return hp, ap


def run(hp, ap, extra=()):
    return subprocess.run([sys.executable, str(TOOL), str(hp), str(ap), *extra],
                          capture_output=True, text=True)


def parse_anec(data):
    fields = {}
    fields["content"] = struct.unpack_from("<Q", data, 0)[0]
    fields["first_task"], fields["task_count"] = struct.unpack_from("<2I", data, 8)
    fields["stream"], fields["const"] = struct.unpack_from("<2Q", data, 0x10)
    fields["inputs"], fields["version"] = struct.unpack_from("<2I", data, 0x20)
    fields["tiles"] = list(struct.unpack_from("<32I", data, 0x28))
    fields["layouts"] = list(struct.unpack_from("<192Q", data, 0xA8))
    return fields


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)
            print("FAIL", name)
        else:
            print("ok  ", name)

    with tempfile.TemporaryDirectory() as tmp:
        hp, ap = stage(tmp)
        r = run(hp, ap)
        check("convert exits clean", r.returncode == 0)
        info = json.loads(r.stdout[:r.stdout.rindex("VALIDATION")] if "VALIDATION" in r.stdout else r.stdout)
        data = ap.read_bytes()
        f = parse_anec(data)
        const_off = (len(STREAM) + 63) & ~63
        content = const_off + len(CONST)
        check("contentSize field", f["content"] == content)
        check("firstTaskBytes/taskCount", f["first_task"] == 40 and f["task_count"] == 2)
        check("streamSize/constantsSize", f["stream"] == len(STREAM) and f["const"] == len(CONST))
        check("inputCount/version", f["inputs"] == 1 and f["version"] == 1)
        check("tiles[0] is content tiles", f["tiles"][0] == -(-content // 0x4000))
        check("tiles[4] output alloc tiles", f["tiles"][4] == OUT_BYTES // 0x4000)
        check("tiles[5] input alloc tiles", f["tiles"][5] == -(-IN_BYTES // 0x4000))
        lay = f["layouts"]
        check("ch4 layout shape+strides", lay[24:30] == OUT_SHAPE + [OUT_STRIDES[1], OUT_STRIDES[2]])
        check("ch5 layout shape+strides", lay[30:36] == IN_SHAPE + [IN_STRIDES[1], IN_STRIDES[2]])
        check("header is 0x1000 then stream", data[0x1000:0x1000 + 16] == bytes(16) and
              data[0x1000:0x1000 + len(STREAM)] == bytes(16) + STREAM[16:])
        check("const lands at padded offset", data[0x1000 + const_off:0x1000 + content] == CONST)
        check("total length", len(data) == 0x1000 + content)
        check("channel 4 is output0", info["channels"]["4"]["role"] == "output" and
              info["channels"]["4"]["name"] == "output0")
        check("channel 5 is input0", info["channels"]["5"]["role"] == "input" and
              info["channels"]["5"]["name"] == "input0")
        check("ambiguity reported for same-size buffers", not info["ambiguities"])

        r = run(hp, ap, extra=("--validate", str(ap)))
        check("--validate byte-identical exits 0", r.returncode == 0 and "byte-identical" in r.stdout)
        Path(tmp, "tampered.anec").write_bytes(bytes([data[0] ^ 1]) + data[1:])
        r = run(hp, ap, extra=("--validate", str(Path(tmp, "tampered.anec"))))
        check("--validate diff exits 1", r.returncode == 1 and "DIFFERS" in r.stdout)

        # refusal branches
        bad = Path(tmp, "bad.hwx")
        bad.write_bytes(bytes(64))
        check("non-HWX magic refuses", run(bad, ap).returncode != 0)
        bad.write_bytes(hwx(subtype=10, cmds=base_cmds()))
        check("non-H14 subtype refuses", run(bad, ap).returncode != 0)
        short_stream = Path(tmp, "short.hwx")
        cmds = [segment("__TEXT", [("__text", 0x40000000, 8, TEXT_OFF),
                                   ("__const", 0x40001000, len(CONST), CONST_OFF)]),
                segment("__FVMLIB", [("__b0", IOVA_OUT, OUT_BYTES, 0)]),
                descriptor([IOVA_OUT], 1)]
        short_stream.write_bytes(hwx(cmds=cmds, payloads={TEXT_OFF: bytes(8), CONST_OFF: CONST}))
        r = run(short_stream, ap)
        check("task stream <16B prefix refuses", r.returncode != 0 and "prefix" in r.stderr + r.stdout)
        # word count under the 10-word task header
        bad_stream = bytearray(STREAM)
        struct.pack_into("<I", bad_stream, 16, 5 << 16)
        short_stream.write_bytes(hwx(cmds=base_cmds(), payloads={TEXT_OFF: bytes(bad_stream), CONST_OFF: CONST}))
        r = run(short_stream, ap)
        check("task words <10 refuses", r.returncode != 0 and "header" in r.stderr + r.stdout)
        # descriptor/stream task count mismatch
        cmds = base_cmds()[:-1] + [descriptor([IOVA_OUT, IOVA_IN], task_count=3)]
        short_stream.write_bytes(hwx(cmds=cmds, payloads={TEXT_OFF: STREAM, CONST_OFF: CONST}))
        r = run(short_stream, ap)
        check("declared vs walked task count refuses", r.returncode != 0 and "tasks" in r.stderr + r.stdout)
        # iova without __FVMLIB allocation
        cmds = base_cmds()
        cmds[1] = segment("__FVMLIB", [("__b0", IOVA_OUT, OUT_BYTES, 0)])
        short_stream.write_bytes(hwx(cmds=cmds, payloads={TEXT_OFF: STREAM, CONST_OFF: CONST}))
        r = run(short_stream, ap)
        check("missing __FVMLIB refuses", r.returncode != 0 and "FVMLIB" in r.stderr + r.stdout)
        # buffers vs tensors count mismatch
        cmds = base_cmds()[:4] + base_cmds()[4:5] + [descriptor([IOVA_OUT, IOVA_IN], task_count=2)]
        short_stream.write_bytes(hwx(cmds=cmds, payloads={TEXT_OFF: STREAM, CONST_OFF: CONST}))
        r = run(short_stream, ap)
        check("buffer/tensor count mismatch refuses", r.returncode != 0 and "tensor descriptors" in r.stderr + r.stdout)
        # no allocation match for a tensor size
        cmds = base_cmds()
        cmds[4] = tensor(2, OUT_SHAPE, OUT_STRIDES, 0x9000)   # output wants 0x9000, FVMLIB has 0x4000
        short_stream.write_bytes(hwx(cmds=cmds, payloads={TEXT_OFF: STREAM, CONST_OFF: CONST}))
        r = run(short_stream, ap)
        check("unmatched allocation refuses", r.returncode != 0 and "no buffer" in r.stderr + r.stdout)
        # same-size buffers raise the ambiguity note
        cmds = base_cmds()
        cmds[1] = segment("__FVMLIB", [("__b0", IOVA_OUT, OUT_BYTES, 0),
                                       ("__b1", IOVA_IN, OUT_BYTES, 0)])
        cmds[5] = tensor(1, IN_SHAPE, IN_STRIDES, OUT_BYTES)
        amb = Path(tmp, "amb.hwx")
        amb.write_bytes(hwx(cmds=cmds, payloads={TEXT_OFF: STREAM, CONST_OFF: CONST}))
        r = run(amb, ap)
        check("same-size buffers flag ambiguity", r.returncode == 0 and
              "heuristic" in json.loads(r.stdout)["ambiguities"][0])

    if fails:
        print(f"{len(fails)} FAILURES")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
