#!/usr/bin/env python3
"""Self-test for ane/h18/matvec-check.py — matvec verification helpers.

Deterministic input generator (fp16-exact, never zero), input buffer
layout, the Apple weight-packing unpermute against a hand-computed
permutation, ulp/lane_ok bands, parse_dmesg sequence accounting,
lanes gap detection, and check_call's three refusal paths.
Host-run (stdlib only).
"""
import importlib.util
import struct
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "mvc", REPO / "ane/h18/matvec-check.py")
mvc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mvc)

K, N, SURFACE, BUF = mvc.K, mvc.N, mvc.SURFACE, mvc.OUT_BUF


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    # make_input: fp16-exact values in (-1,1), never 0
    x = mvc.make_input()
    check("input len", len(x) == K)
    check("input fp16-exact", all(
        struct.unpack("<e", struct.pack("<e", v))[0] == v for v in x))
    check("input nonzero", all(v != 0 for v in x))
    check("input range", all(-1 <= v <= 1 for v in x))
    # the zero residue (k=24) is replaced by +1/128
    check("zero slot", x[24] == 1 / 128)

    # input_file: 2*K fp16 then zeros up to SURFACE
    buf = mvc.input_file(x)
    check("buf size", len(buf) == SURFACE)
    check("buf head", struct.unpack("<%de" % K, buf[:2 * K]) == tuple(x))
    check("buf tail zero", not any(buf[2 * K:]))

    # unpermute: hand-check a few lanes against the packing rule
    kernel = struct.pack("<%de" % (K * N),
                         *[float(i % 1000) for i in range(K * N)])
    w = mvc.unpermute(kernel)
    g = min(16, N // 16)
    planes = N // g
    halves = struct.unpack("<%de" % (K * N), kernel[:K * N * 2])
    for n in (0, 1, 15, 16, 255):
        p = n // g
        q = (p % 16) * (planes // 16) + p // 16
        base = q * K * g + n % g
        check(f"unpermute n={n}", all(
            w[n][k] == halves[base + k * g] for k in (0, 1, K - 1)))
    check("unpermute shape", len(w) == N and len(w[0]) == K)

    # ulp bands
    check("ulp zero", mvc.ulp(0) == 2.0 ** -24)
    check("ulp tiny", mvc.ulp(1e-6) == 2.0 ** -24)
    import math
    check("ulp normal", mvc.ulp(1.0) ==
          2.0 ** (math.frexp(1.0)[1] - 11))

    # reference + lane_ok
    ref = mvc.reference([1.0, 2.0, 3.0],
                        [[0.5, 0.5, 0.5], [1.0, 0.0, 0.0]])
    check("reference", ref == [3.0, 1.0])
    ok, err, u = mvc.lane_ok(0.5, 0.5)
    check("lane exact", ok and err == 0.0)
    ok, err, u = mvc.lane_ok(float("inf"), 0.5)
    check("lane inf refused", not ok)
    ok, _, _ = mvc.lane_ok(0.5 + mvc.FLOOR, 0.5)
    check("lane floor edge", ok)

    # parse_dmesg: two calls, one no-finish, out chunks, a gap
    text = "\n".join([
        "ane_h18 prog: call 1/2 finished in 1234 ns",
        "ane_h18 prog: out buf 4 +0x0: 00000001 00000002",
        "ane_h18 prog: out buf 4 +0x8: 00000003 00000004",
        "ane_h18 prog: out buf 5 +0x0: ffffffff",   # other buf ignored
        "ane_h18 prog: call 2/2 gave no finish event",
        "ane_h18 prog: out buf 4 +0x0: 00000009",
    ])
    calls, outs, declared, problems = mvc.parse_dmesg(text, BUF)
    check("declared", declared == 2)
    check("call1", calls[0] == (1234, True))
    check("call2 no-finish", calls[1] == (None, False))
    check("outs1", outs[0] == {0: [1, 2], 8: [3, 4]})
    check("outs2", outs[1] == {0: [9]})
    check("no problems", problems == [])
    # sequence violation flagged
    calls, outs, declared, problems = mvc.parse_dmesg(
        "ane_h18 prog: call 3/2 finished in 1 ns", BUF)
    check("seq problem", len(problems) == 1 and "expected call" in problems[0])
    calls, outs, declared, problems = mvc.parse_dmesg(
        "ane_h18 prog: call 1/2 finished in 1 ns\n"
        "ane_h18 prog: call 2/3 finished in 1 ns", BUF)
    check("total-change problem", any("saw 2/3" in p for p in problems))

    # lanes: contiguous vs gapped chunk map
    check("lanes ok", mvc.lanes({0: [1, 2], 8: [3, 4]}) == [1, 2, 3, 4])
    check("lanes gap", mvc.lanes({0: [1, 2], 12: [3]}) is None)
    check("lanes empty", mvc.lanes({}) == [])

    # check_call: exact lanes pass, each refusal path fires
    ref = [0.5] * N
    words = list(struct.unpack("<%dI" % (SURFACE // 4),
                               struct.pack("<%de" % N, *ref) +
                               bytes(SURFACE - 2 * N)))
    prob, worst, wu = mvc.check_call(words, ref)
    check("check pass", prob is None)
    prob, worst, wu = mvc.check_call(words[:100], ref)
    check("short refused", "need" in prob)
    bad = words[:]
    # lane 0 sits in the low half of word 0; keep lane 1's half intact
    bad[0] = (bad[0] & 0xFFFF0000) | struct.unpack("<H", struct.pack("<e", 99.0))[0]
    prob, worst, wu = mvc.check_call(bad, ref)
    check("lane out refused", "lanes out of band" in prob)
    pad = words[:]
    pad[-1] = 1
    prob, worst, wu = mvc.check_call(pad, ref)
    check("padding refused", "not zero" in prob)

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
