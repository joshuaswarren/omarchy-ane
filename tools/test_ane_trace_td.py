#!/usr/bin/env python3
"""Self-test for tools/ane_trace_td.py — trace + census parsers.

read_trace on a synthetic ATD1 blob, per_call's ACK/TD/EVENT/DONE
bucketing incl. stale-nid filtering, take_times interpolation across
multi-index TD jumps, and census's register-stream decode (run and
bitmap writes, kd/src/dst/ne flags). Host-run (stdlib + numpy).
"""
import importlib.util
import struct
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "ane_trace_td", REPO / "tools/ane_trace_td.py")
td = importlib.util.module_from_spec(spec)
spec.loader.exec_module(td)

CALL, ACK, TD, EVENT, GATE, DONE = range(1, 7)


def trace_blob(recs, cap=64, dropped=0, calls=0):
    head = struct.pack("<6I", 0x31445441, 16, cap, len(recs), dropped, calls)
    head += b"\0" * (32 - len(head))
    return head + b"".join(struct.pack("<QIHH", *r) for r in recs)


def anec_blob(stream):
    head = bytearray(0x1000)
    struct.pack_into("<Q", head, 0x10, len(stream))
    return bytes(head) + stream


def task_rec(idx, writes, words_extra=0):
    """One census task record. writes: [(reg_byte_off, [values])] or
    (None, bitmap_mask, base_off) for a bitmap write."""
    tw = [idx & 0xFFFF, 0, 0, 0, 0, 0, 0, 0]  # tw[7]&3 != 3 -> regs at i=8
    for w in writes:
        if len(w) == 2:  # run write: (reg_off, values)
            r, vals = w
            h = (r // 4) | (((len(vals) - 1) & 0x3F) << 15)
            tw += [h] + list(vals)
        else:  # bitmap: (base_off, mask, values)
            r, mask, vals = w
            h = 0x80000000 | (r // 4) | ((mask & 0xFFFF) << 15)
            tw += [h] + list(vals)
    words = len(tw) + words_extra
    tw[0] |= words << 16  # words field = <H at off+2 = upper half of tw[0]
    body = struct.pack("<%dI" % words, *tw, *([0] * words_extra))
    pad = (-len(body)) % 16
    return body + b"\0" * pad


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    # read_trace
    recs = [(1000, 0, CALL, 7), (2000, 0, ACK, 7)]
    with tempfile.NamedTemporaryFile(suffix=".trace") as f:
        f.write(trace_blob(recs, cap=32, dropped=1, calls=9))
        f.flush()
        hdr, out = td.read_trace(f.name)
    check("hdr fields", hdr == dict(cap=32, n=2, dropped=1, calls=9))
    check("recs", out == recs)
    with tempfile.NamedTemporaryFile(suffix=".trace") as f:
        f.write(trace_blob(recs)[:4] + b"BAD!" + trace_blob(recs)[8:])
        f.flush()
        try:
            td.read_trace(f.name)
            fails.append("bad magic not refused")
        except AssertionError:
            pass

    # per_call: two calls, one with stale nids
    nid = 0x12
    recs = [
        (100, 0, CALL, 1), (200, 0, ACK, 1),
        (300, (0x99 << 16) | 3, TD, 1),   # stale nid
        (400, (nid << 16) | 0, TD, 1),
        (500, (nid << 16) | 2, TD, 1),
        (600, 1, EVENT, 1), (700, 0, EVENT, 1),
        (800, 5, DONE, 1), (900, 0, GATE, 1),
        (1000, 0, CALL, 2), (1100, 0, ACK, 2),  # no TD -> dropped
        (1200, 0, CALL, 3),  # no ACK -> dropped
    ]
    cls = td.per_call(recs)
    check("one call kept", len(cls) == 1 and cls[0]["call"] == 1)
    c = cls[0]
    check("ack", c["ack"] == 200)
    check("t_call", c["t_call"] == 100)
    check("own", c["own"] == [(400, 0), (500, 2)])
    check("stale", c["stale"] == [(0x99 << 16) | 3])
    check("fin", c["fin"] == 600)
    check("ev0", c["ev0"] == 700)
    check("done", c["done"] == (800, 5))
    check("gates", c["gates"] == [(900, 0)])

    # take_times: indices 0..3, TD samples at idx 0 (t=400) and idx 3
    # (t=1000) with ack=200 -> evenly spread between samples
    tt = td.take_times({"ack": 200, "own": [(400, 0), (1000, 3)]}, 4)
    import numpy as np
    check("take t0", abs(tt[0] - 0.0002) < 1e-9)        # (400-200)/1e6
    check("take spread", np.allclose(tt, [0.0002, 0.0004, 0.0006, 0.0008]))
    # an out-of-order index does not regress the window; unseen stays nan
    tt = td.take_times({"ack": 0, "own": [(100, 2)]}, 10)
    check("unseen nan", np.isnan(tt[5]))

    # census: one task with dims, ne flag, src+dst ports, kd channel
    stream = task_rec(5, [
        (0x0, [8 | (4 << 16), 0, 0, 32, 16, 16 | (8 << 16), 0, 0]),  # s[0..0x1C]
        (0x3C, [0x100000]),                                       # ne
        (0x1100, [1]),                                            # src on
        (0x1500, [1]),                                            # dst on
        (0x1918, [1]),                                            # kd chan 0 enable
        (0x1998, [100]),                                          # kd chan 0 size
    ])
    stream += b"\0" * 16  # zero-words record is skipped (off += 16)
    with tempfile.NamedTemporaryFile(suffix=".anec") as f:
        f.write(anec_blob(stream))
        f.flush()
        rows = td.census(f.name)
    check("one row", len(rows) == 1)
    r = rows[0]
    check("idx", r["idx"] == 5)
    check("ne", r["ne"] is True)
    check("inC/outC", r["inC"] == 32 and r["outC"] == 16)
    check("outW/outH", r["outW"] == 16 and r["outH"] == 8)
    check("macs", r["macs"] == 32 * 16 * 16 * 8)
    check("kbytes", r["kbytes"] == 100)
    check("sbytes", r["sbytes"] == 32 * 8 * 4 * 2)
    check("dbytes", r["dbytes"] == 16 * 16 * 8 * 2)

    # bitmap register write: mask 0b101 -> regs 0x40, 0x44, 0x48
    stream = task_rec(0, [(0x0, [1, 2, 3, 4, 5, 6, 7, 8]), (0x40, 0b101, [7, 9])])
    with tempfile.NamedTemporaryFile(suffix=".anec") as f:
        f.write(anec_blob(stream))
        f.flush()
        td.census(f.name)  # must not crash

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
