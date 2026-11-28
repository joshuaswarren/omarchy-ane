#!/usr/bin/env python3
"""Self-test for tools/native-macos/hwx_sections.py — the
cross-toolchain HWX differ.

fingerprint() over synthetic subtype-5 HWX files: provenance-
normalized hashing (two files differing only in the PROVENANCE
command and pointer fields hash the same; a section-content
difference does not), task_count, compiler strings. compare() on
JSON-lines inputs. Host-run.
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import struct
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "hs", HERE / "hwx_sections.py")
hs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hs)

PROV = 0x8


def sect_cmd(segname, entries):
    """LC_SEGMENT_64 with (name, addr, size, offset, reloff, nreloc)."""
    body = b""
    for name, addr, size, offset, reloff, nreloc in entries:
        body += struct.pack("<16s16s2Q4I4I", name.encode(),
                            segname.encode(), addr, size, offset, 0,
                            reloff, nreloc, 0, 0, 0, 0)
    return struct.pack("<2I16s4Q4I", 0x19, 72 + len(body),
                       segname.encode().ljust(16, b"\0"),
                       0, 0, 0, 0, 0, 0, len(entries), 0) + body


def task_cmd(task_count):
    body = bytearray(0x840)
    struct.pack_into("<I", body, 0, 4)      # kind-4 task descriptor
    struct.pack_into("<I", body, 0x828, task_count)  # cursor + 0x830
    struct.pack_into("<Q", body, 0x48, 0x1000)       # iova table
    struct.pack_into("<Q", body, 0x58, 0x2000)
    return struct.pack("<2I", 4, 8 + len(body)) + bytes(body)


def hwx(*, prov_text=b"ModuleVersion: 1.2.3, coremlc-version: 9.0 -t h14",
        task_count=3, reloff=0x5000, text_bytes=b"\xAA" * 0x100):
    """A minimal subtype-5 HWX; TEXT section file data follows the
    command table."""
    cmds = []
    text_off = 0x1000
    cmds.append(sect_cmd("__TEXT", [
        ("__text", 0x8000, len(text_bytes), text_off, reloff, 2),
        ("__const", 0x9000, 0x40, text_off + 0x100, 0, 0)]))
    cmds.append(task_cmd(task_count))
    cmds.append(struct.pack("<2I", PROV, 8 + len(prov_text)) + prov_text)
    hdr = struct.pack("<8I", 0xBEEFFACE, 0, 5, 0, len(cmds),
                      sum(len(c) for c in cmds), 0, 0)
    blob = bytearray(text_off + 0x200)
    blob[:len(hdr) + sum(len(c) for c in cmds)] = hdr + b"".join(cmds)
    blob[text_off:text_off + len(text_bytes)] = text_bytes
    blob[text_off + 0x100:text_off + 0x140] = b"\xBB" * 0x40
    return bytes(blob)


def fingerprint_of(tmp, name, data):
    p = tmp / name
    p.write_bytes(data)
    return hs.fingerprint(name.split(".")[0], str(p))


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        a = fingerprint_of(tmp, "a.hwx", hwx())
        b = fingerprint_of(tmp, "b.hwx", hwx(
            prov_text=b"ModuleVersion: 4.5.6, coremlc-version: 11.1 "
                      b"-t h14p", reloff=0x9000))
        c = fingerprint_of(tmp, "c.hwx", hwx(text_bytes=b"\xCC" * 0x100))

        check("task count", a["task_count"] == 3)
        check("prov same norm",
              a["normalized_sha256"] == b["normalized_sha256"])
        check("prov diff sha", a["sha256"] != b["sha256"])
        check("prov strings", a["compiler"].get("ModuleVersion") ==
              "1.2.3" and a["compiler"].get("target") == "h14")
        check("content diff", a["normalized_sha256"] !=
              c["normalized_sha256"])
        check("sections", [s["name"] for s in a["sections"]] ==
              ["__TEXT,__text", "__TEXT,__const"])
        check("sect sha", a["sections"][0]["sha256"] ==
              hashlib.sha256(b"\xAA" * 0x100).hexdigest())

        # compare(): same-norm pair, differing pair, missing label
        fa = tmp / "A.json"
        fa.write_text("\n".join(json.dumps(x) for x in (a, c)) + "\n")
        fb = tmp / "B.json"
        fb.write_text("\n".join(json.dumps(x) for x in (
            dict(b, label="a"), dict(a, label="c"),
            dict(c, label="extra"))) + "\n")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            hs.compare(str(fa), str(fb))
        out = buf.getvalue()
        check("cmp same", "a: SAME" in out)
        check("cmp diff", "c: DIFFERENT" in out)
        check("cmp missing", "extra: missing in A" in out)
        check("cmp count", "same after provenance normalization: 1/3"
              in out)

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
