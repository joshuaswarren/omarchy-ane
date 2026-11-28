#!/usr/bin/env python3
"""Self-test for tools/anec_compare.py — ANEC section comparator.

Synthetic packages (header + stream + constants) exercise parse_anec's
header checks, compare()'s per-section equality, the constants_contained
subsequence check, public()'s channel list, and every AnecError path.
Host-run (stdlib only).
"""
import hashlib
import importlib.util
import struct
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "anec_compare", REPO / "tools/anec_compare.py")
ac = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ac)


def anec(stream=b"", constants=b"", first_task=0, task_count=0,
         input_count=0, version=1, tiles=None):
    const_off = (len(stream) + 63) // 64 * 64
    content = const_off + len(constants)
    hdr = struct.pack("<QIIQQII", content, first_task, task_count,
                      len(stream), len(constants), input_count, version)
    hdr += b"\0" * (0x28 - len(hdr))
    hdr += struct.pack("<32I", *(tiles or [0] * 32))
    hdr += b"\0" * (0x1000 - len(hdr))
    return hdr + stream + b"\0" * (const_off - len(stream)) + constants


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    def raises(name, fn, frag=""):
        try:
            fn()
            fails.append(f"{name}: no AnecError")
        except ac.AnecError as e:
            if frag and frag not in str(e):
                fails.append(f"{name}: {e!r} lacks {frag!r}")

    # parse_anec on a well-formed package
    stream = bytes(range(256)) * 2            # 512 B
    consts = b"WEIGHTS" * 100                 # 700 B
    tiles = [0] * 32
    tiles[3] = 7
    blob = anec(stream, consts, first_task=0x20, task_count=4,
                input_count=2, version=3, tiles=tiles)
    info = ac.parse_anec(blob)
    check("version", info["version"] == 3)
    check("counts", (info["task_count"], info["first_task_bytes"],
                     info["input_count"]) == (4, 0x20, 2))
    check("sizes", (info["stream_bytes"], info["constant_bytes"]) ==
          (512, 700))
    check("stream sha", info["stream_sha256"] ==
          hashlib.sha256(stream).hexdigest())
    check("const sha", info["constants_sha256"] ==
          hashlib.sha256(consts).hexdigest())
    check("tiles", info["tiles"][3] == 7)
    pub = ac.public(info)
    check("pub channels", pub["channels_with_tiles"] == [3])
    check("pub hides private", not any(k.startswith("_") for k in pub))

    # refusal paths
    raises("short file", lambda: ac.parse_anec(b"x" * 100), "shorter")
    bad = bytearray(anec(b"s" * 128, b"c" * 64))
    struct.pack_into("<Q", bad, 0, 999)      # content wrong
    raises("content mismatch", lambda: ac.parse_anec(bytes(bad)),
           "content size")
    raises("truncated", lambda: ac.parse_anec(anec(b"s" * 128, b"c" * 64)[:-8]),
           "file holds")

    # compare: identical packages
    a = ac.parse_anec(anec(stream, consts, task_count=4, tiles=tiles))
    b = ac.parse_anec(anec(stream, consts, task_count=4, tiles=tiles))
    r = ac.compare(a, b)
    check("equal all", all(r[k] for k in
          ("counts_equal", "stream_equal", "constants_equal",
           "constants_contained", "tiles_equal")))

    # constants_contained: A's consts as a contiguous run inside B's
    big_consts = b"PAD" + consts + b"PAD"
    b2 = ac.parse_anec(anec(stream, big_consts, task_count=4, tiles=tiles))
    r = ac.compare(a, b2)
    check("contained", r["constants_contained"] is True)
    check("not equal", r["constants_equal"] is False)
    check("counts differ", r["counts_equal"] is False)
    r = ac.compare(b2, a)
    check("reverse not contained", r["constants_contained"] is False)

    # differing stream and tiles
    b3 = ac.parse_anec(anec(b"z" * 512, consts, task_count=4,
                            tiles=[9] * 32))
    r = ac.compare(a, b3)
    check("stream differ", r["stream_equal"] is False)
    check("tiles differ", r["tiles_equal"] is False)
    check("tiles[0] ignored", ac.compare(
        a, ac.parse_anec(anec(stream, consts, task_count=4,
                              tiles=[99] + tiles[1:])))["tiles_equal"] is True)

    # end-to-end via main()
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        (t / "a.anec").write_bytes(anec(stream, consts, task_count=4))
        (t / "b.anec").write_bytes(anec(stream, consts, task_count=4))
        check("main equal rc", ac.main(
            [str(t / "a.anec"), str(t / "b.anec")]) == 0)
        (t / "c.anec").write_bytes(anec(b"other" * 40, consts))
        check("main differ rc", ac.main(
            [str(t / "a.anec"), str(t / "c.anec")]) == 1)
        check("main bad rc", ac.main(
            [str(t / "a.anec"), str(t / "missing.anec")]) == 2)

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
