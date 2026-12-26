#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""ABBA x3 host benchmark for the call_multi dispatch marshal.

Arm A (base): the origin/main _call_multi_io -- per call, every input
copied into a fresh bytearray, every output a fresh bytearray + pin,
descs built by list appends, struct.pack + bytearray() for the request,
and a bytes() copy per output.
Arm B (new): the worktree _call_multi_io with a session plan cache --
one reusable request (header + input descs repacked only), pinned
output buffers built once, and inputs pinned in place.

Both arms run against a pure-Python fake dev (pin registers an
address; ioctl writes the xor transform and acks the request), so the
run is host-only: no /dev/accel, no device. The statistic is median
wall per call_multi on a realistic 2-in/2-out io set with ~512KB
surfaces. Runs interleave A B B A | B A A B | A B B A (12 runs).
Parity gate: each arm's request bytes must match modulo the pinned
pointer fields, and the returned outputs must be byte-identical, or
the bench refuses to report a speedup.

Usage: ane_call_multi_ab.py [--laps N]
"""
import argparse
import statistics
import struct
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ane_chain


class FakeDev:
    """The tests' pin/ioctl contract, trimmed to what _call_multi_io uses."""

    def __init__(self):
        self.mem = {}
        self.next_addr = 0x1000

    def pin(self, mem):
        self.next_addr += 0x1000
        self.mem[self.next_addr] = mem
        return self.next_addr

    def ioctl(self, fd, nr, buf):
        (_v, _f, _h, ni, no) = struct.unpack_from("<IIQII", buf, 0)
        ins = [struct.unpack_from("<IIQ", buf, 24 + i * 16)
               for i in range(ni)]
        for i in range(no):
            sid, ln, ptr = struct.unpack_from("<IIQ", buf, 24 + 8 * 16 + i * 16)
            mem = self.mem[ptr]
            src = self.mem[ins[0][2]]
            # The kernel stand-in only needs a checkable mark: the first
            # 64 bytes carry input[0] xor sid, like the tests' transform.
            mark = bytes(b ^ sid for b in src[:min(64, ln)])
            mem[:len(mark)] = mark
        struct.pack_into("<QQ", buf, 280, 4242, 0xDEADBEEF)


def arm_a(dev, fd, nr, handle, inputs, outputs):
    """The origin/main _call_multi_io, verbatim."""
    if not (1 <= len(inputs) <= ane_chain.ANE_H18_RES_MAX_USER_IO
            and 1 <= len(outputs) <= ane_chain.ANE_H18_RES_MAX_USER_IO):
        raise ane_chain.ChainError("call_multi needs 1..%d io surfaces each"
                                   % ane_chain.ANE_H18_RES_MAX_USER_IO)
    in_mem = [bytearray(d) for _sid, d in inputs]
    out_mem = [bytearray(n) for _sid, n in outputs]
    fields = [ane_chain.ANE_H18_RES_ABI_VERSION, 0, handle,
              len(inputs), len(outputs)]
    descs = []
    for (sid, _d), mem in zip(inputs, in_mem):
        descs += [sid, len(mem), dev.pin(mem)]
    descs += [0] * (3 * (ane_chain.ANE_H18_RES_MAX_USER_IO - len(inputs)))
    for (sid, _n), mem in zip(outputs, out_mem):
        descs += [sid, len(mem), dev.pin(mem)]
    descs += [0] * (3 * (ane_chain.ANE_H18_RES_MAX_USER_IO - len(outputs)))
    fields += descs + [0, 0, 0, 0]
    req = bytearray(struct.pack(ane_chain.MULTI_REQ, *fields))
    dev.ioctl(fd, nr, req)
    latency, digest = struct.unpack_from("<QQ", req, 280)
    return latency, digest, [bytes(m) for m in out_mem], req


def masked(req):
    """The request with every pinned pointer zeroed: pins differ between
    arms (different buffer objects), the rest must be byte-identical."""
    req = bytearray(req)
    for i in range(16):
        struct.pack_into("<Q", req, 24 + i * 16 + 8, 0)
    return bytes(req)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--laps", type=int, default=12)
    args = ap.parse_args()
    ins = [(5, b"\x11" * (1 << 19)), (7, b"\x22" * (1 << 19))]
    outs = [(4, 1 << 19), (6, 1 << 16)]
    plans = {}
    dev_a, dev_b = FakeDev(), FakeDev()
    seq = list(("ABBA" + "BAAB" + "ABBA")[:args.laps])
    times = {"A": [], "B": []}
    reqs, res = {}, {}
    for who in seq:
        t0 = time.perf_counter()
        if who == "A":
            lat, dg, out, req = arm_a(dev_a, 7, ane_chain.ANE_H18_IOC_CALL_MULTI_IO,
                                      0xBEEF, ins, outs)
        else:
            lat, dg, out = ane_chain._call_multi_io(
                dev_b, 7, ane_chain.ANE_H18_IOC_CALL_MULTI_IO, 0xBEEF,
                ins, outs, plans)
            req = plans[list(plans)[-1]][0]
        times[who].append(time.perf_counter() - t0)
        reqs[who], res[who] = masked(req), out
    assert reqs["A"] == reqs["B"], "request bytes differ modulo pin addrs"
    assert res["A"] == res["B"], "returned outputs differ"
    ma, mb = statistics.median(times["A"]), statistics.median(times["B"])
    print(f"io=2in/2out surface=512KiB laps={args.laps}")
    print(f"A per-call copies    median {ma * 1e3:.3f} ms")
    print(f"B plan + pin-in-place median {mb * 1e3:.3f} ms")
    print(f"speedup {ma / mb:.2f}x")
    return 0


if __name__ == "__main__":
    sys.exit(main())
