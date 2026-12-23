#!/usr/bin/env python3
"""Sample, about once per millisecond, the CPU each thread of the running ane-session last ran on.

usage: g3cpu-sampler.py <output file> <stop file> [interval seconds]

Reads /proc only. Each line: CLOCK_MONOTONIC ns, the cur frequency of each cpufreq policy (kHz, comma-joined), then
one `tid:cpu:ticks:state` word per thread of the ane-session process (ticks = utime + stime) and one `P<pid>:cpu:
ticks:state` word for the main thread of its parent (the python driver). Lines are written only while an ane-session
process exists.
"""
import glob
import os
import sys
import time


def stat_fields(path):
    with open(path) as handle:
        text = handle.read()
    rest = text[text.rindex(")") + 2:].split()
    # rest[0] is field 3 (state); utime is field 14, stime 15, processor 39
    return rest[0], int(rest[11]) + int(rest[12]), int(rest[36]), int(rest[1])


def find_session():
    for comm in glob.glob("/proc/[0-9]*/comm"):
        try:
            with open(comm) as handle:
                if handle.read().strip() == "ane-session":
                    return int(comm.split("/")[2])
        except OSError:
            continue
    return None


def main():
    out, stop = sys.argv[1:3]
    interval = float(sys.argv[3]) if len(sys.argv) > 3 else 0.001
    policies = sorted(glob.glob("/sys/devices/system/cpu/cpufreq/policy*/scaling_cur_freq"))
    freq_fds = [os.open(p, os.O_RDONLY) for p in policies]
    deadline = time.monotonic() + 300
    lines = [f"# policies {' '.join(p.split('/')[-2] for p in policies)}\n"]
    pid = None
    parent = None
    tids = []
    n = 0
    while time.monotonic() < deadline:
        n += 1
        if n % 64 == 0 and os.path.exists(stop):
            break
        if pid is None:
            pid = find_session()
            if pid is None:
                time.sleep(0.01)
                continue
            tids = []
        if not tids or n % 128 == 0:
            try:
                tids = sorted(int(t) for t in os.listdir(f"/proc/{pid}/task"))
                parent = stat_fields(f"/proc/{pid}/stat")[3]
            except OSError:
                pid = None
                continue
        words = []
        try:
            for tid in tids:
                state, ticks, cpu, _ = stat_fields(f"/proc/{pid}/task/{tid}/stat")
                words.append(f"{tid}:{cpu}:{ticks}:{state}")
            state, ticks, cpu, _ = stat_fields(f"/proc/{parent}/stat")
            words.append(f"P{parent}:{cpu}:{ticks}:{state}")
        except (OSError, ValueError):
            pid = None
            continue
        freqs = ",".join(os.pread(fd, 32, 0).decode().strip() for fd in freq_fds)
        lines.append(f"{time.monotonic_ns()} {freqs} {' '.join(words)}\n")
        time.sleep(interval)
    with open(out, "w") as sink:
        sink.writelines(lines)


if __name__ == "__main__":
    main()
