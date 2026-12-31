#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Pack, run, and unpack any staged Qwen program using ports.json.

The port table supplies names, directions, strides, channels, and BAR refs.
Inputs and outputs are repeatable named files; --dry packs and validates the
inputs without device access, then prints the flock-protected ane-run command.

Inputs are .npy or raw fp16 files matching each port shape. Outputs default
to <work>/<name>.f16; use --out NAME=FILE to select another destination.
"""

import argparse
import ctypes
import json
import os
import select
import shlex
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ane_run_lock import flock_argv  # noqa: E402
from ane_session_cpus import spawn_mask  # noqa: E402


class Refuse(Exception):
    pass


# --------------------------------------------------------------------------
# Packing
# --------------------------------------------------------------------------

def load_input(path: Path, shape, transpose=False):
    if path.suffix == ".npy":
        arr = np.load(path)
    else:
        arr = np.fromfile(path, dtype=np.float16)
    arr = arr.astype(np.float16).reshape(shape)
    if transpose:
        arr = arr.swapaxes(-1, -2).reshape(shape)
    return arr


def check_strides(shape, strides, nbytes):
    """Refuse strides that overlap or run past a buffer of nbytes.

    A stride only has to clear the extent it indexes: with c == 1 the plane
    stride is never dereferenced past plane 0, so requiring it to hold a
    whole plane refused valid padded layouts. Padding itself is fine; only
    overlap (an inner extent spilling past its own stride) and running past
    the buffer are refused.
    """
    n, c, h, w = shape
    if strides[3] != 2 or any(s % 2 for s in strides) or \
            (h > 1 and strides[2] < 2 * w) or \
            (c > 1 and strides[1] < strides[2] * h) or \
            (n > 1 and strides[0] < strides[1] * c) or \
            (n - 1) * strides[0] + (c - 1) * strides[1] + (h - 1) * strides[2] + 2 * w > nbytes:
        raise Refuse(f"strides {strides} do not hold shape {list(shape)} in {nbytes} B")


def surface_view(buf, shape, strides):
    """The NCHW fp16 view of a surface at the tensor-descriptor byte strides
    [batch, plane, row, element]; refuses strides that overlap or run past
    the buffer."""
    check_strides(shape, strides, buf.nbytes)
    return np.lib.stride_tricks.as_strided(buf, shape=tuple(shape), strides=tuple(strides))


_FAST = {"mod": None, "tried": False}


def _fast_pack():
    """tools/surface_pack (C, bit-identical to the numpy path) unless SURFACE_PACK=0 or it cannot be built."""
    if not _FAST["tried"]:
        _FAST["tried"] = True
        if os.environ.get("SURFACE_PACK", "1") != "0":
            try:
                sys.path.insert(0, str(Path(__file__).resolve().parent))
                import surface_pack
                surface_pack.build()
                _FAST["mod"] = surface_pack
            except Exception:  # no C compiler or no write access to the cache: the numpy path below gives the same bytes
                _FAST["mod"] = None
    return _FAST["mod"]


def _fast_ok(shape, strides):
    """The C code assumes the batch stride is plane count times the plane stride (always so for n = 1)."""
    return shape[0] == 1 or strides[0] == shape[1] * strides[1]


def pack_surface(arr, strides, alloc_bytes):
    """The tensor at the descriptor strides, zero elsewhere in the BO."""
    sp = _fast_pack()
    if sp is not None and _fast_ok(arr.shape, strides):
        check_strides(arr.shape, strides, alloc_bytes)
        surf = np.zeros(alloc_bytes // 2, dtype=np.float16)
        sp.pack_into((ctypes.c_char * surf.nbytes).from_buffer(surf), arr, {"shape": arr.shape, "strides": strides})
        return surf
    surf = np.zeros(alloc_bytes // 2, dtype=np.float16)
    surface_view(surf, arr.shape, strides)[...] = arr
    return surf


def unpack_surface(raw, shape, strides):
    sp = _fast_pack()
    if sp is not None and _fast_ok(shape, strides):
        check_strides(shape, strides, len(raw))
        return sp.unpack(raw, {"shape": shape, "strides": strides})
    return surface_view(np.frombuffer(raw, dtype=np.float16), shape, strides).copy()


def state_runs(shape, strides, tile_bytes):
    """(run_bytes, byte offsets) of the logical elements of a surface: one run
    per row of the innermost dimension, or one run for the whole tensor when
    its rows are contiguous. Everything outside the runs is padding. The
    strides are in bytes; surface_view refuses a table that does not hold the
    shape in the tile."""
    # fp16 elements at a 2 B element stride, rows and planes that do not overlap and fit the tile: surface_view refuses anything else
    surface_view(np.zeros(tile_bytes // 2, dtype=np.float16), shape, strides)
    n, c, h, w = shape
    rows = (np.arange(n, dtype=np.int64)[:, None, None] * strides[0] +
            np.arange(c, dtype=np.int64)[None, :, None] * strides[1] +
            np.arange(h, dtype=np.int64)[None, None, :] * strides[2]).reshape(-1)
    run = 2 * w
    if len(rows) and np.all(np.diff(rows) == run):
        return run * len(rows), rows[:1].astype(np.uint64)
    return run, rows.astype(np.uint64)


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def port_map_from_table(table):
    """Named input/output ports; the scratch entry (BAR slot 3) is checked
    for coverage but never packed or named."""
    ports = table.get("ports")
    if not isinstance(ports, list) or not ports:
        raise Refuse("ports.json must contain a non-empty ports array")
    by_name = {}
    by_slot = {}
    for port in ports:
        name = port.get("name")
        if not name or name in by_name:
            raise Refuse(f"duplicate or empty port name: {name!r}")
        if port.get("direction") not in ("input", "output", "scratch"):
            raise Refuse(f"{name}: invalid direction")
        if port.get("bar_slot") in by_slot:
            raise Refuse(f"multiple ports bind BAR slot {port['bar_slot']}")
        if port["direction"] != "scratch" and port.get("channel") != port.get("buffer_id"):
            raise Refuse(f"{name}: channel and buffer_id disagree")
        by_name[name] = port
        by_slot[port["bar_slot"]] = port
    coverage = table.get("dma_coverage", [])
    coverage_by_slot = {}
    for entry in coverage:
        slot = entry.get("bar_slot")
        if slot in coverage_by_slot:
            raise Refuse(f"duplicate DMA coverage for BAR slot {slot}")
        coverage_by_slot[slot] = entry
    for port in ports:
        slot = port["bar_slot"]
        entry = coverage_by_slot.get(slot)
        if not entry or entry.get("port") != port["name"] or entry.get("buffer_id") != port["buffer_id"]:
            raise Refuse(f"{port['name']}: DMA coverage does not uniquely match its port")
    return {name: port for name, port in by_name.items() if port["direction"] != "scratch"}


def ane_call(anec, ports_path, ports, arrays, work, ane_run, timeout, repeat=1, dry=False):
    """Pack arrays (input name -> tensor) into the port surfaces under work and
    run ane-run once under the device lock. Returns (exit status, ane-run
    stdout+stderr, output name -> unpacked tensor); dry packs, runs nothing
    and returns (0, the locked command, {})."""
    input_args, output_args, output_surfaces = [], [], {}
    for name, port in ports.items():
        if port["direction"] == "input":
            filename = work / f"in-{name}.surface"
            pack_surface(arrays[name].reshape(port["shape"]), port["strides"],
                         port["tile_bytes"]).tofile(filename)
            input_args.extend(["--in", f"{name}={filename}"])
        else:
            filename = work / f"out-{name}.surface"
            filename.unlink(missing_ok=True)
            output_surfaces[name] = filename
            output_args.extend(["--out", f"{name}={filename}"])
    locked = [*flock_argv(), "timeout", str(timeout), ane_run,
              "--anec", str(anec), "--ports", str(ports_path),
              *input_args, *output_args, "--repeat", str(repeat), "--time"]
    if dry:
        return 0, shlex.join(locked), {}
    run = subprocess.run(locked, capture_output=True, text=True)
    outputs = {}
    for name, filename in output_surfaces.items() if run.returncode == 0 else ():
        raw = filename.read_bytes()
        if len(raw) != ports[name]["tile_bytes"]:
            raise Refuse(f"{name}: output bytes do not match tile_bytes")
        outputs[name] = unpack_surface(raw, tuple(ports[name]["shape"]), ports[name]["strides"])
    return run.returncode, run.stdout + run.stderr, outputs


class ResidentSession:
    """One long-lived ane-session process holding the programs open.

    Line protocol with raw surface bytes on the same stream (tools/
    ane-session.c): LOAD/FREE once per configure, then per call CALL with
    the packed input surfaces (pack_surface bytes, ports.json order) and
    the raw output surfaces back; no per-call file pack/unpack. The
    device lock is taken by the session on LOCK/UNLOCK (per call or per
    step, the caller's choice) and is released by the kernel if the
    session dies. A Refuse from LOAD is a pre-device guard (max-progs,
    bo-cap) or table rejection; any CALL failure raises SystemExit with
    the STOP text and the session stderr tail in <work>/failed-ane-run.log,
    like ane_call's failure path.
    """

    def __init__(self, session_bin, work, timeout, lock_path="/var/tmp/ane-run.lock",
                 dev=0):
        self.work = Path(work)
        self.work.mkdir(parents=True, exist_ok=True)
        self.log_path = self.work / "ane-session.log"
        self.log = open(self.log_path, "ab")
        held = os.environ.get("ANE_LOCK_HELD_FD", "")
        keep = (int(held),) if held.isascii() and held.isdigit() and int(held) > 2 and os.path.exists(f"/proc/self/fd/{held}") else ()
        try:
            with spawn_mask():  # ANE_SESSION_CPUS: the session's CPUs, see tools/ane_session_cpus.py
                self.proc = subprocess.Popen(
                    [str(session_bin), "--dev", str(dev), "--lock", str(lock_path)],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log,
                    bufsize=0, pass_fds=keep)
        except BaseException:
            self.log.close()   # no session: nothing will ever close the log
            raise
        self.timeout = timeout
        self.names = []
        self.resident = {}   # name -> {"in": {port names}, "out": {port names}}
        self._plans = {}     # name -> (input signature, pack plan | None)

    def _line(self):
        ready, _, _ = select.select([self.proc.stdout], [], [], self.timeout)
        if not ready:
            self.kill()
            raise SystemExit(f"STOP session: no reply within {self.timeout}s")
        line = self.proc.stdout.readline()
        if not line:
            self.kill()
            raise SystemExit("STOP session: exited early")
        return line.decode(errors="replace").strip()

    def _read(self, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = self.proc.stdout.read(n - len(buf))
            if not chunk:
                self.kill()
                raise SystemExit("STOP session: short output read")
            buf.extend(chunk)
        return bytes(buf)

    def _write_all(self, data):
        """stdin is an unbuffered pipe (bufsize=0): write() may be short."""
        view = memoryview(data)
        while view:
            n = self.proc.stdin.write(view)
            if not n:
                raise BrokenPipeError("session stdin closed")
            view = view[n:]

    def _command(self, text):
        self._write_all((text + "\n").encode())

    def _fail(self, tag, name, detail):
        self.log.flush()
        (self.work / "failed-ane-run.log").write_text(
            f"{tag} {name}: {detail}\n" +
            self.log_path.read_text(errors="replace")[-4000:])
        raise SystemExit(f"STOP {tag} {name}: {detail}")

    def ping(self):
        self._command("PING")
        if self._line() != "OK PONG":
            self._fail("PING", "", "bad reply")

    def load(self, name, anec, ports_path):
        self._command(f"LOAD {name} {anec} {ports_path}")
        line = self._line()
        if not line.startswith("OK LOAD "):
            raise Refuse(f"{name}: session refused LOAD: {line}")
        parts = line.split()
        if len(parts) != 5:
            raise Refuse(f"{name}: malformed LOAD reply: {line}")
        n_in, n_out = parts[3], parts[4]
        self.names.append(name)
        return int(n_in), int(n_out)

    def free(self, name):
        self._command(f"FREE {name}")
        line = self._line()
        if not line.startswith("OK FREE "):
            raise Refuse(f"{name}: session refused FREE: {line}")
        self.names.remove(name)
        self.resident.pop(name, None)
        self._plans.pop(name, None)

    def states(self, name, ports, pairs):
        """Keep the (in_port, out_port) state pairs of a LOADed program inside
        the session. Each pair must agree in shape, strides, surface_bytes
        and tile_bytes, or this refuses before anything is sent. The session
        copies only the logical elements (the runs below) of the output into
        the state after every CALL, so the input surface is zeros plus the
        tensor, as pack_surface builds it; the device's bytes outside the
        runs never reach the next input."""
        ins = [n for n, p in ports.items() if p["direction"] == "input"]
        outs = [n for n, p in ports.items() if p["direction"] == "output"]
        for in_port, out_port in pairs:
            if in_port not in ins or out_port not in outs:
                raise Refuse(f"{name}: state pair {in_port}->{out_port} is not an input and an output of the table")
            a, b = ports[in_port], ports[out_port]
            for key in ("shape", "strides", "surface_bytes", "tile_bytes"):
                if a[key] != b[key]:
                    raise Refuse(f"{name}: state pair {in_port}->{out_port} differs in {key}: {a[key]} vs {b[key]}")
            for side, spec in ((in_port, a), (out_port, b)):
                if spec.get("dtype") not in ("fp16", "float16", "f16"):
                    raise Refuse(f"{name}: state port {side} has dtype {spec.get('dtype')!r}, the carry is for fp16 only")
            if in_port in self.resident.get(name, {}).get("in", ()) or out_port in self.resident.get(name, {}).get("out", ()):
                raise Refuse(f"{name}: state pair {in_port}->{out_port} is already resident")
            run_bytes, offsets = state_runs(a["shape"], a["strides"], a["tile_bytes"])
            self._command(f"STATE {name} {ins.index(in_port)} {outs.index(out_port)} {run_bytes} {len(offsets)}")
            self._write_all(offsets.astype("<u8").tobytes())
            line = self._line()
            if line != f"OK STATE {name}":
                raise Refuse(f"{name}: session refused STATE {in_port}->{out_port}: {line}")
            res = self.resident.setdefault(name, {"in": set(), "out": set()})
            res["in"].add(in_port)
            res["out"].add(out_port)

    def reset_states(self):
        """Zero every resident state of every program (the start of a prompt)."""
        self._command("RESET")
        if self._line() != "OK RESET":
            self._fail("RESET", "", "bad reply")

    def lock(self):
        self._command("LOCK")
        if self._line() != "OK LOCK":
            self._fail("LOCK", "", "bad reply")

    def unlock(self):
        self._command("UNLOCK")
        if self._line() != "OK UNLOCK":
            self._fail("UNLOCK", "", "bad reply")

    def call(self, name, ports, arrays):
        """Pack arrays into the CALL payload; returns (outputs, exec_ms)."""
        res = self.resident.get(name, {"in": (), "out": ()})
        ins = [(n, p) for n, p in ports.items() if p["direction"] == "input" and n not in res["in"]]
        outs = [(n, p) for n, p in ports.items() if p["direction"] == "output" and n not in res["out"]]
        payload = self._payload(name, ins, arrays)
        self._command(f"CALL {name}")
        self._write_all(payload)
        line = self._line()
        if not line.startswith("OK CALL "):
            self._fail("CALL", name, line)
        parts = line.split()
        if len(parts) != 4 or parts[2] != name:
            self._fail("CALL", name, f"bad reply {line!r}")
        raw = memoryview(self._read(sum(p["tile_bytes"] for _, p in outs)))
        outputs, off = {}, 0
        for n, p in outs:
            size = p["tile_bytes"]
            outputs[n] = unpack_surface(raw[off:off + size],
                                        tuple(p["shape"]), p["strides"])
            off += size
        return outputs, int(parts[3]) / 1000.0

    def _payload(self, name, ins, arrays):
        """The CALL payload: every input packed into one persistent buffer.

        The old path zeroed a fresh surface per port, packed into it, copied
        it to bytes and joined the copies -- a zeroed alloc plus three copies
        per port per call. The plan packs each port straight into its slice
        of one bytearray: the C packer only writes the valid lanes, so the
        pads keep their zero-fill from the buffer's first allocation and the
        payload bytes are identical."""
        # The plan bakes each port's shape and strides into its pack job, so the
        # signature must cover them: same name and size with a different layout
        # (e.g. after a reload) would otherwise silently reuse a stale plan.
        sig = tuple(
            (n, p["tile_bytes"], tuple(p["shape"]), tuple(p["strides"]))
            for n, p in ins
        )
        cached = self._plans.get(name)
        if cached is None or cached[0] != sig:
            cached = (sig, self._build_plan(ins))
            self._plans[name] = cached
        plan = cached[1]
        if plan is None:
            return b"".join(
                pack_surface(arrays[n].reshape(p["shape"]), p["strides"],
                             p["tile_bytes"]).tobytes() for n, p in ins)
        buf, jobs = plan
        sp = _fast_pack()
        view = memoryview(buf)
        for n, sl, pdict, shape in jobs:
            sp.pack_into(view[sl], arrays[n].reshape(shape), pdict)
        return buf

    def _build_plan(self, ins):
        """(bytearray, jobs) packing `ins` into one buffer, or None when a
        port cannot take the ctypes fast path."""
        sp = _fast_pack()
        if sp is None:
            return None
        buf = bytearray(sum(p["tile_bytes"] for _, p in ins))
        jobs, off = [], 0
        for n, p in ins:
            shape = tuple(p["shape"])
            if not _fast_ok(shape, p["strides"]):
                return None
            check_strides(shape, p["strides"], p["tile_bytes"])
            jobs.append((n, slice(off, off + p["tile_bytes"]),
                         {"shape": shape, "strides": p["strides"]}, shape))
            off += p["tile_bytes"]
        return buf, jobs

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()

    def close(self):
        """QUIT; the exit status reports any failed CALL."""
        if self.proc.poll() is None:
            try:
                self._command("QUIT")
                self._line()
            except (SystemExit, BrokenPipeError, OSError):
                pass
            self.proc.stdin.close()
            rc = self.proc.wait(timeout=30)
            self.log.close()
            return rc
        self.log.close()
        return self.proc.returncode


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--prog", required=True, help="prog_NNN")
    ap.add_argument("--ports", help="per-program ports.json")
    ap.add_argument("--anec-dir", default="/var/tmp/qwen-real-anec-h14")
    ap.add_argument("--in", dest="ins", action="append", default=[], metavar="NAME=FILE")
    ap.add_argument("--out", dest="outs", action="append", default=[], metavar="NAME=FILE")
    ap.add_argument("--golden", action="append", default=[], metavar="NAME=FILE")
    ap.add_argument("--transpose", action="append", default=[])
    ap.add_argument("--work", default=None)
    ap.add_argument("--ane-run", default="/var/tmp/inst/tools/ane-run")
    ap.add_argument("--dry", action="store_true", help="pack inputs, validate, and print the locked command")
    ap.add_argument("--pack-only", action="store_true")
    ap.add_argument("--timeout", type=int, default=60, help="per-invocation deadline, seconds")
    ap.add_argument("--repeat", type=int, default=1)
    args = ap.parse_args(argv)
    if args.repeat < 1:
        raise Refuse("--repeat must be positive")
    anec_dir = Path(args.anec_dir) / args.prog
    anec = anec_dir / "program-0.anec"
    ports_path = Path(args.ports) if args.ports else anec_dir / "ports.json"
    table = json.loads(ports_path.read_text())
    if table.get("program") != args.prog:
        raise Refuse(f"{ports_path}: expected program {args.prog}, found {table.get('program')}")
    ports = port_map_from_table(table)
    if table.get("exceptions"):
        raise Refuse("unresolved DMA coverage: " + "; ".join(table["exceptions"]))
    inputs = {n: p for n, p in ports.items() if p["direction"] == "input"}
    outputs = {n: p for n, p in ports.items() if p["direction"] == "output"}
    if not anec.is_file():
        raise Refuse(f"missing ANEC for {args.prog}")

    def parse_named(specs, available, flag):
        result = {}
        for spec in specs:
            name, sep, filename = spec.partition("=")
            if not sep and flag == "out" and len(available) == 1 and not result:
                name, filename = next(iter(available)), spec
            elif not sep or not name or not filename:
                raise Refuse(f"--{flag} expects NAME=FILE")
            if name not in available or name in result:
                raise Refuse(f"--{flag}: unknown or duplicate port {name!r}")
            result[name] = Path(filename)
        return result

    input_files = parse_named(args.ins, inputs, "in")
    if set(input_files) != set(inputs):
        raise Refuse(f"missing inputs: {sorted(set(inputs) - set(input_files))}")
    output_files = parse_named(args.outs, outputs, "out")
    golden_files = parse_named(args.golden, outputs, "golden")
    work = Path(args.work or f"/var/tmp/qwen-run/{args.prog}")
    work.mkdir(parents=True, exist_ok=True)
    arrays = {name: load_input(input_files[name], tuple(port["shape"]), name in args.transpose)
              for name, port in inputs.items()}
    print("ports:")
    for name, port in ports.items():
        print(f"  {name}: {port['direction']} slot{port['bar_slot']} bufferId={port['buffer_id']} channel={port['channel']} shape={port['shape']}")
    for ambiguity in table.get("ambiguities", []):
        print(f"WARNING unresolved port identity: {ambiguity}", file=sys.stderr)
    dry = args.dry or args.pack_only
    status, log, results = ane_call(anec, ports_path, ports, arrays, work, args.ane_run,
                                    args.timeout, args.repeat, dry)
    if dry:
        print("dry-run: no device access")
        print("  " + log)
        return 0
    print(log, end="")
    if status:
        raise Refuse(f"ane-run exited {status}")
    for name, arr in results.items():
        target = output_files.get(name, work / f"{name}.f16")
        target.parent.mkdir(parents=True, exist_ok=True)
        np.save(target, arr) if target.suffix == ".npy" else arr.tofile(target)
        print(f"unpacked {name} {arr.shape} -> {target}")
        if name in golden_files:
            gold = load_input(golden_files[name], tuple(outputs[name]["shape"]))
            delta = arr.astype(np.float32) - gold.astype(np.float32)
            norm = np.linalg.norm(gold.astype(np.float32))
            print(f"{name} golden max_abs={np.abs(delta).max():.7g} relL2={np.linalg.norm(delta) / norm if norm else float('inf'):.7g} exact={(arr.ravel() == gold.ravel()).mean():.6g}")
    return 0

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Refuse as e:
        print(f"REFUSE: {e}", file=sys.stderr)
        raise SystemExit(2)
