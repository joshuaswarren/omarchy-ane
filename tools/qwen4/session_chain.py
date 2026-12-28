#!/usr/bin/env python3
"""Resident-session driver for the w7d shared-expert MLP chain on jw16 (M1).

A/B partner of ane_loop.py: identical chain (w7d_gc0..3, w7d_uc0..3,
w7d_down program-0..3), identical packing (STRIDE=32 pad), identical
per-round stamps -- but all 12 programs run through ONE ane-session
process via LOADIDX instead of one `ane-run-new` subprocess each. The
delta between the two drivers' wall time is the per-dispatch host
overhead (fork+exec, anec re-parse, __ane_init, file pack/unpack).

Bind positions: the packs expose their runtime input at bind position 0
and output at position 0 -- the same positions ane_loop.py passes as
`--in 0=` / `--out 0=`. The session's CALL wire carries full channel
tiles; their sizes come from each manifest's allocationBytes.

Usage:
    session_chain.py SESSION_BIN BASE [--rounds N] [--save-out DIR]
                     [--stamps FILE]

Prints "pass r: wall X ms device Y ms" lines matching ane_loop.py, then
"ANE-LOOP-DONE". Stamps JSON shape is identical too.
"""
import json
import os
import re
import subprocess
import sys
import time

import numpy as np

STRIDE = 32


def pack(v):
    v = np.asarray(v, dtype="<f2")
    out = np.zeros((v.shape[0] * STRIDE,), dtype="<f2")
    out[: v.shape[0]] = v
    return out.tobytes()


def manifest_tiles(anec_path):
    """(in_tile_bytes, out_tile_bytes) for the anec's runtime ports from
    its sibling manifest.json -- allocationBytes, which is the full
    channel tile the session's wire carries."""
    mdir = os.path.dirname(anec_path)
    manifest = json.load(open(os.path.join(mdir, "manifest.json")))
    # Multi-program packs (w7d_down) carry a programs[] array; find the
    # entry whose file matches, else use the top-level inputs/outputs.
    entry = manifest
    for prog in manifest.get("programs", []):
        if prog.get("file") == os.path.basename(anec_path):
            entry = prog
            break
    in_tile = sum(p["allocationBytes"] for p in entry["inputs"])
    out_tile = sum(p["allocationBytes"] for p in entry["outputs"])
    return in_tile, out_tile


class Session:
    """Pipe driver for ane-session: one line out, one OK/ERR line back,
    plus a raw byte payload on CALL replies."""

    def __init__(self, binary, lock="/var/tmp/ane-run.lock"):
        self.proc = subprocess.Popen(
            [binary, "--lock", lock],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )

    def _line(self):
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("ane-session closed the pipe")
        return line.decode().rstrip("\n")

    def cmd(self, text, payload=None):
        self.proc.stdin.write(text.encode() + b"\n")
        if payload is not None:
            self.proc.stdin.write(payload)
        self.proc.stdin.flush()
        return self._line()

    def lock(self):
        reply = self.cmd("LOCK")
        if reply != "OK LOCK":
            raise RuntimeError(f"LOCK: {reply}")

    def loadidx(self, name, anec, ins, outs):
        reply = self.cmd(f"LOADIDX {name} {anec} {ins} {outs}")
        if not reply.startswith("OK LOADIDX"):
            raise RuntimeError(f"LOADIDX {name}: {reply}")

    def call(self, name, payload, out_bytes):
        reply = self.cmd(f"CALL {name}", payload)
        m = re.match(r"OK CALL (\S+) (\d+)", reply)
        if not m:
            raise RuntimeError(f"CALL {name}: {reply}")
        exec_us = int(m.group(2))
        out = b""
        while len(out) < out_bytes:
            chunk = self.proc.stdout.read(out_bytes - len(out))
            if not chunk:
                raise RuntimeError(f"CALL {name}: short output")
            out += chunk
        return exec_us, out

    def quit(self):
        try:
            self.cmd("QUIT")
        except RuntimeError:
            pass
        self.proc.wait(timeout=10)


def main():
    if len(sys.argv) < 3:
        raise SystemExit(
            "usage: session_chain.py SESSION_BIN BASE [--rounds N] "
            "[--save-out DIR] [--stamps FILE]")
    session_bin = sys.argv[1]
    base = sys.argv[2]
    rounds = 30
    save_out = None
    stamps_file = os.path.join(base, "ane_session_stamps.json")
    i = 3

    def int_opt(name):
        if i + 1 >= len(sys.argv):
            raise SystemExit(f"{name} needs a value")
        try:
            return int(sys.argv[i + 1])
        except ValueError:
            raise SystemExit(
                f"{name} needs an integer, got {sys.argv[i + 1]!r}"
            ) from None

    def str_opt(name):
        if i + 1 >= len(sys.argv) or sys.argv[i + 1].startswith("--"):
            raise SystemExit(f"{name} needs a value")
        return sys.argv[i + 1]

    while i < len(sys.argv):
        if sys.argv[i] == "--rounds":
            rounds = int_opt("--rounds")
            i += 2
        elif sys.argv[i] == "--save-out":
            save_out = str_opt("--save-out")
            i += 2
        elif sys.argv[i] == "--stamps":
            stamps_file = str_opt("--stamps")
            i += 2
        else:
            raise SystemExit(f"bad arg {sys.argv[i]}")
    if rounds < 1:
        raise SystemExit("--rounds must be >= 1: no passes means no stamps")

    x = np.load(base + "/x.npy").astype(np.float16)

    # Same chain as ane_loop.py: gc0-3, uc0-3, down program-0..3.
    chain = [
        (f"gc{c}", f"{base}/w7d_gc{c}/out/program-0.anec", x[c * 512 : (c + 1) * 512])
        for c in range(4)
    ]
    chain += [
        (f"uc{c}", f"{base}/w7d_uc{c}/out/program-0.anec", x[c * 512 : (c + 1) * 512])
        for c in range(4)
    ]
    chain += [
        (f"down{i}", f"{base}/w7d_down/out/program-{i}.anec", x[0:512])
        for i in range(4)
    ]

    sess = Session(session_bin)
    try:
        sess.lock()
        tiles = {}
        for name, anec, _xs in chain:
            sess.loadidx(name, anec, "0", "0")
            tiles[name] = manifest_tiles(anec)

        if save_out:
            os.makedirs(save_out, exist_ok=True)
            for name, _anec, xs in chain:
                in_tile, out_tile = tiles[name]
                _eu, out = sess.call(name, pack(xs), out_tile)
                open(os.path.join(save_out, f"{name}.f16"), "wb").write(out)

        stamps = []
        for r in range(rounds):
            t0 = time.time()
            dev_total = 0.0
            for name, _anec, xs in chain:
                in_tile, out_tile = tiles[name]
                exec_us, _out = sess.call(name, pack(xs), out_tile)
                dev_total += exec_us / 1000.0
            stamps.append(
                (round((time.time() - t0) * 1000, 2), round(dev_total, 3))
            )
            print(
                f"pass {r}: wall {stamps[-1][0]} ms "
                f"device {stamps[-1][1]} ms",
                flush=True,
            )
    finally:
        sess.quit()

    json.dump(stamps, open(stamps_file, "w"))
    print("ANE-LOOP-DONE")


if __name__ == "__main__":
    main()
