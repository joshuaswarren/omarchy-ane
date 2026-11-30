#!/usr/bin/env python3
"""Self-test for ane/h15/h15-segments.py — ADT segment-ranges check.

Drives the script end-to-end on synthetic ADT blobs: a passing
M6-style layout, then each refusal (no ane node, absent/wrong-size
segment-ranges, remap not vm_base+offset, DATA offset not TEXT
size, TEXT remap not RVBAR, garbage input). Host-run.
"""
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TOOL = REPO / "ane/h15/h15-segments.py"


def node(props, kids):
    out = struct.pack("<II", len(props), len(kids))
    for name, data in props:
        out += name.encode().ljust(32, b"\0")[:32]
        out += struct.pack("<I", len(data))
        out += data + bytes(-len(data) % 4)
    for k in kids:
        out += k
    return out


VM = 0x10000000000          # default RVBAR & ~1
TEXT_SZ, DATA_SZ = 0x4000, 0x1000


def adt(seg=None, ane_name="ane0"):
    props = [("name", (ane_name + "\0").encode())]
    if seg is not None:
        props.append(("segment-ranges", seg))
    return node(
        [("name", b"device-tree\0")],
        [node([("name", b"arm-io\0")], [node(props, [])])])


def good_seg():
    text = struct.pack("<QQQQ", 0x800000000, 0, VM,
                       TEXT_SZ | (1 << 32))
    data = struct.pack("<QQQQ", 0x800000000 + TEXT_SZ, TEXT_SZ,
                       VM + TEXT_SZ, DATA_SZ | (2 << 32))
    return text + data


def run(blob, *argv):
    with tempfile.NamedTemporaryFile(suffix=".bin") as f:
        f.write(blob)
        f.flush()
        return subprocess.run([sys.executable, str(TOOL), f.name, *argv],
                              capture_output=True, text=True)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    # pass: M6-style layout prints both records + fw_seg
    r = run(adt(good_seg()))
    check("pass rc", r.returncode == 0)
    check("pass fw_seg", "fw_seg=800000000:4000,800004000:1000" in r.stdout)
    check("pass records", "record 0:" in r.stdout and "record 1:" in r.stdout)
    check("pass flags", "flags=0x1" in r.stdout)

    # custom rvbar accepted
    r = run(adt(good_seg()), "0x10000000001")
    check("rvbar arg", r.returncode == 0)

    # refusals
    r = run(b"not an adt at all")
    check("garbage", r.returncode != 0 and "not an ADT" in r.stderr)

    r = run(node([("name", b"root\0")], []))
    check("no ane", r.returncode != 0 and "no /arm-io/ane" in r.stderr)

    r = run(adt())
    check("seg absent", r.returncode != 0 and "absent" in r.stderr)

    r = run(adt(b"\0" * 32))
    check("seg short", r.returncode != 0 and "32 bytes" in r.stderr)

    # TEXT remap != RVBAR
    seg = struct.pack("<QQQQ", 0x800000000, 0, VM + 0x1000,
                      TEXT_SZ | (1 << 32))
    seg += struct.pack("<QQQQ", 0x800004000, TEXT_SZ, VM + TEXT_SZ,
                       DATA_SZ | (2 << 32))
    r = run(adt(seg))
    check("rvbar mismatch", r.returncode != 0 and "not the RVBAR" in r.stderr)

    # remap != vm_base + offset (data remap off by a page)
    seg = struct.pack("<QQQQ", 0x800000000, 0, VM, TEXT_SZ | (1 << 32))
    seg += struct.pack("<QQQQ", 0x800004000, TEXT_SZ,
                       VM + TEXT_SZ + 0x1000, DATA_SZ | (2 << 32))
    r = run(adt(seg))
    check("remap mismatch", r.returncode != 0 and
          "vm_base + offset" in r.stderr)

    # DATA offset not behind TEXT
    seg = struct.pack("<QQQQ", 0x800000000, 0, VM, TEXT_SZ | (1 << 32))
    seg += struct.pack("<QQQQ", 0x800004000, TEXT_SZ + 0x1000,
                       VM + TEXT_SZ + 0x1000, DATA_SZ | (2 << 32))
    r = run(adt(seg))
    check("data offset", r.returncode != 0 and
          "not the TEXT size" in r.stderr)

    # 'ane' fallback name accepted
    r = run(adt(good_seg(), ane_name="ane"))
    check("ane fallback", r.returncode == 0)

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
