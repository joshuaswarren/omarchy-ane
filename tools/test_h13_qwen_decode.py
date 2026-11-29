#!/usr/bin/env python3
"""Self-test for tools/h13_qwen_decode.py pure functions.

walk() on a synthetic ANEC (register records, channel selects, src/dst
backfill, multi-record tasks), state_pairs matching and refusals, Deferred.
Stages a stub mil-hwx-compiler checkout for the import guard.
Host-run (numpy).
"""
import os
import struct
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

_tmp = tempfile.mkdtemp()
stub = Path(_tmp) / "mc" / "tools"
stub.mkdir(parents=True)
(stub / "h13_run_linux.py").write_text(
    "class LibANEAdapter:\n    pass\n\n"
    "class PreparedProgram:\n"
    "    def send_surface(self): pass\n"
    "    def stage_surface(self): pass\n"
    "    def read_surface(self): pass\n")
os.environ["MIL_HWXC_DIR"] = str(stub.parent)
os.environ["OMARCHY_ANE_NO_PIN"] = "1"

import importlib.util
import numpy as np

spec = importlib.util.spec_from_file_location("h13_qwen_decode", REPO / "tools/h13_qwen_decode.py")
h = importlib.util.module_from_spec(spec)
sys.path.insert(0, str(REPO / "tools"))
spec.loader.exec_module(h)


def anec(tasks, src_count, dst_count, tiles, tsk_pad=0):
    """tasks: list of dicts {sel, regs:{base:val or [vals]}, pad9:bool}.
    First record at offset 0; each record carries next-offset at +28 and
    next-record size at +4 bits 16:24."""
    recs = []
    offsets = []
    sizes = []
    for t in tasks:
        words = [0] * 16
        words[8] = t["sel"]
        words[9] = 3 if t.get("pad9") else 0
        idx = 10 + (1 if t.get("pad9") else 0)
        for base, vals in t.get("regs", {}).items():
            vals = vals if isinstance(vals, list) else [vals]
            words[idx] = ((len(vals) - 1) << 26) | base
            for o, v in enumerate(vals):
                words[idx + 1 + o] = v
            idx += 1 + len(vals)
        while len(words) < idx:
            words.append(0)
        recs.append(words)
    sizes = [len(w) * 4 for w in recs]
    off = 0
    for s in sizes:
        offsets.append(off)
        off += s
    data = bytearray(max(off, 4))
    for i, words in enumerate(recs):
        o = offsets[i]
        struct.pack_into(f"<{len(words)}I", data, o, *words)
        if i + 1 < len(recs):
            struct.pack_into("<I", data, o + 28, offsets[i + 1])
            struct.pack_into("<I", data, o + 4, ((sizes[i + 1] // 4 - 1) & 0x1ff) << 16)
    head = struct.pack("<QIIQQII", 0, sizes[0], len(recs), len(data), 0,
                       src_count, dst_count)
    head += struct.pack("<32I", *tiles)
    return bytes(head) + b"\0" * (0x1000 - len(head)) + bytes(data)


def sel(src_a=0, src_b=0, dst=0):
    return (src_a & 31) | ((src_b & 31) << 6) | ((dst & 31) << 12)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)
            print("FAIL", name)
        else:
            print("ok  ", name)

    tiles = [0] * 32
    for ch in (5, 6, 7, 8):
        tiles[ch] = 4

    # one task: src ch5, dst ch7, explicit reg writes
    a = anec([{"sel": sel(5, 0, 7), "regs": {0x13800: 0x1000, 0x17800: 0x2000}}],
             1, 1, tiles)
    srcs, dsts, tl = h.walk(a)
    check("walk src/dst", srcs == [5] and dsts == [7])
    check("walk tiles passthrough", list(tl) == tiles)

    # sentinel 0x8880 at src reg: ch5 not bound; backfill takes ch5 to srcs
    a = anec([{"sel": sel(5, 0, 7), "regs": {0x13800: 0x8880, 0x17800: 0x2000}}],
             1, 1, tiles)
    srcs, dsts, _ = h.walk(a)
    check("walk sentinel backfill", srcs == [5] and dsts == [7])

    # backfill fills dsts to dst_count first: ch5->dst then ch6->src
    a = anec([{"sel": sel(0, 0, 0), "regs": {}}], 1, 1, tiles)
    srcs, dsts, _ = h.walk(a)
    check("walk backfill dst-first", dsts == [5] and srcs == [6])

    # missing tiles channel skipped: ch8 has tiles, ch4 does not
    tiles2 = list(tiles); tiles2[4] = 0
    a = anec([{"sel": sel(0, 0, 0), "regs": {}}], 2, 1, tiles2)
    srcs, dsts, _ = h.walk(a)
    check("walk skips zero-tile ch", dsts == [5] and srcs == [6, 7])

    # second src channel via 0x13804 and sel bits 6:10
    a = anec([{"sel": sel(5, 6, 7),
               "regs": {0x13800: 0x1000, 0x13804: 0x1000, 0x17800: 0x2000}}],
             2, 1, tiles)
    srcs, dsts, _ = h.walk(a)
    check("walk two srcs", srcs == [5, 6] and dsts == [7])

    # multi-record task: record 2 binds dst ch8
    a = anec([{"sel": sel(5, 0, 7), "regs": {0x13800: 0x1000, 0x17800: 0x2000}},
              {"sel": sel(0, 0, 8), "regs": {0x17800: 0x2000}}],
             1, 2, tiles)
    srcs, dsts, _ = h.walk(a)
    check("walk multi-record", srcs == [5] and dsts == [7, 8])

    # pad9 record (w9&3==3 shifts reg records to idx 11)
    a = anec([{"sel": sel(5, 0, 7), "pad9": True,
               "regs": {0x13800: 0x1000, 0x17800: 0x2000}}],
             1, 1, tiles)
    srcs, dsts, _ = h.walk(a)
    check("walk pad9", srcs == [5] and dsts == [7])

    # channel select below 4 is ignored
    a = anec([{"sel": sel(2, 0, 7), "regs": {0x13800: 0x1000, 0x17800: 0x2000}}],
             1, 1, tiles)
    srcs, dsts, _ = h.walk(a)
    check("walk ch<4 ignored", srcs == [5] and dsts == [7])

    # under-declared counts assert
    try:
        h.walk(anec([{"sel": sel(5, 0, 7), "regs": {0x13800: 0x1000, 0x17800: 0x2000}}],
                    3, 3, tiles))
        check("walk count assert", False)
    except AssertionError:
        check("walk count assert", True)

    # state_pairs: exact single match per state, else Refuse
    pr = {"states": [{"in_port": "s_in", "out_port": "s_out", "in_shape": [2, 3]}]}
    ins = [{"name": "x"}, {"name": "s_in"}, None]
    outs = [{"name": "s_out"}, {"name": "y"}]
    check("state_pairs", h.state_pairs(pr, ins, outs, 0) == [(1, 0, (2, 3))])
    try:
        h.state_pairs(pr, [{"name": "s_in"}, {"name": "s_in"}], outs, 0)
        check("state_pairs dup refuse", False)
    except Exception:
        check("state_pairs dup refuse", True)
    try:
        h.state_pairs(pr, [{"name": "x"}], outs, 1)
        check("state_pairs missing refuse", False)
    except Exception:
        check("state_pairs missing refuse", True)

    d = h.Deferred()
    check("Deferred reshape returns self", d.reshape(1, 2, 3) is d and d.reshape(4) is d)

    if fails:
        print(f"{len(fails)} FAILURES")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
