#!/usr/bin/env python3
"""Self-test for tools/klog_delta.py — the dmesg clock-reset hole.

delta() dropped every post-reset kernel line: the monotonic stamp moves
backward after suspend/resume (or ring slot reuse), t < ts0 was read as
"older than the mark", and the fail-open drop hid exactly the lines the
runner is scanning for (panics, timeouts, recovery failures). Host-run,
no hardware.
"""
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "klog_delta", REPO / "tools/klog_delta.py")
kd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kd)

RESET_LOG = (
    "[    10.500000] pre one\n"
    "[    10.900000] pre two\n"
    "[     3.000000] post-reset oops\n"
    "[     4.000000] post-reset BUG: something\n"
)
TOKEN = "d:10.500000:0"


def main():
    fails = []
    run = lambda cmd: RESET_LOG

    lines = kd.delta(run, TOKEN, False)
    if len(lines) != 4:
        fails.append(f"reset lines dropped: {lines!r}")
    joined = "\n".join(lines)
    for needle in ("post-reset oops", "post-reset BUG"):
        if needle not in joined:
            fails.append(f"missing post-reset line {needle!r}")
    if kd.bad_lines(lines) != lines[2:4]:
        fails.append("bad_lines missed the post-reset failures")

    fwd = ("[    10.500000] a\n[    10.900000] b\n"
           "[    10.900000] c\n[    11.200000] d\n")
    got = kd.delta(lambda cmd: fwd, "d:10.500000:1", False)
    if got != ["[    10.900000] b", "[    10.900000] c", "[    11.200000] d"]:
        fails.append(f"forward flow changed: {got!r}")

    got2 = kd.delta(lambda cmd: fwd, "d:10.900000:2", False)
    if got2 != ["[    11.200000] d"]:
        fails.append(f"pre-run ring content leaked: {got2!r}")

    if fails:
        print("\n".join(fails))
        return 1
    print("klog_delta clock-reset self-test: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
