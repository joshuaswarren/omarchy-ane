#!/usr/bin/env python3
"""Sample the PMGR DCS and fabric p-state words and the ANE perf_state every 5 ms until the stop file appears.

usage: g3mem-sampler.py <pmgr-misc debugfs dir> <perf_state path> <output file> <stop file>

Each line: CLOCK_MONOTONIC ns, dcs_ps word, fabric_ps word, perf_state. Reads only; the two debugfs files are the
kernel driver's own read of the p-state registers.
"""
import os
import sys
import time


def read(path):
    try:
        with open(path) as handle:
            return handle.read().strip() or "empty"
    except OSError as error:
        return f"err{error.errno}"


def main():
    dbg, perf, out, stop = sys.argv[1:5]
    deadline = time.monotonic() + 300
    with open(out, "w") as sink:
        while not os.path.exists(stop) and time.monotonic() < deadline:
            sink.write(f"{time.monotonic_ns()} {read(dbg + '/dcs_ps')} {read(dbg + '/fabric_ps')} {read(perf)}\n")
            time.sleep(0.005)
    os.chmod(out, 0o644)


if __name__ == "__main__":
    main()
