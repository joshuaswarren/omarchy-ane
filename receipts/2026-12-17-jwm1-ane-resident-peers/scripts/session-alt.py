#!/usr/bin/env python3
"""wG2: drive ane-session with two envelope programs (gu, down) alternating, like a decoder block loop.
usage: session-alt.py SRC_ROOT N  -> prints wall us/pair and a sha256 over every reply's output bytes.
ANE_SESSION_RESIDENT=0/1 is read by the daemon (arm switch)."""
import hashlib
import subprocess
import sys
import time
from pathlib import Path

src = Path(sys.argv[1])
n = int(sys.argv[2])
base = Path.home() / "qwen4-ane"
gu = base / "envpack_guN144/out/program-0.anec"
dn = base / "envpack_downK144/out/program-0.anec"

sys.path.insert(0, str(src / "tools" / "qwen4"))
import ane_direct  # noqa: E402

sizes = {}
for nm, path in (("gu", gu), ("dn", dn)):
    p = ane_direct.Prog(path)
    sizes[nm] = (ane_direct._src_size(p.nn, 0), ane_direct._dst_size(p.nn, 0))
    p.free()

proc = subprocess.Popen([str(src / "tools" / "ane-session")], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
w, r = proc.stdin, proc.stdout


def line():
    return r.readline().decode().strip()


def cmd(s):
    w.write((s + "\n").encode())
    w.flush()
    return line()


for nm, path in (("gu", gu), ("dn", dn)):
    rep = cmd(f"LOADIDX {nm} {path} 0 0")
    assert rep.startswith("OK LOADIDX"), rep

state = 12345


def payload(sz):
    global state
    out = bytearray(sz)
    for i in range(0, sz, 8):
        state = (state * 6364136223846793005 + 1442695040888963407) & (2**64 - 1)
        out[i:i + 8] = state.to_bytes(8, "little")[: min(8, sz - i)]
    return bytes(out)


ins = {nm: payload(sizes[nm][0]) for nm in sizes}
h = hashlib.sha256()


def call(nm):
    w.write(f"CALL {nm}\n".encode())
    w.write(ins[nm])
    w.flush()
    rep = line()
    assert rep.startswith("OK CALL"), rep
    h.update(r.read(sizes[nm][1]))


for _ in range(20):
    call("gu")
    call("dn")
t0 = time.perf_counter()
for _ in range(n):
    call("gu")
    call("dn")
wall = (time.perf_counter() - t0) / n * 1e6
cmd("QUIT")
proc.wait(timeout=10)
print(f"pair_wall_us={wall:.1f} replies_sha256={h.hexdigest()}")
