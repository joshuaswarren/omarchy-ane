#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Multi-program H18 chain runner over the resident debugfs session.

Runs a chain spec of ANEP programs on one or two resident engines
(accel0/accel1 debugfs nodes): every program is retained once, then the
steps issue CALL_MULTI_IO in order, with each step's output surface bytes
handed to the next step's input surface (the resident ABI moves payloads
through userspace; there is no surface alias). Steps on different engines
overlap; a step waits for the steps that produced its inputs.

A step with no "inputs" uses the ASCII "call" command instead: the
program runs on its embedded ANEP buffers and returns the digest only -
that is the standalone benchmark mode for packs built with --input.
Steps that feed another step must list explicit output surfaces; the
handoff needs the bytes back in userspace.

Spec (JSON):

    {
      "engines": ["/sys/kernel/debug/ane/resident", ...],
      "programs": {"sq": {"file": "sq.anep", "bufs": "0x30000000",
                          "text": "0x30008000", "text_const": "0x140",
                          "kern": "0x30060000", "kern_slot": 1}, ...},
      "data": {"x": {"file": "x.bin"} | {"hex": "0011..."}},
      "steps": [{"engine": 0, "program": "sq",
                 "inputs": {"5": "x"}, "outputs": {"4": "sq_out"}}, ...],
      "emit": {"sq_out": "sq_out.bin"}
    }

Layout fields default to the emitter's own link layout, derived from
the pack: bufs=0x30000000 with io surfaces laddered by aligned size,
text at the ladder end, kern right behind the text mapping,
text_const=0x140; kern_slot defaults to 1 when the pack's section 2
holds bytes behind the 0x4000 const window.
"""

import argparse
import fcntl
import json
import os
import struct
import sys
import threading
from pathlib import Path

ANE_H18_RES_ABI_VERSION = 1
ANE_H18_IOC_CALL_IO = 0xC0504801
ANE_H18_IOC_CALL_MULTI_IO = 0xC1304802
ANE_H18_RES_MAX_USER_IO = 8

ANEP_MAGIC = 0x50454E41
CONST_BYTES = 0x4000

MULTI_REQ = "<IIQII" + "IIQ" * ANE_H18_RES_MAX_USER_IO * 2 + "QQII"
assert struct.calcsize(MULTI_REQ) == 304


class ChainError(Exception):
    pass


def parse_anep(data):
    """(sections, ios): sections [(id, size, off)], ios [(id, dir, size,
    data_off, data_size)]."""
    if len(data) < 0x20:
        raise ChainError("pack shorter than its header")
    magic, _version, nsec, nio = struct.unpack_from("<IIII", data, 0)
    fsize = struct.unpack_from("<Q", data, 16)[0]
    if magic != ANEP_MAGIC:
        raise ChainError("not an ANEP file")
    if fsize != len(data):
        raise ChainError("header size %d != file size %d" % (fsize, len(data)))
    secs, ios = [], []
    for i in range(nsec):
        r = 0x20 + i * 0x20
        sid, = struct.unpack_from("<I", data, r)
        size, off = struct.unpack_from("<QQ", data, r + 8)
        secs.append((sid, size, off))
    for i in range(nio):
        r = 0x20 + (nsec + i) * 0x20
        bid, dirn = struct.unpack_from("<II", data, r)
        size, doff, dsize = struct.unpack_from("<QQQ", data, r + 8)
        ios.append((bid, dirn, size, doff, dsize))
    return secs, ios


class Resident:
    """One resident debugfs session (one ANE engine)."""

    def __init__(self, path, dev=None):
        self.path = path
        self.dev = dev or OsDev()
        self.fd = None

    def open(self):
        self.fd = self.dev.open(self.path, os.O_RDWR)
        return self

    def close(self):
        if self.fd is not None:
            self.dev.close(self.fd)
            self.fd = None

    def _cmd(self, text):
        self.dev.write(self.fd, text.encode() + b"\n")
        reply = self.dev.read(self.fd, 256)
        if not reply or not reply.endswith(b"\n"):
            raise ChainError("malformed resident reply %r" % reply)
        return reply[:-1].decode()

    def retain(self, name, bufs, text, text_const, kern, kern_slot):
        reply = self._cmd("retain %s %x %x %x %x %u"
                          % (name, bufs, text, text_const, kern, kern_slot))
        if len(reply) != 16:
            raise ChainError("retain %s: bad handle %r" % (name, reply))
        return int(reply, 16)

    def call(self, handle):
        reply = self._cmd("call %016x" % handle)
        fields = dict(kv.split("=") for kv in reply.split())
        return int(fields["ns"]), int(fields["digest"], 16)

    def free(self, handle):
        reply = self._cmd("free %016x" % handle)
        if reply != "ok":
            raise ChainError("free: %r" % reply)

    def call_multi(self, handle, inputs, outputs):
        """inputs [(surface_id, bytes)]; outputs [(surface_id, len)] ->
        (latency_ns, digest, [bytes])."""
        if not (1 <= len(inputs) <= ANE_H18_RES_MAX_USER_IO
                and 1 <= len(outputs) <= ANE_H18_RES_MAX_USER_IO):
            raise ChainError("call_multi needs 1..%d io surfaces each"
                             % ANE_H18_RES_MAX_USER_IO)
        in_mem = [bytearray(d) for _sid, d in inputs]
        out_mem = [bytearray(n) for _sid, n in outputs]
        fields = [ANE_H18_RES_ABI_VERSION, 0, handle,
                  len(inputs), len(outputs)]
        descs = []
        for (sid, _d), mem in zip(inputs, in_mem):
            descs += [sid, len(mem), self.dev.pin(mem)]
        descs += [0] * (3 * (ANE_H18_RES_MAX_USER_IO - len(inputs)))
        for (sid, _n), mem in zip(outputs, out_mem):
            descs += [sid, len(mem), self.dev.pin(mem)]
        descs += [0] * (3 * (ANE_H18_RES_MAX_USER_IO - len(outputs)))
        fields += descs + [0, 0, 0, 0]
        req = bytearray(struct.pack(MULTI_REQ, *fields))
        self.dev.ioctl(self.fd, ANE_H18_IOC_CALL_MULTI_IO, req)
        latency, digest = struct.unpack_from("<QQ", req, 280)
        return latency, digest, [bytes(m) for m in out_mem]


class OsDev:
    """The real file/ioctl layer."""

    def open(self, path, flags):
        return os.open(path, flags)

    def close(self, fd):
        os.close(fd)

    def write(self, fd, data):
        if os.write(fd, data) != len(data):
            raise ChainError("short write on resident fd")

    def read(self, fd, size):
        return os.read(fd, size)

    def ioctl(self, fd, req, buf):
        fcntl.ioctl(fd, req, buf, True)

    def pin(self, mem):
        # fcntl.ioctl with a mutable buffer needs an address-stable
        # object; the buffer holds the u64 so any object works.
        import ctypes
        return ctypes.addressof(ctypes.c_char.from_buffer(mem))


def _resolve_layout(name, prog, secs, ios):
    by_id = {sid: size for sid, size, _off in secs}
    kern_slot = prog.get("kern_slot")
    if kern_slot is None:
        kern_slot = 1 if by_id.get(2, 0) > CONST_BYTES else 0
    # ane_h18_res_plan_ranges refuses self-overlapping retain ranges
    # (-EINVAL): io surfaces ladder upward from iova_bufs by aligned
    # size, text maps ALIGN(stream, 0x8000), kern the aligned bytes
    # behind the const window. The defaults reproduce the emitter's own
    # link layout: text at the ladder end, kern right behind text
    # (proven on the h18-relu/clip fixtures: bufs 0x30000000, text
    # 0x30010000, kern 0x30018000, text_const 0x140).
    bufs = int(prog.get("bufs", "0x30000000"), 0)
    ladder_end = bufs + sum((size + 0x3FFF) & ~0x3FFF
                            for _b, _d, size, _x, _y in ios)
    text = int(prog.get("text", hex((ladder_end + 0x7FFF) & ~0x7FFF)), 0)
    kern_default = text + ((by_id.get(3, 0) + 0x7FFF) & ~0x7FFF)
    kern = int(prog.get("kern", hex(kern_default) if kern_slot else "0"),
               0)
    if kern_slot and not kern:
        raise ChainError("%s: pack has a kern surface, 'kern' is required"
                         % name)
    return dict(bufs=bufs,
                text=text,
                text_const=int(prog.get("text_const", "0x140"), 0),
                kern=kern, kern_slot=kern_slot)


def _check_surfaces(name, ios, inputs, outputs):
    plain = {bid: size for bid, dirn, size, doff, dsize in ios
             if dirn == 0 and not doff and not dsize}
    outs = {bid: size for bid, dirn, size, doff, dsize in ios
            if dirn == 1}
    for sid, data in inputs:
        if sid not in plain:
            raise ChainError(
                "%s: surface %d is not a plain input surface" % (name, sid))
        if len(data) > plain[sid]:
            raise ChainError(
                "%s: %d input bytes exceed surface %d (%d)"
                % (name, len(data), sid, plain[sid]))
    for sid, want in outputs:
        if sid not in outs:
            raise ChainError(
                "%s: surface %d is not an output surface" % (name, sid))
        if want > outs[sid]:
            raise ChainError(
                "%s: %d output bytes exceed surface %d (%d)"
                % (name, want, sid, outs[sid]))


class ChainRunner:
    """Executes the spec. opener(path) -> Resident-like, injectable."""

    def __init__(self, spec, opener):
        self.spec = spec
        self.opener = opener
        self.engines = []
        self.handles = {}
        self.surfaces = {}
        self.report = []
        self.programs = {}
        self.lock = threading.Lock()

    def _engine(self, index):
        with self.lock:
            while len(self.engines) <= index:
                self.engines.append(None)
            if self.engines[index] is None:
                self.engines[index] = self.opener(
                    self.spec["engines"][index]).open()
            return self.engines[index]

    def _retain(self, engine_idx, name):
        key = (engine_idx, name)
        with self.lock:
            if key in self.handles:
                return self.handles[key]
        prog = self.programs[name]
        layout = _resolve_layout(name, prog["spec"], prog["secs"],
                                 prog["ios"])
        handle = self._engine(engine_idx).retain(
            prog["fw_name"], **layout)
        with self.lock:
            self.handles[key] = handle
        return handle

    def load_programs(self):
        for name, spec in self.spec.get("programs", {}).items():
            file = spec["file"]
            data = Path(file).read_bytes()
            secs, ios = parse_anep(data)
            self.programs[name] = {
                "spec": spec, "secs": secs, "ios": ios,
                "fw_name": spec.get("fw_name", Path(file).name)}

    def load_data(self):
        for name, src in self.spec.get("data", {}).items():
            if "file" in src:
                self.surfaces[name] = Path(src["file"]).read_bytes()
            else:
                self.surfaces[name] = bytes.fromhex(src["hex"])

    def _step(self, index, step):
        prog = self.programs[step["program"]]
        engine_idx = step.get("engine", 0)
        handle = self._retain(engine_idx, step["program"])
        engine = self._engine(engine_idx)
        ins = [(int(sid), self.surfaces[src])
               for sid, src in sorted(step.get("inputs", {}).items(),
                                      key=lambda kv: int(kv[0]))]
        outs = []
        for sid, alias in sorted(step.get("outputs", {}).items(),
                                 key=lambda kv: int(kv[0])):
            sid = int(sid)
            size = next((size for bid, dirn, size, _d, _ds in prog["ios"]
                         if bid == sid and dirn == 1), None)
            if size is None:
                raise ChainError(
                    "step %d: surface %d is not an output surface"
                    % (index, sid))
            outs.append((sid, size, alias))
        _check_surfaces(step["program"], prog["ios"], ins,
                        [(sid, size) for sid, size, _a in outs])
        if outs and not ins:
            raise ChainError(
                "step %d: reading outputs needs explicit inputs "
                "(the embedded call returns no surface bytes)" % index)
        if ins:
            latency, digest, out_bytes = engine.call_multi(
                handle, ins, [(sid, size) for sid, size, _a in outs])
        else:
            latency, digest = engine.call(handle)
            out_bytes = []
        for (_sid, _n, alias), data in zip(outs, out_bytes):
            self.surfaces[alias] = data
        entry = {"step": index, "engine": engine_idx,
                 "program": step["program"], "latency_ns": latency,
                 "digest": "%016x" % digest}
        with self.lock:
            self.report.append(entry)
        return entry

    def run(self):
        self.load_programs()
        self.load_data()
        steps = self.spec["steps"]
        producers = {}
        for i, step in enumerate(steps):
            for alias in step.get("outputs", {}).values():
                if alias in producers:
                    raise ChainError("output %r is produced twice" % alias)
                producers[alias] = i
        for i, step in enumerate(steps):
            for src in step.get("inputs", {}).values():
                if src not in self.surfaces and src not in producers:
                    raise ChainError(
                        "step %d: input %r is never produced" % (i, src))
                if producers.get(src, -1) >= i:
                    raise ChainError(
                        "step %d: input %r is produced later" % (i, src))
        # One worker per engine, each running that engine's steps in spec
        # order; a step waits for the steps that produced its inputs, so
        # independent steps on accel0 and accel1 overlap.
        events = {i: threading.Event() for i in range(len(steps))}
        errors = []

        def work(my_steps):
            for i in my_steps:
                for src in steps[i].get("inputs", {}).values():
                    if src in producers:
                        events[producers[src]].wait()
                try:
                    self._step(i, steps[i])
                except Exception as exc:
                    with self.lock:
                        errors.append((i, exc))
                finally:
                    events[i].set()

        by_engine = {}
        for i, step in enumerate(steps):
            by_engine.setdefault(step.get("engine", 0), []).append(i)
        threads = [threading.Thread(target=work, args=(idxs,))
                   for idxs in by_engine.values()]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for e in self.engines:
            if e is not None:
                e.close()
        if errors:
            index, exc = errors[0]
            raise ChainError("step %d failed: %s" % (index, exc)) from exc
        for name, file in self.spec.get("emit", {}).items():
            Path(file).write_bytes(self.surfaces[name])
        return self.report


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("spec", help="the chain spec JSON")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the resolved plan; open nothing")
    args = ap.parse_args()
    spec = json.loads(Path(args.spec).read_text())
    runner = ChainRunner(spec, Resident)
    if args.dry_run:
        runner.load_programs()
        runner.load_data()
        for i, step in enumerate(spec["steps"]):
            prog = runner.programs[step["program"]]
            layout = _resolve_layout(step["program"], prog["spec"],
                                     prog["secs"], prog["ios"])
            print("step %d: engine %d retain %s (%s) layout %s"
                  % (i, step.get("engine", 0), step["program"],
                     prog["fw_name"], layout))
            if step.get("inputs"):
                print("   inputs  %s -> outputs %s"
                      % (step["inputs"], step["outputs"]))
            else:
                print("   embedded call -> outputs %s" % step["outputs"])
        return 0
    report = runner.run()
    for entry in sorted(report, key=lambda e: e["step"]):
        print("step %(step)d engine %(engine)d %(program)s "
              "%(latency_ns)d ns digest %(digest)s" % entry)
    print(json.dumps({"steps": sorted(report, key=lambda e: e["step"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
