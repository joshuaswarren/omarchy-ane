#!/usr/bin/env python3
"""Self-test for tools/anec_compare.py.

parse_anec on synthetic packages (header fields, alignment, refusals),
compare() section equality + constants containment, public() channel list,
and main() exit codes for equal/differ/unreadable/--constants-equal/--json.
Host-run (no device).
"""
import importlib.util
import io
import json
import struct
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("anec_compare", REPO / "tools/anec_compare.py")
ac = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ac)


def pkg(stream, constants, task_count=3, input_count=2, version=1, first_task=64,
        tiles=None, stream_pad=0):
    stream_size = len(stream) + stream_pad
    content = (stream_size + 63) // 64 * 64 + len(constants)
    head = struct.pack("<QIIQQII", content, first_task, task_count,
                       stream_size, len(constants), input_count, version)
    tiles = tiles or [content // 4] + [0] * 31
    head += struct.pack("<32I", *tiles)
    data = head + b"\0" * (0x1000 - len(head))
    data += stream + b"\0" * (stream_size - len(stream))
    data += b"\0" * ((stream_size + 63) // 64 * 64 - stream_size)
    return data + constants


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)
            print("FAIL", name)
        else:
            print("ok  ", name)

    tiles = [8] + [0] * 31
    tiles[5], tiles[7] = 4, 2
    a = ac.parse_anec(pkg(b"stream-bytes", b"const-data", tiles=tiles))
    check("parse fields", a["task_count"] == 3 and a["input_count"] == 2
          and a["version"] == 1 and a["first_task_bytes"] == 64)
    check("parse shas", a["stream_sha256"] == __import__("hashlib").sha256(b"stream-bytes").hexdigest()
          and a["constants_sha256"] == __import__("hashlib").sha256(b"const-data").hexdigest())
    check("parse tiles", a["tiles"][5] == 4 and a["tiles"][7] == 2)

    for bad, why in ((b"short", "short"), (pkg(b"s", b"c")[:-5], "truncated")):
        try:
            ac.parse_anec(bad)
            check(f"parse refuse {why}", False)
        except ac.AnecError:
            check(f"parse refuse {why}", True)

    # content size mismatch: claim a constant size that breaks the equation
    head = struct.pack("<QIIQQII", 999, 64, 1, 64, 128, 1, 1)
    head += struct.pack("<32I", *([8] + [0] * 31))
    try:
        ac.parse_anec(head + b"\0" * (0x1000 - len(head)) + b"x" * 256)
        check("parse refuse content mismatch", False)
    except ac.AnecError:
        check("parse refuse content mismatch", True)

    pa = ac.parse_anec(pkg(b"S1", b"CCCC", tiles=tiles))
    pb = ac.parse_anec(pkg(b"S1", b"CCCC", tiles=tiles))
    r = ac.compare(pa, pb)
    check("compare identical", all(r[k] for k in
          ("counts_equal", "stream_equal", "constants_equal", "constants_contained", "tiles_equal")))

    pb2 = ac.parse_anec(pkg(b"S2", b"CCCC", tiles=tiles))
    r = ac.compare(pa, pb2)
    check("compare stream differ", r["stream_equal"] is False
          and r["constants_equal"] is True and r["counts_equal"] is True)

    pb3 = ac.parse_anec(pkg(b"S1", b"xxCCCCyy", tiles=tiles))
    r = ac.compare(pa, pb3)
    check("constants contained", r["constants_equal"] is False
          and r["constants_contained"] is True)

    t2 = list(tiles); t2[7] = 9
    pb4 = ac.parse_anec(pkg(b"S1", b"CCCC", tiles=t2))
    check("tiles differ", ac.compare(pa, pb4)["tiles_equal"] is False)

    pa5 = ac.parse_anec(pkg(b"S1", b"CCCC", tiles=tiles, task_count=4))
    r = ac.compare(pa5, pa)
    check("counts differ", r["counts_equal"] is False and r["task_count"] == [4, 3])

    pub = ac.public(pa)
    check("public strips _ keys", not any(k.startswith("_") for k in pub))
    check("public channels", pub["channels_with_tiles"] == [5, 7])

    with tempfile.TemporaryDirectory() as tmp:
        fa, fb = Path(tmp) / "a.anec", Path(tmp) / "b.anec"
        fa.write_bytes(pkg(b"S1", b"CCCC", tiles=tiles))
        fb.write_bytes(pkg(b"S1", b"CCCC", tiles=tiles))
        check("main equal rc0", ac.main([str(fa), str(fb)]) == 0)
        fb.write_bytes(pkg(b"S2", b"CCCC", tiles=tiles))
        check("main differ rc1", ac.main([str(fa), str(fb)]) == 1)
        check("main constants-equal still 0", ac.main([str(fa), str(fb), "--constants-equal"]) == 0)
        fb.write_bytes(pkg(b"S1", b"DDDD", tiles=tiles))
        check("main constants differ rc1", ac.main([str(fa), str(fb), "--constants-equal"]) == 1)
        Path(tmp, "bad.anec").write_bytes(b"tiny")
        check("main unreadable rc2", ac.main([str(fa), str(tmp + "/bad.anec")]) == 2)
        fb.write_bytes(pkg(b"S1", b"CCCC", tiles=tiles))
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = ac.main([str(fa), str(fb), "--json"])
        out = json.loads(buf.getvalue())
        check("main --json", rc == 0 and out["compare"]["counts_equal"] is True
              and out["a"]["task_count"] == 3)

    if fails:
        print(f"{len(fails)} FAILURES")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
