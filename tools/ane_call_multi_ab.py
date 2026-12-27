#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""ABBA x3 host benchmark for the call_multi dispatch marshal.

Arm A (base): the pre-#1057 _call_multi_io -- per call, every input
copied into a fresh bytearray, every output a fresh bytearray + pin,
descs built by list appends, struct.pack + bytearray() for the request,
and a bytes() copy per output.
Arm B (new): the worktree _call_multi_io with a session plan cache --
one reusable request (header + input descs repacked only), pinned
output buffers built once, and inputs pinned in place.

Both arms run against a pure-Python fake dev (pin registers an
address; ioctl writes the xor transform and acks the request), so the
run is host-only: no /dev/accel, no device. The statistic is median
wall per call_multi. Each lap runs four 2-in/2-out steps with equal
total bytes in the homogeneous and heterogeneous traces. Compare both
exact and 64 KiB bucketed plans with the same per-call copy baseline.
Runs interleave A B B A | B A A B | A B B A (12 laps by default).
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

    def pin(self, mem):
        self.mem[id(mem)] = mem
        return id(mem)

    def ioctl(self, fd, nr, buf):
        self.req = buf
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
    """The original per-call copy path."""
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
    return latency, digest, [bytes(m) for m in out_mem]


def masked(req):
    """The request with every pinned pointer zeroed: pins differ between
    arms (different buffer objects), the rest must be byte-identical."""
    req = bytearray(req)
    for i in range(16):
        struct.pack_into("<Q", req, 24 + i * 16 + 8, 0)
    return bytes(req)


def benchmark(trace, laps, bucket_bytes):
    plans = {}
    dev_a, dev_b = FakeDev(), FakeDev()
    times = {"A": [], "B": []}
    reference = {}
    for lap in range(laps):
        who = "ABBABAAB"[lap % 8]
        dev = dev_a if who == "A" else dev_b
        for step, (ins, outs) in enumerate(trace):
            args = (dev, 7, ane_chain.ANE_H18_IOC_CALL_MULTI_IO, 0xBEEF, ins, outs)
            t0 = time.perf_counter()
            if who == "A":
                result = arm_a(*args)
            else:
                result = ane_chain._call_multi_io(*args, plans, bucket_bytes=bucket_bytes)
            times[who].append(time.perf_counter() - t0)
            sample = masked(dev.req), result
            if reference.setdefault(step, sample) != sample:
                raise AssertionError(f"parity failed at step {step}")
            dev_a.mem.clear()
    return statistics.median(times["A"]), statistics.median(times["B"]), len(plans)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--laps", type=int, default=12)
    args = ap.parse_args()
    if args.laps < 2:
        ap.error("--laps needs at least two laps for A/B")
    print(f"io=2in/2out steps=4 mean=496KiB laps={args.laps} host-only")
    for name, sizes in (("homogeneous", (496,) * 4),
                        ("heterogeneous", (484, 500, 492, 508))):
        trace = []
        for step, kib in enumerate(sizes):
            n = kib * 1024
            trace.append(([(5, bytes([step]) * n), (7, b"\x22" * n)],
                          [(4, n), (6, 1 << 16)]))
        for mode, stride in (("exact", None), ("bucketed", 64 * 1024)):
            ma, mb, count = benchmark(trace, args.laps, stride)
            print(f"{name} {mode} plans={count} median/call "
                  f"A copies={ma * 1e3:.3f} ms B plan={mb * 1e3:.3f} ms "
                  f"speedup={ma / mb:.2f}x")
    return 0


if __name__ == "__main__":
    sys.exit(main())
