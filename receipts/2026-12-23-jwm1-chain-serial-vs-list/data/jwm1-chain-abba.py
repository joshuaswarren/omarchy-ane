#!/usr/bin/env python3
"""ABBA bench: ane-session CHAIN serial vs exec-list (SUBMIT_BATCH) on t6001.

Hetero chain: add (2x32K in, 32K out) -> matvec (32K in, 32K out),
distinct programs so the list path applies. Optional LINK carries b's
input from a's output in the DART (set LINK=1). Arms:
ANE_SESSION_CHAIN_SERIAL=1 forces the serial member loop; unset lets
the exec-list path post the chain in one SUBMIT_BATCH ioctl. Timing =
exec_us of the OK CHAINR replies. ABBA order, REPEATS per arm.
"""
import os, statistics, subprocess, sys

REPO = os.path.expanduser("~/src/omarchy-ane-g3c")
SESS = os.path.join(REPO, "tools/ane-session")
ADD = os.path.join(REPO, "fixtures/h13-anec/add/program-0.anec")
MV  = os.path.join(REPO, "fixtures/h13-anec/matvec/program-0.anec")
T = 32768
LINK = os.environ.get("LINK") == "1"
REPEATS = int(os.environ.get("REPEATS", "12"))
ROUNDS = int(os.environ.get("ROUNDS", "3"))
# measured on jw16: CHAIN a b demands only a's two 32K tiles on the
# wire (b's LOADIDX input port contributes 0 wire bytes); out = 32K+16K.
IN_BYTES = 2 * T if not LINK else 2 * T
OUT_BYTES = T + T // 2

def run_arm(serial, repeats):
    env = dict(os.environ)
    if serial:
        env["ANE_SESSION_CHAIN_SERIAL"] = "1"
    else:
        env.pop("ANE_SESSION_CHAIN_SERIAL", None)
    p = subprocess.Popen([SESS], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         cwd=REPO, env=env)

    def cmd(line, payload=b"", nout=0):
        p.stdin.write(line.encode() + b"\n" + payload)
        p.stdin.flush()
        hdr = p.stdout.readline().decode().strip()
        data = p.stdout.read(nout) if nout else b""
        return hdr, data

    for c, e in [(f"LOADIDX a {ADD} 0,1 0", None),
                 (f"LOADIDX b {MV} 0 0", None)]:
        h, _ = cmd(c)
        assert h.startswith("OK"), (c, h)
    if LINK:
        h, _ = cmd("LINK b 0 a out 0")
        assert h.startswith("OK"), h

    hdr, _ = cmd("CHAIN a b", bytes(IN_BYTES), OUT_BYTES)
    assert hdr.startswith("OK CHAIN"), hdr

    us = []
    for _ in range(repeats):
        hdr, out = cmd("CHAIN a b", bytes(IN_BYTES), OUT_BYTES)
        assert hdr.startswith("OK CHAIN"), repr(hdr)
        us.append(int(hdr.split()[2]))
    p.stdin.write(b"QUIT\n"); p.stdin.flush(); p.wait(timeout=10)
    return us

results = {}
for arm in (["serial", "list", "list", "serial"] * ROUNDS):
    us = run_arm(arm == "serial", REPEATS)
    results.setdefault(arm, []).extend(us)
    print(f"{arm:6s} n={len(us):3d} median={statistics.median(us):7.1f}us "
          f"min={min(us):6d} max={max(us):6d}", flush=True)

for arm, vals in results.items():
    s = sorted(vals)
    print(f"== {arm}: n={len(vals)} median={statistics.median(vals):.1f}us "
          f"p10={s[len(s)//10]} p90={s[9*len(s)//10]}")
