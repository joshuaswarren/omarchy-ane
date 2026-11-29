#!/usr/bin/env python3
"""Self-test for tools/ane_cold_start.py — the cold-start
benchmark's parsers.

idle_ok's gate (load + PSI), parse_worker/parse_libane/
parse_strace over synthetic logs, and summary's median table over
mixed valid/failed runs. Host-run.
"""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
spec = importlib.util.spec_from_file_location(
    "acs", HERE / "ane_cold_start.py")
acs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(acs)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    # idle_ok
    psi = "some avg10=0.00 avg60=1.00 avg300=2.00 total=1\n" \
          "full avg10=0.00 avg60=0.00 avg300=0.00 total=1\n"
    ok, l1, a10 = acs.idle_ok("0.20 0.30 0.40 1/100 2\n", psi)
    check("idle ok", ok and l1 == 0.20 and a10 == 0.0)
    ok2, _, _ = acs.idle_ok("0.60 0.30 0.40 1/100 2\n", psi)
    check("idle load", not ok2)
    ok3, _, _ = acs.idle_ok("0.20 0.30 0.40 1/100 2\n",
                            psi.replace("avg10=0.00", "avg10=1.50"))
    check("idle psi", not ok3)
    ok4, l4, a4 = acs.idle_ok("garbage\n", "garbage\n")
    check("idle bad", not ok4 and l4 is None and a4 is None)

    # parse_worker
    wtext = "\n".join([
        "[omarchy-ane] timing bundle enc.mlmodelc load 12.5 ms",
        "[omarchy-ane] timing libane seal 3.25 ms",
        "[omarchy-ane] child device factory 1.5 ms",
        "[omarchy-ane] child load program 2 (foo) 7.75 ms",
        "[omarchy-ane] parent open handshake 0.5 ms",
        "noise line",
    ])
    w = acs.parse_worker(wtext)
    check("worker keys", w == {
        "seal:enc.mlmodelc": 12.5, "seal:libane": 3.25,
        "child_dlopen": 1.5, "ane_init:2": 7.75,
        "fork_to_loaded": 0.5})

    # parse_libane
    ltext = "\n".join([
        "LIBANE: TIMING stage=open ms=1.0 bytes=100",
        "LIBANE: TIMING stage=init_total ms=5.0 bytes=100",
        "LIBANE: TIMING stage=exec ms=9.0 bytes=100",
        "LIBANE: TIMING stage=open ms=2.0 bytes=200",
        "LIBANE: TIMING stage=map ms=3.0 bytes=200",
        "LIBANE: TIMING stage=init_total ms=7.0 bytes=200",
    ])
    progs = acs.parse_libane(ltext)
    check("libane n", len(progs) == 2)
    check("libane sum", progs[1]["map"] == 3.0 and
          progs[1]["bytes"] == 200 and progs[1]["open"] == 2.0)
    check("libane exec", "exec" not in progs[0])
    check("libane p0", progs[0]["init_total"] == 5.0)

    # parse_strace
    stext = "\n".join([
        "ioctl(0x5, 0xc0186441, 0xffff0000) = 0 <0.080000>",
        "ioctl(0x5, 0xc0186441, 0xffff0000) = 0 <0.040000>",
        "ioctl(0x5, 0xc0206443, 0xffff0000) = 0 <0.001000>",
        "ioctl(0x5, 0x1234, 0xffff0000) = 0 <0.002000>",
        "mmap(NULL, 2097152, PROT_READ, MAP_SHARED, 5, 0) = 0x7f00 <0.010000>",
        "mmap(NULL, 4096, PROT_READ, MAP_SHARED, 5, 0) = 0x7f00 <0.000100>",
        "mmap(NULL, 4194304, PROT_READ, MAP_PRIVATE, -1, 0) = 0x7f00 <0.005000>",
    ])
    st = acs.parse_strace(stext)
    check("ioctl key", st["ioctl:bo_init"] == [2, 120.0, 80.0])
    check("ioctl submit", st["ioctl:submit"] == [1, 1.0, 1.0])
    check("ioctl unknown", st["ioctl:0x1234"] == [1, 2.0, 2.0])
    check("mmap shared", st["mmap>=1MiB:shared_fd"] == [1, 10.0, 10.0])
    check("mmap small dropped", "mmap>=1MiB:other" in st and
          st["mmap>=1MiB:other"] == [1, 5.0, 5.0])

    # summary
    results = [
        {"rc": 0, "open_ms": 10.0, "release_ms": 1.0,
         "worker": {"seal:x": 2.0},
         "libane": [{"open": 1.0, "bytes": 10},
                    {"open": 3.0, "bytes": 99}],
         "strace": {"ioctl:k": [2, 20.0, 15.0]}},
        {"rc": 1},  # failed run: ignored
        {"rc": 0, "open_ms": 20.0, "release_ms": 2.0,
         "worker": {"seal:x": 4.0},
         "libane": [{"open": 5.0, "bytes": 99}],
         "strace": {"ioctl:k": [4, 40.0, 20.0]}},
    ]
    lines = acs.summary(results).splitlines()
    check("sum header", lines[0] == "stage\tn\tmedian\tmin\tmax")
    table = {l.split("\t")[0]: l.split("\t")[1:]
             for l in lines[1:]}
    check("sum open", table["open_ms"] == ["2", "15.000",
                                           "10.000", "20.000"])
    check("sum worker", table["seal:x"][0] == "2")
    check("sum libane biggest",
          table["libane:open"] == ["2", "4.000", "3.000", "5.000"])
    check("sum strace n", table["strace:ioctl:k:n"] == ["2",
                                                        "3.000",
                                                        "2.000",
                                                        "4.000"])
    check("sum strace ms", table["strace:ioctl:k:ms"][2] == "20.000")

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
