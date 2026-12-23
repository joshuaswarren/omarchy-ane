#!/usr/bin/env python3
"""Sample the PMGR DCS and fabric p-state words and the ANE perf_state until the stop file appears.

usage: g3mem-sampler.py <pmgr-misc debugfs dir> <perf_state path> <output file> <stop file> [interval seconds]

Each line: CLOCK_MONOTONIC ns, dcs_ps word, fabric_ps word, perf_state. Reads only; the two debugfs files are the
kernel driver's own read of the p-state registers. The interval defaults to 5 ms; the files are kept open and
re-read from offset 0, so a 0.5 ms interval is reachable.
"""
import os
import sys
import time


def main():
    dbg, perf, out, stop = sys.argv[1:5]
    interval = float(sys.argv[5]) if len(sys.argv) > 5 else 0.005
    fds = [os.open(p, os.O_RDONLY) for p in (dbg + "/dcs_ps", dbg + "/fabric_ps", perf)]
    deadline = time.monotonic() + 300
    lines = []
    n = 0
    while time.monotonic() < deadline:
        words = []
        for fd in fds:
            try:
                words.append(os.pread(fd, 64, 0).decode().strip() or "empty")
            except OSError as error:
                words.append(f"err{error.errno}")
        lines.append(f"{time.monotonic_ns()} {words[0]} {words[1]} {words[2]}\n")
        n += 1
        if n % 64 == 0 and os.path.exists(stop):
            break
        time.sleep(interval)
    with open(out, "w") as sink:
        sink.writelines(lines)
    os.chmod(out, 0o644)


if __name__ == "__main__":
    main()
