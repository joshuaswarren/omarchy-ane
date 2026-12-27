#!/usr/bin/env python3
"""Second row of lab entry g3-ane-profile/20261223T1935Z-jw16-chain-list-20.

The 2-member chain add -> matvec (h13 fixtures, two different programs, so the session's list path applies) through
one ane-session binary, in two arms: ANE_SESSION_CHAIN_SERIAL=1 (two SUBMIT ioctls per CHAIN) and unset (one
SUBMIT_BATCH per CHAIN). After every arm run the driver's ring is saved, so the path each arm took is read from the
ring and the time between the two members is split into its parts. Reads and files only; no module, no parameter.

  g3pair.py <ane-session> <fixtures/h13-anec dir> <out dir>
"""
import hashlib
import json
import os
import statistics
import subprocess
import sys
import time

SESS, FIX, OUT = sys.argv[1:4]
ADD = os.path.join(FIX, "add/program-0.anec")
MV = os.path.join(FIX, "matvec/program-0.anec")
TL = "/sys/kernel/debug/ane/ane_timeline"
T = 32768
IN_BYTES = 2 * T            # CHAIN a b wires a's two 32K tiles; b's input port contributes no wire bytes
OUT_BYTES = T + T // 2
CALLS = 40
ORDER = ["serial", "list", "list", "serial"] * 3
CPUS = "2-5"


def run_arm(serial):
    env = dict(os.environ)
    env.pop("ANE_SESSION_CHAIN_SERIAL", None)
    env.pop("ANE_SESSION_CPUS", None)
    env.pop("ANE_PIN_FAST", None)
    if serial:
        env["ANE_SESSION_CHAIN_SERIAL"] = "1"
    # The guard holds the ANE lock and names its fd; the session must inherit that fd or it waits for the lock.
    held = env.get("ANE_LOCK_HELD_FD", "")
    keep = (int(held),) if held.isascii() and held.isdigit() and int(held) > 2 and os.path.exists(f"/proc/self/fd/{held}") else ()
    p = subprocess.Popen(["taskset", "-c", CPUS, SESS], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env,
                         pass_fds=keep)

    def cmd(line, payload=b"", nout=0):
        p.stdin.write(line.encode() + b"\n" + payload)
        p.stdin.flush()
        hdr = p.stdout.readline().decode().strip()
        data = p.stdout.read(nout) if nout else b""
        return hdr, data

    try:
        for c in (f"LOADIDX a {ADD} 0,1 0", f"LOADIDX b {MV} 0 0"):
            hdr, _ = cmd(c)
            if not hdr.startswith("OK"):
                raise RuntimeError(f"{c}: {hdr}")
        hdr, _ = cmd("CHAIN a b", bytes(IN_BYTES), OUT_BYTES)
        if not hdr.startswith("OK CHAIN"):
            raise RuntimeError(hdr)
        t0 = time.monotonic_ns()
        us, wall, digests = [], [], set()
        for _ in range(CALLS):
            w0 = time.perf_counter_ns()
            hdr, out = cmd("CHAIN a b", bytes(IN_BYTES), OUT_BYTES)
            wall.append((time.perf_counter_ns() - w0) / 1e3)
            if not hdr.startswith("OK CHAIN"):
                raise RuntimeError(hdr)
            us.append(int(hdr.split()[2]))
            digests.add(hashlib.sha256(out).hexdigest()[:16])
        t1 = time.monotonic_ns()
    finally:
        try:
            p.stdin.write(b"QUIT\n")
            p.stdin.flush()
        except OSError:
            pass
        p.wait(timeout=10)
    ring = subprocess.run(["sudo", "-n", "cat", TL], capture_output=True, text=True).stdout
    return {"t0": t0, "t1": t1, "exec_us": us, "wall_us": wall, "digests": sorted(digests), "ring": ring}


def ring_rows(text, t0, t1):
    rows = []
    for line in text.splitlines():
        f = line.split()
        if line.startswith("#") or len(f) < 6:
            continue
        seq, sub, start, end, tasks, rc = (int(v) for v in f[:6])
        if t0 <= sub <= t1 and rc == 0:
            rows.append((sub, start, end, tasks))
    return sorted(rows)


def med(v):
    return round(statistics.median(v), 2) if v else None


def main():
    os.makedirs(os.path.join(OUT, "pair"), exist_ok=True)
    legs = []
    for i, arm in enumerate(ORDER, 1):
        r = run_arm(arm == "serial")
        key = f"{i:02d}{arm}"
        with open(os.path.join(OUT, "pair", f"{key}.timeline"), "w") as f:
            f.write(r["ring"])
        rows = ring_rows(r["ring"], r["t0"], r["t1"])
        leg = {"key": key, "arm": arm, "t0": r["t0"], "t1": r["t1"], "exec_us": r["exec_us"], "wall_us": r["wall_us"],
               "digests": r["digests"], "entries": len(rows), "tasks": sorted({x[3] for x in rows})}
        if arm == "serial" and len(rows) == 2 * CALLS:
            a, b = rows[0::2], rows[1::2]
            leg.update(e1=med([(x[2] - x[1]) / 1e3 for x in a]), e2=med([(x[2] - x[1]) / 1e3 for x in b]),
                       d1=med([(x[1] - x[0]) / 1e3 for x in a]), d2=med([(x[1] - x[0]) / 1e3 for x in b]),
                       gap=med([(y[0] - x[2]) / 1e3 for x, y in zip(a, b)]),
                       span=med([(y[2] - x[0]) / 1e3 for x, y in zip(a, b)]))
        elif arm == "list" and len(rows) == CALLS:
            leg.update(dispatch=med([(x[1] - x[0]) / 1e3 for x in rows]), exec=med([(x[2] - x[1]) / 1e3 for x in rows]),
                       span=med([(x[2] - x[0]) / 1e3 for x in rows]))
        leg["exec_us_med"] = med(r["exec_us"])
        leg["wall_us_med"] = med(r["wall_us"])
        legs.append(leg)
        print({k: v for k, v in leg.items() if k not in ("exec_us", "wall_us")}, flush=True)
    with open(os.path.join(OUT, "pair", "legs.json"), "w") as f:
        json.dump(legs, f)

    ser = [l for l in legs if l["arm"] == "serial"]
    lst = [l for l in legs if l["arm"] == "list"]
    digests = sorted({d for l in legs for d in l["digests"]})
    p1 = len(digests) == 1
    p2 = all(l["entries"] == 2 * CALLS for l in ser) and all(l["entries"] == CALLS for l in lst)
    print(f"\nP1 one output digest in all {len(legs)} legs ({digests}): {'PASS' if p1 else 'FAIL'}")
    print(f"P2 path: serial legs two ring entries per CHAIN, list legs one: {'PASS' if p2 else 'FAIL'} "
          f"(serial {[l['entries'] for l in ser]} tasks {[l['tasks'] for l in ser]}; list {[l['entries'] for l in lst]} tasks {[l['tasks'] for l in lst]})")
    if p2:
        e1, e2 = med([l["e1"] for l in ser]), med([l["e2"] for l in ser])
        d1, d2, gap = med([l["d1"] for l in ser]), med([l["d2"] for l in ser]), med([l["gap"] for l in ser])
        disp, ex = med([l["dispatch"] for l in lst]), med([l["exec"] for l in lst])
        print(f"serial, ring us: member 1 start-to-end {e1}, member 2 {e2}; submit-to-start {d1} and {d2}; "
              f"end of member 1 to submit of member 2 {gap}; span {med([l['span'] for l in ser])}")
        print(f"list, ring us: submit-to-start {disp}, start-to-end {ex}, span {med([l['span'] for l in lst])}")
        between_serial = round(gap + d2, 2)
        between_list = round(ex - e1 - e2, 2)
        print(f"end of member 1 to doorbell of member 2: serial {between_serial} us, list {between_list} us; "
              f"a batch removes {round(between_serial - between_list, 2)} us per member boundary")
        print(f"session exec time per CHAIN us: serial {med([l['exec_us_med'] for l in ser])}, list {med([l['exec_us_med'] for l in lst])}; "
              f"pipe round trip seen by python us: serial {med([l['wall_us_med'] for l in ser])}, list {med([l['wall_us_med'] for l in lst])}")
    print("PAIR-DONE")


if __name__ == "__main__":
    main()
