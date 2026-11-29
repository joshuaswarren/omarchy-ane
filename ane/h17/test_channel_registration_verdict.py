#!/usr/bin/env python3
"""Self-test for ane/h17/channel_registration_verdict.py.

judge() on a golden registration log -> PASS with the pinned table
sha, then every refusal: verdict FAIL, missing/duplicate/malformed
markers, wrong reservation/prepare/copy lines, channel record and
init-range drift, register-ack nonzero, and out-of-order markers.
Host-run (stdlib only).
"""
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "crv", REPO / "ane/h17/channel_registration_verdict.py")
crv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(crv)


def golden():
    lines = [
        "H17 ALIAS_RESERVATION start=0x10000380000 bytes=0xf50000 "
        "type=IOMMU_RESV_RESERVED",
        "H17 TABLE_PREPARE dm=0x10000380000 ipc=0x100003c0000 "
        "ipc_bytes=0xc441 heap=0x100003d0000 descriptor_bytes=0x180 "
        "sha256=d02b270910104f38d5e543aacb9b32a09135903b899da97f8472"
        "c159c36098ee",
        "H17 TABLE_COPY address=0x100003c0000 bytes=0x800 count=8 "
        "sha256=05e5c12d7e24fc033f6eb0dd246ae4753004375426b0d07c8c2"
        "11fab575e08ae",
    ]
    for index, (name, ctype, source, slots, buf) in enumerate(
            crv.CHANNELS):
        name_hex = name.encode("ascii").ljust(32, b"\0").hex()
        lines.append(f"H17 CHANNEL index={index} name_hex={name_hex} "
                     f"type=0x{ctype:08x} source=0x{source:08x} "
                     f"slots=0x{slots:08x} buffer=0x{buf:016x}")
    for idx, off, size, entries in crv.INITIALIZED:
        lines.append(f"H17 CHANNEL_INIT index={idx} offset=0x{off:x} "
                     f"bytes=0x{size:x} entries=0x{entries:x}")
    lines += [
        "H17 CHANNEL_REGISTER request=0x8042006 scratch3=0xdeadbeef",
        "H17 CHANNEL_REGISTER_ACK value=0",
        "H17 CHANNEL_REGISTER_STOP after ack; no doorbell, IRQ ack "
        "or task",
        "ane_h16 RESULT stage=3 soc=t8140 verdict=PASS "
        "reason=boot-channel-registration",
    ]
    return "\n".join(lines)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    r = crv.judge(golden())
    check("pass", r["rung"] == "PASS")
    check("pass reason",
          r["reason"] == "channel-registration-acknowledged")
    check("channels", r["channel_count"] == 8)
    check("init channels", r["initialized_channels"] ==
          [v[0] for v in crv.INITIALIZED])
    check("sha", r["table_sha256"].startswith("05e5c12d"))

    def fails_with(name, text, needle):
        r = crv.judge(text)
        if r["rung"] == "FAIL" and needle in r["reason"]:
            return
        print(f"{name}: {r}", file=sys.stderr)
        fails.append(name)

    fails_with("verdict fail", golden().replace(
        "verdict=PASS", "verdict=FAIL"), "failure/refusal")
    fails_with("no markers", "nothing", "expected exactly one line")
    fails_with("dup marker", golden() + "\nH17 TABLE_COPY x=1",
               "expected exactly one line")
    fails_with("malformed", golden().replace(
        "bytes=0xf50000", "bytes=lots"), "malformed")
    fails_with("bad reservation", golden().replace(
        "start=0x10000380000", "start=0x10000390000"), "malformed")
    fails_with("bad prepare sha", golden().replace(
        "d02b2709", "00000000"), "malformed")
    fails_with("bad copy count", golden().replace(
        "count=8", "count=7"), "malformed")
    fails_with("channel drift", golden().replace(
        "slots=0x00000008", "slots=0x00000009"), "differs")
    short = golden().splitlines()
    short = [l for l in short
             if "H17 CHANNEL index=3 " not in l]
    fails_with("channel count", "\n".join(short),
               "eight channel records")
    fails_with("init drift", golden().replace(
        "entries=0x8", "entries=0x7"), "differs")
    fails_with("init count", golden().replace(
        "H17 CHANNEL_INIT index=7 offset=0xc000 bytes=0x400 "
        "entries=0x10\n", ""), "four type-0")
    fails_with("ack nonzero", golden().replace(
        "CHANNEL_REGISTER_ACK value=0",
        "CHANNEL_REGISTER_ACK value=-5"), "malformed")
    fails_with("missing stop", golden().replace(
        "H17 CHANNEL_REGISTER_STOP after ack; no doorbell, IRQ ack "
        "or task", "H17 CHANNEL_REGISTER_STOP x"), "malformed")

    # out of order: result line before the channels
    lines = golden().splitlines()
    result = lines.pop()
    lines.insert(4, result)
    fails_with("out of order", "\n".join(lines), "protocol order")

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
