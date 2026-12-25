#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""Wall-clock A/B of a two-program hetero chain on the M1 family: serial members against one SUBMIT_BATCH list.

Drives tools/ane-session with the two h13-anec fixtures (add, then matvec; distinct programs, the only way the
list path applies). Four configurations, each an ABBA of serial against list:

  chain        CHAIN a b with the input payload every call
  chain+link   the same with the device-side LINK b 0 a out 0 edge
  chainr       one arming CHAIN, then CHAINR (re-execute with the inputs already resident), the decode-loop shape
  chainr+link  the same with the edge

Serial is the session pinned with ANE_SESSION_CHAIN_SERIAL=1; list is the same binary unpinned. Per call the tool
records the session's own exec_us (the ioctl or the member loop) and the wall time of the whole command from the
driver side, so the host share outside the device call is visible. Payload sha256 of every reply is compared
across the two arms of a configuration: a list result that differs from the serial one is refused, not timed.

shortcut: a list-ineligible chain (a repeated program, or a driver without the ioctl) silently runs serial inside the
session and shows as a ratio near 1.0; the session gives no signal for it, so read ratio and device time together.
"""
import argparse
import hashlib
import json
import os
import statistics
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

REPO = Path(os.environ.get("ANE_REPO", Path(__file__).resolve().parent.parent))
ADD = REPO / "fixtures/h13-anec/add/program-0.anec"
MV = REPO / "fixtures/h13-anec/matvec/program-0.anec"
T = 32768
IN_BYTES = 2 * T  # a's two 32K tiles; b's input port contributes no wire bytes (measured on the M1 Max)
PAYLOAD = bytes((i * 7 + 3) & 255 for i in range(IN_BYTES))


@dataclass(frozen=True)
class Cfg:
    reuse: bool
    link: bool

    @property
    def name(self):
        return ("chainr" if self.reuse else "chain") + ("+link" if self.link else "")


CONFIGS = [Cfg(False, False), Cfg(False, True), Cfg(True, False), Cfg(True, True)]
# candidate device-side edges "<dir> <pos>" for LINK b 0 a <dir> <pos>, best first: carry a's output into b's input, else share a's input.
# The session accepts an edge only when the two ports' tile sizes match, which the two fixtures decide.
EDGES = ["out 0", "in 0", "in 1"]


def arm_order(cfg, repeats):
    """The commands one arm sends after loading: one arming CHAIN, then the repeats."""
    return ["CHAIN"] + [("CHAINR" if cfg.reuse else "CHAIN")] * repeats


def schedule(configs, rounds):
    return [(c, m) for c in configs for m in ["serial", "list", "list", "serial"] * rounds]


def _load_pair(p, cmd):
    for line in (f"LOADIDX a {ADD} 0,1 0", f"LOADIDX b {MV} 0 0"):
        hdr, _, _ = cmd(line)
        if not hdr.startswith("OK"):
            raise RuntimeError(f"{line}: {hdr}")


def probe_edges(session_argv, cwd=None):
    """Ask a fresh session about each candidate edge: (first accepted edge or None, {edge: reply})."""
    replies = {}
    for edge in EDGES:
        p = subprocess.Popen(session_argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=cwd or REPO)
        dog = threading.Timer(60, p.kill)
        dog.start()
        try:
            def cmd(line):
                p.stdin.write(line.encode() + b"\n")
                p.stdin.flush()
                return p.stdout.readline().decode().strip(), b"", 0
            _load_pair(p, cmd)
            replies[edge] = cmd(f"LINK b 0 a {edge}")[0]
        finally:
            dog.cancel()
            try:
                p.stdin.write(b"QUIT\n")
                p.stdin.close()
            except (BrokenPipeError, ValueError):
                pass
            p.wait(timeout=10)
    ok = [e for e in EDGES if replies[e].split()[:2] == ["OK", "LINK"]]
    return (ok[0] if ok else None), replies


def run_arm(session_argv, cfg, serial, repeats, cwd=None, hang_s=60, edge="out 0"):
    env = dict(os.environ)
    env.pop("ANE_SESSION_CHAIN_SERIAL", None)
    if serial:
        env["ANE_SESSION_CHAIN_SERIAL"] = "1"
    p = subprocess.Popen(session_argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=cwd or REPO, env=env)
    # a session that stops answering would hold the device lock until the row's cap; kill it so the read returns and the arm is refused
    dog = threading.Timer(hang_s, p.kill)
    dog.start()

    def cmd(line, payload=b""):
        t0 = time.perf_counter()
        p.stdin.write(line.encode() + b"\n" + payload)
        p.stdin.flush()
        hdr = p.stdout.readline().decode().strip()
        w = hdr.split()
        # only a chain reply carries a payload: OK LOADIDX <name> <n_in> <n_out> has a 4th field that is not a length
        if not (w[:1] == ["OK"] and len(w) > 3 and w[1] in ("CHAIN", "CHAINR")):
            return hdr, b"", (time.perf_counter() - t0) * 1e6
        try:
            n = int(w[3])
        except ValueError:
            raise RuntimeError(f"{line}: malformed reply {hdr!r}: payload length is not an integer")
        if n < 0:
            raise RuntimeError(f"{line}: malformed reply {hdr!r}: negative payload length {n}")
        data = p.stdout.read(n)
        if len(data) != n:
            raise RuntimeError(f"{line}: session sent {len(data)} of the {n} payload bytes it promised")
        return hdr, data, (time.perf_counter() - t0) * 1e6

    try:
        _load_pair(p, cmd)
        if cfg.link:
            line = f"LINK b 0 a {edge}"
            hdr, _, _ = cmd(line)
            if not hdr.startswith("OK"):
                raise RuntimeError(f"{line}: {hdr}")
        wall, ex, sha = [], [], []
        for i, verb in enumerate(arm_order(cfg, repeats)):
            line = "CHAIN a b" if verb == "CHAIN" else "CHAINR a b"
            hdr, data, us = cmd(line, PAYLOAD if verb == "CHAIN" else b"")
            w = hdr.split()
            if w[:2] != ["OK", verb]:
                raise RuntimeError(f"{line}: {hdr}")
            if i == 0:
                continue  # the arming call carries first-use costs; every arm discards its first
            wall.append(us)
            try:
                ex.append(int(w[2]))
            except (IndexError, ValueError):
                raise RuntimeError(f"{line}: malformed reply {hdr!r}: exec_us is not an integer")
            sha.append(hashlib.sha256(data).hexdigest()[:16])
    finally:
        dog.cancel()
        try:
            p.stdin.write(b"QUIT\n")
            p.stdin.flush()
        except (BrokenPipeError, ValueError):
            pass
        try:
            p.stdin.close()
        except BrokenPipeError:
            pass
        p.wait(timeout=10)
    return {"wall_us": wall, "exec_us": ex, "sha": sha}


def analyze(results):
    out = {}
    for cfg, arms in results.items():
        if not arms["serial"]["wall_us"] or not arms["list"]["wall_us"]:
            raise ValueError(f"{cfg.name}: an arm recorded no timed calls; a median of nothing is not a ratio")
        shas = set(arms["serial"]["sha"]) | set(arms["list"]["sha"])
        if len(shas) != 1:
            raise ValueError(f"{cfg.name}: serial and list payload digests differ ({sorted(shas)}); not timing a wrong result")
        sw = statistics.median(arms["serial"]["wall_us"])
        lw = statistics.median(arms["list"]["wall_us"])
        se = statistics.median(arms["serial"]["exec_us"])
        le = statistics.median(arms["list"]["exec_us"])
        for name, med in (("serial wall", sw), ("list wall", lw),
                          ("serial exec", se), ("list exec", le)):
            if med <= 0:
                raise ValueError(f"{cfg.name}: {name} median {med} us is not positive;"
                                 " the speedup and host-share ratios are not measurable")
        out[cfg.name] = {
            "n_serial": len(arms["serial"]["wall_us"]), "n_list": len(arms["list"]["wall_us"]),
            "serial_wall_median": sw, "list_wall_median": lw, "wall_speedup": sw / lw,
            "serial_exec_median": se, "list_exec_median": le, "exec_speedup": se / le,
            "host_share_serial": (sw - se) / sw, "host_share_list": (lw - le) / lw, "parity": True,
        }
    return out


def collect(session_argv, configs, repeats, rounds, edge="out 0"):
    acc = {c: {"serial": {"wall_us": [], "exec_us": [], "sha": []}, "list": {"wall_us": [], "exec_us": [], "sha": []}} for c in configs}
    for c, mode in schedule(configs, rounds):
        s = run_arm(session_argv, c, mode == "serial", repeats, edge=edge)
        for k in s:
            acc[c][mode][k].extend(s[k])
        print(f"{c.name:12s} {mode:6s} wall median {statistics.median(s['wall_us']):7.1f} us  exec median {statistics.median(s['exec_us']):7.1f} us", flush=True)
    return acc


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--session", default=str(REPO / "tools/ane-session"))
    ap.add_argument("--repeats", type=int, default=100)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    if a.repeats < 1:
        ap.error("--repeats must be at least 1: the arming call is discarded, so nothing would be timed")
    if a.rounds < 1:
        ap.error("--rounds must be at least 1: a zero-round ABBA has no samples to analyze")
    edge, probe = probe_edges([a.session])
    for e, r in probe.items():
        print(f"LINK probe {e}: {r}", flush=True)
    configs = CONFIGS if edge else [c for c in CONFIGS if not c.link]
    if not edge:
        print("no candidate edge is valid for this program pair: the LINK configurations are not timed", flush=True)
    acc = collect([a.session], configs, a.repeats, a.rounds, edge=edge or "out 0")
    res = analyze(acc)
    for name, r in res.items():
        print(f"== {name}: serial {r['serial_wall_median']:.1f} us wall ({r['serial_exec_median']:.1f} exec), list {r['list_wall_median']:.1f} us wall "
              f"({r['list_exec_median']:.1f} exec): wall speedup {r['wall_speedup']:.3f}x, host share {r['host_share_serial']:.1%} / {r['host_share_list']:.1%}")
    if a.out:
        Path(a.out).write_text(json.dumps({"configs": res, "link_edge": edge, "link_probe": probe,
                                           "raw": {c.name: v for c, v in acc.items()}}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
