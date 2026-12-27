#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""ABBA x3 host benchmark for the ane-session hot-path reply diet.

Arm A (base): ane-session.c from origin/main — the CALL/CHAIN success
reply is flushed in two pieces (header via replyf's fflush, then payload
plus another fflush) and every CALL with a resident STATE mallocs and
frees the state-carry scratch.
Arm B (new): the worktree ane-session.c — one flush per reply, cached
scratch/wire buffers on the session name.

Both arms are compiled against the same fake DRM node
(test_ane_session_reply.c in serve mode: any argument runs the real
session protocol on stdin/stdout), so the run is host-only: no ANE, no
device. Each run drives the identical command stream (LOADIDX, STATE,
N state-carried CALLs, N wire CALLs, a CHAIN, QUIT) and records per-call
host wall from the driver side. The statistic on both arms is the median
host wall per CALL; runs interleave A B B A | B A A B | A B B A (true
alternating ABBA x3, 12 runs).

Bit-exactness: the full reply streams of both arms are compared after
normalizing only the exec_us timing field in the OK CALL / OK CHAIN
headers — payload bytes must match exactly (0 mismatches), and the
sha256 of each arm's normalized stream must be equal.

Usage: ane_session_reply_abba.py [--calls N]
"""
import argparse
import hashlib
import os
import re
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = Path(os.environ.get("ANE_REPO", HERE.parent))
ANEC = REPO / "fixtures/h14-anec/add/program-0.anec"
TEST_SRC = HERE / "test_ane_session_reply.c"


def _libdrm_cflags():
    try:
        out = subprocess.check_output(
            ["pkg-config", "--cflags", "libdrm"], text=True,
            stderr=subprocess.DEVNULL)
        flags = shlex.split(out)
        if flags:
            return flags
    except (OSError, subprocess.CalledProcessError):
        pass
    return ["-I/usr/include/libdrm"]


SUPPORT = ["ane-run.c", "ane_chain_plan.c", "ane_chain_plan.h",
           "ane_cpu_floor.h", "ane_cpu_affinity.h", "ane_f16_add.h",
           "ane_check_band.h", "ane_timing.h", "ane_input_magic.h",
           "ane_content_key.h"]


def _stage(workdir: Path, session_c: bytes):
    """Copy the test and every quoted-include support file into workdir,
    with the given ane-session.c, so the build is self-contained."""
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "ane-session.c").write_bytes(session_c)
    (workdir / "test_ane_session_reply.c").write_bytes(TEST_SRC.read_bytes())
    for name in SUPPORT:
        (workdir / name).write_bytes((HERE / name).read_bytes())


def build_base(workdir: Path) -> Path:
    """Base arm: ane-session.c extracted from origin/main."""
    src = subprocess.check_output(
        ["git", "-C", str(REPO), "show", "origin/main:tools/ane-session.c"])
    _stage(workdir, src)
    return compile_arm(workdir)


def build_new(workdir: Path) -> Path:
    """New arm: the worktree files as they are."""
    _stage(workdir, (HERE / "ane-session.c").read_bytes())
    return compile_arm(workdir)


def compile_arm(workdir: Path) -> Path:
    libane = [str(REPO / "libane" / f) for f in
              ("ane.c", "ane_m2.c", "ane_v3.c", "ane_sha256.c", "ane_h18res.c")]
    out = workdir / "session-serve"
    cmd = [
        "gcc", "-I" + str(REPO / "libane"), "-I" + str(REPO / "ane/src/uapi/drm"),
        "-Wall", "-Werror", "-Wextra", "-Wdeclaration-after-statement",
        "-O3", "-std=gnu99", *(_libdrm_cflags()),
        "-Wl,--wrap=open,--wrap=ioctl,--wrap=mmap",
        "-Wl,--wrap=fflush,--wrap=vprintf,--wrap=vfprintf",
        "-Wl,--wrap=malloc,--wrap=calloc,--wrap=realloc",
        "-o", str(out),
        str(workdir / "test_ane_session_reply.c"),
        str(workdir / "ane_chain_plan.c"), *libane, "-lm",
    ]
    subprocess.run(cmd, check=True, cwd=str(workdir))
    return out


def run_once(binary: Path, cmds: bytes, labels, in_tile: int,
             out_tile: int, lock: Path):
    """Drive one session command by command (never more than one payload
    in flight, so the pipes cannot deadlock); return (per-call host walls
    us, raw reply bytes)."""
    proc = subprocess.Popen([str(binary), "--lock", str(lock)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    out = bytearray()
    walls = {"call-state": [], "call-wire": [], "chain": []}
    n_state = labels.count("call-state")
    n_wire = labels.count("call-wire")

    def send(b):
        proc.stdin.write(b)
        proc.stdin.flush()

    def readline():
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("session closed early: %r" % bytes(out[-80:]))
        return line

    def reply(sent, *want):
        line = readline()
        if line.split()[:len(want)] != [w.encode() for w in want]:
            raise RuntimeError("%s: reply %r" % (sent, line))
        return line

    def read_payload(sent, n):
        data = proc.stdout.read(n)
        if len(data) != n:
            raise RuntimeError("%s: reply payload closed at %d of %d bytes"
                               % (sent, len(data), n))
        return data

    try:
        send(b"LOADIDX a %s 0 0\n" % str(ANEC).encode())
        out += reply("LOADIDX a", "OK", "LOADIDX", "a")
        send(b"LOADIDX b %s 0 0\n" % str(ANEC).encode())
        out += reply("LOADIDX b", "OK", "LOADIDX", "b")
        send(b"STATE a 0 0 512 1\n" + (0).to_bytes(8, "little"))
        out += reply("STATE a", "OK", "STATE", "a")
        for _ in range(n_state):
            t0 = time.perf_counter()
            send(b"CALL a\n")
            out += reply("CALL a", "OK", "CALL", "a")
            walls["call-state"].append((time.perf_counter() - t0) * 1e6)
        for k in range(n_wire):
            payload = bytes(((k * 131 + i * 7) & 0xff) for i in range(in_tile))
            t0 = time.perf_counter()
            send(b"CALL b\n" + payload)
            out += reply("CALL b", "OK", "CALL", "b")
            out += read_payload("CALL b", out_tile)
            walls["call-wire"].append((time.perf_counter() - t0) * 1e6)
        t0 = time.perf_counter()
        send(b"CHAIN a b\n" + bytes((i * 7) & 0xff for i in range(in_tile)))
        hdr = readline()
        m = re.match(rb"OK CHAIN (\d+) (\d+)", hdr)
        if not m or int(m.group(2)) != out_tile:
            raise RuntimeError("CHAIN a b: reply %r" % hdr)
        out += hdr
        out += read_payload("CHAIN a b", out_tile)
        walls["chain"].append((time.perf_counter() - t0) * 1e6)
        send(b"QUIT\n")
        out += reply("QUIT", "OK", "QUIT")
    finally:
        # refuse paths above can fire while the session is still alive and
        # waiting on stdin; close our end and reap it either way
        try:
            proc.stdin.close()
        except (BrokenPipeError, ValueError):
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
    if proc.returncode != 0:
        raise RuntimeError("session exit %d" % proc.returncode)
    return walls, bytes(out)


def make_cmdfile(path: Path, ncalls: int, in_tile: int):
    """The full command stream in a file: LOADIDX x2, STATE, ncalls
    state-carried CALLs, ncalls wire CALLs, one CHAIN, QUIT."""
    with open(path, "wb") as f:
        f.write(b"LOADIDX a %s 0 0\n" % str(ANEC).encode())
        f.write(b"LOADIDX b %s 0 0\n" % str(ANEC).encode())
        f.write(b"STATE a 0 0 512 1\n" + (0).to_bytes(8, "little"))
        f.write(b"CALL a\n" * ncalls)
        for k in range(ncalls):
            f.write(b"CALL b\n" +
                    bytes(((k * 131 + i * 7) & 0xff) for i in range(in_tile)))
        f.write(b"CHAIN a b\n" +
                bytes((i * 7) & 0xff for i in range(in_tile)))
        f.write(b"QUIT\n")


def run_file_arm(binary: Path, cmdfile: Path, outfile: Path, lock: Path):
    """Run one session over files (no driver in the loop): wall per call
    is pure session-side host cost. Returns (total wall us, reply bytes)."""
    with open(cmdfile, "rb") as fi, open(outfile, "wb") as fo:
        t0 = time.perf_counter()
        rc = subprocess.run([str(binary), "--lock", str(lock)],
                            stdin=fi, stdout=fo).returncode
        t1 = time.perf_counter()
    if rc != 0:
        raise RuntimeError("session exit %d" % rc)
    return (t1 - t0) * 1e6, outfile.read_bytes()


def normalize(stream: bytes) -> bytes:
    """Blank the exec_us field of OK CALL / OK CHAIN headers so the timing
    jitter does not count as a byte difference."""
    return re.sub(rb"(OK CALL \S+ |OK CHAIN )\d+", rb"\1<T>", stream)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--calls", type=int, default=400)
    args = ap.parse_args()
    if args.calls < 1:
        ap.error("--calls must be >= 1: each CALL wall needs a sample")

    tmp = Path(tempfile.mkdtemp(prefix="ane-reply-abba-"))
    (tmp / "base").mkdir(parents=True)
    (tmp / "new").mkdir(parents=True)
    base = build_base(tmp / "base")
    new = build_new(tmp / "new")

    lock = tmp / "lock"
    labels = ["call-state"] * args.calls + ["call-wire"] * args.calls
    in_tile = out_tile = 32768
    pattern = ["A", "B", "B", "A", "B", "A", "A", "B", "A", "B", "B", "A"]
    arms = {"A": base, "B": new}

    # warm both arms (page cache, branch predictors)
    run_once(base, b"", labels, in_tile, out_tile, lock)
    run_once(new, b"", labels, in_tile, out_tile, lock)

    # primary ABBA measurement: session-side host wall over a command file
    cmdfile = tmp / "cmds.bin"
    make_cmdfile(cmdfile, args.calls, in_tile)
    ncmd_calls = 2 * args.calls + 1
    file_results = {"A": [], "B": []}
    file_streams = {"A": None, "B": None}
    for i, arm in enumerate(pattern):
        us, stream = run_file_arm(arms[arm], cmdfile, tmp / ("out-%s.bin" % arm),
                                  lock)
        file_results[arm].append(us / ncmd_calls)
        if file_streams[arm] is None:
            file_streams[arm] = stream
        print("file run %2d arm %s: session host wall/call %8.3f us"
              % (i + 1, arm, us / ncmd_calls))
    fa = statistics.mean(file_results["A"])
    fb = statistics.mean(file_results["B"])
    print()
    print("FILE-ARM ABBA x3 (A B B A | B A A B | A B B A), statistic = mean session host wall per call (us):")
    print("  A runs: %s  mean %.3f us" % (["%.3f" % r for r in file_results["A"]], fa))
    print("  B runs: %s  mean %.3f us" % (["%.3f" % r for r in file_results["B"]], fb))
    print("  delta: %+.3f%% (B vs A)" % ((fb - fa) / fa * 100))
    na, nb = normalize(file_streams["A"]), normalize(file_streams["B"])
    mm = sum(1 for x, y in zip(na, nb) if x != y) + abs(len(na) - len(nb))
    print("  file bit-exactness: %d mismatched bytes, sha256 %s vs %s %s"
          % (mm, hashlib.sha256(na).hexdigest()[:16],
             hashlib.sha256(nb).hexdigest()[:16],
             "IDENTICAL" if mm == 0 else "DIFFER"))

    results = {"A": {k: [] for k in ("call-state", "call-wire", "chain")},
               "B": {k: [] for k in ("call-state", "call-wire", "chain")}}
    streams = {"A": None, "B": None}
    for i, arm in enumerate(pattern):
        walls, stream = run_once(arms[arm], b"", labels, in_tile,
                                 out_tile, lock)
        for k, w in walls.items():
            results[arm][k].append(min(w))
        if streams[arm] is None:
            streams[arm] = stream
        print("run %2d arm %s: min us  state %7.2f  wire %7.2f  chain %7.2f"
              % (i + 1, arm, results[arm]["call-state"][-1],
                 results[arm]["call-wire"][-1], results[arm]["chain"][-1]))

    # direct arm-to-arm bit-exactness: normalized full reply streams
    na, nb = normalize(streams["A"]), normalize(streams["B"])
    mismatches = sum(1 for x, y in zip(na, nb) if x != y) + abs(len(na) - len(nb))
    sha_a, sha_b = hashlib.sha256(na).hexdigest(), hashlib.sha256(nb).hexdigest()

    print()
    print("ABBA x3 (A B B A | B A A B | A B B A), statistic = min host wall per call (us), same on both arms:")
    for kind in ("call-state", "call-wire", "chain"):
        a_mean = statistics.mean(results["A"][kind])
        b_mean = statistics.mean(results["B"][kind])
        print("  %-11s A %7.2f  B %7.2f  delta %+.2f%%   (A runs %s, B runs %s)"
              % (kind, a_mean, b_mean, (b_mean - a_mean) / a_mean * 100,
                 ["%.1f" % r for r in results["A"][kind]],
                 ["%.1f" % r for r in results["B"][kind]]))
    print("bit-exactness: %d mismatched bytes, sha256 A=%s B=%s %s"
          % (mismatches, sha_a[:16], sha_b[:16],
             "IDENTICAL" if mismatches == 0 and sha_a == sha_b else "DIFFER"))
    return 0 if mismatches == 0 and sha_a == sha_b else 1


if __name__ == "__main__":
    sys.exit(main())
