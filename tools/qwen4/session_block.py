#!/usr/bin/env python3
"""Resident-session block driver: a whole pack's programs on jw16 (M1),
with inter-program edges carried device-side by the session's LINK
command instead of round-tripping tiles through the host wire.

Reads <pack>/out/manifest.json, LOADIDXes every program in dispatchPlan
order, and -- in --link mode -- emits LINK <cons> <in-pos> <src> out
<out-pos> for every input that is an intermediate ($-named tensor
produced by an earlier program). The producer's exec writes the tile,
the consumer's exec reads the same BO; neither crosses the wire.
--no-link runs the identical chain with every port on the wire -- the
matched A/B against which the link saving is measured.

Wire/packing matches run_mtf.py: matmul inputs are x slices packed at
STRIDE=32; every tile on the wire is the program's allocationBytes
surface. The block's final program keeps its output on the wire, so
the reply is the block's product tile -- compared byte-for-byte
against <pack>/run/<last>.out.f16 when --verify is given.

Usage:
    session_block.py SESSION_BIN PACK_DIR X_NPY [--rounds N]
                     [--link|--no-link|--chain|--no-chain] [--no-reuse]
                     [--verify] [--stamps FILE] [--save-out PATH]

--chain implies --link and batches every call of a round into one
CHAIN command (one round-trip; intermediates are device-carried and
never cross the host). CHAIN is the DEFAULT: with no transport flag
the block runs LINKed and chained, which removes the per-CALL pipe
round-trip from the pass wall (measured on jw16). With CHAIN, every
round after the first runs as CHAINR -- no input payload, reusing the
input BOs the arming CHAIN left in place (bit-exact); --no-reuse
pins the always-send-payload arm. --no-chain selects the LINKed
per-CALL ABBA arm; --no-link forces per-CALL with every port on the
wire.
"""
import json
import os
import re
import subprocess
import sys
import time

import numpy as np

STRIDE = 32

TRANSPORT_FLAGS = ("--link", "--no-link", "--chain", "--no-chain")


def transport_flags(argv):
    """Resolve (link, chain) from the transport flags in argv.

    With no transport flag at all the block runs LINKed and CHAINed --
    one pipe round-trip per pass with every intermediate device-carried
    (the default; measured faster on jw16: the per-CALL round-trip
    tax is removed from the pass wall). Any explicit transport flag
    pins both settings so the historical A/B arms are unchanged:
    --link/--no-chain give LINKed per-CALL, --no-link gives every port
    on the wire, --chain forces LINK+CHAIN.
    """
    flags = [a for a in argv if a in TRANSPORT_FLAGS]
    if not flags:
        return True, True
    link, chain = True, False
    for a in flags:
        if a == "--link":
            link = True
        elif a == "--no-link":
            link, chain = False, False
        elif a == "--chain":
            chain, link = True, True
        elif a == "--no-chain":
            chain = False
    return link, chain


def reuse_input(argv, chain):
    """Default ON with CHAIN: passes after the first run as CHAINR (no
    input payload -- the input BOs are unchanged between passes, so
    bit-exact). --no-reuse pins the always-send-payload arm."""
    if not chain:
        return False
    return "--no-reuse" not in argv


def pack(v):
    v = np.asarray(v, dtype="<f2")
    out = np.zeros((v.shape[0] * STRIDE,), dtype="<f2")
    out[: v.shape[0] * STRIDE : STRIDE] = v
    return out.tobytes()


class Session:
    def __init__(self, binary, lock="/var/tmp/ane-run.lock"):
        self.proc = subprocess.Popen(
            [binary, "--lock", lock],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )

    def _line(self):
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("ane-session closed the pipe")
        return line.decode().rstrip("\n")

    def cmd(self, text, payload=None):
        self.proc.stdin.write(text.encode() + b"\n")
        if payload:
            self.proc.stdin.write(payload)
        self.proc.stdin.flush()
        return self._line()

    def lock(self):
        reply = self.cmd("LOCK")
        if reply != "OK LOCK":
            raise RuntimeError(f"LOCK: {reply}")

    def _read(self, out_bytes, tag):
        out = b""
        while len(out) < out_bytes:
            chunk = self.proc.stdout.read(out_bytes - len(out))
            if not chunk:
                raise RuntimeError(f"{tag}: short output")
            out += chunk
        return out

    def call(self, name, payload, out_bytes):
        reply = self.cmd(f"CALL {name}", payload)
        m = re.match(r"OK CALL (\S+) (\d+)", reply)
        if not m:
            raise RuntimeError(f"CALL {name}: {reply}")
        return int(m.group(2)), self._read(out_bytes, f"CALL {name}")

    def chain(self, names, payload, out_bytes):
        reply = self.cmd(f"CHAIN {' '.join(names)}", payload)
        m = re.match(r"OK CHAIN (\d+) (\d+)", reply)
        if not m:
            raise RuntimeError(f"CHAIN: {reply}")
        if int(m.group(2)) != out_bytes:
            raise RuntimeError(
                f"CHAIN: reply says {m.group(2)} B, want {out_bytes}")
        return int(m.group(1)), self._read(out_bytes, "CHAIN")

    def chainr(self, names, out_bytes):
        """CHAINR: re-run the armed CHAIN with no input payload; the
        wire-input BOs still hold the arming CHAIN's bytes (bit-exact)."""
        reply = self.cmd(f"CHAINR {' '.join(names)}")
        m = re.match(r"OK CHAINR (\d+) (\d+)", reply)
        if not m:
            raise RuntimeError(f"CHAINR: {reply}")
        if int(m.group(2)) != out_bytes:
            raise RuntimeError(
                f"CHAINR: reply says {m.group(2)} B, want {out_bytes}")
        return int(m.group(1)), self._read(out_bytes, "CHAINR")

    def quit(self):
        try:
            self.cmd("QUIT")
        except RuntimeError:
            pass
        self.proc.wait(timeout=10)


def build_plan(manifest, link):
    """Return (loads, links, calls).

    loads: [(name, anec_file, ins_csv, outs_csv)]
    links: [(cons_name, cons_in_pos, src_name, dir, src_pos)] -- dir
            "out" borrows the producer's output tile; dir "in" borrows
            an earlier program's identical input tile (fan-out: one
            send feeds every consumer).
    calls: [(name, wire_ins, wire_outs)] where
      wire_ins  = [(in_pos, src_name_or_None, src_out_pos, inp)] in
                  wire order (an intermediate row reads the named
                  producer's saved output tile instead of an x slice)
      wire_outs = [(out_pos, bytes)] -- the reply output, split by
                  dir-position so no-link mode can feed it onward.
    """
    progs = manifest["programs"]
    order = manifest.get("dispatchPlan", list(range(len(progs))))
    tensor_src = {}  # tensor name -> (prog_index, out_dir_pos)
    for i, p in enumerate(progs):
        for k, o in enumerate(p["outputs"]):
            tensor_src[o["name"]] = (i, k)

    # First pass collects every edge; a producer only learns which of
    # its outputs are carried once all consumers have been scanned.
    edges = []  # (cons_index, cons_in_pos, src_index, src_out_pos)
    for i in order:
        for k, inp in enumerate(progs[i]["inputs"]):
            t = inp["name"]
            if link and t.startswith("$") and t in tensor_src:
                si, spos = tensor_src[t]
                edges.append((i, k, si, spos))

    linked_in = {i: set() for i in order}
    linked_out = {i: set() for i in order}
    for ci, k, si, spos in edges:
        linked_in[ci].add(k)
        linked_out[si].add(spos)

    # Fan-out edges: a non-$ input tensor read (same name, same slice)
    # by several programs is sent to the first consumer once; the rest
    # borrow that input BO in place (dir=in). The src's own input stays
    # on the wire.
    in_edges = []  # (cons_index, cons_in_pos, src_index, src_in_pos)
    first_in = {}  # (name, off, cnt) -> (prog_index, in_dir_pos)
    for i in order:
        for k, inp in enumerate(progs[i]["inputs"]):
            t = inp["name"]
            if not link or t.startswith("$") or k in linked_in[i]:
                continue
            sl = inp.get("slice") or {}
            key = (t, sl.get("elementOffset"), sl.get("elementCount"))
            if key in first_in:
                si, spos = first_in[key]
                in_edges.append((i, k, si, spos))
                linked_in[i].add(k)
            else:
                first_in[key] = (i, k)

    loads, links, calls = [], [], []
    for i in order:
        p = progs[i]
        name = f"p{i}"
        ins, outs = p["inputs"], p["outputs"]
        for c2, k, s, sp in edges:
            if c2 == i:
                links.append((name, k, f"p{s}", "out", sp))
        for c2, k, s, sp in in_edges:
            if c2 == i:
                links.append((name, k, f"p{s}", "in", sp))
        ins_csv = ",".join(str(k) for k in range(len(ins))) or "0"
        outs_csv = ",".join(str(k) for k in range(len(outs))) or "0"
        loads.append((name, p["file"], ins_csv, outs_csv))
        wire_ins = []
        for k, inp in enumerate(ins):
            if k in linked_in[i]:
                continue
            t = inp["name"]
            if t.startswith("$") and t in tensor_src:
                si, spos = tensor_src[t]
                wire_ins.append((k, f"p{si}", spos, inp))
            else:
                wire_ins.append((k, None, 0, inp))
        wire_outs = [(k, o["allocationBytes"])
                     for k, o in enumerate(outs)
                     if k not in linked_out[i]]
        calls.append((name, wire_ins, wire_outs))
    return loads, links, calls


def main():
    if len(sys.argv) < 4:
        raise SystemExit(
            "usage: session_block.py SESSION_BIN PACK_DIR X_NPY [--rounds N] "
            "[--link|--no-link|--chain|--no-chain] [--no-reuse] [--verify] "
            "[--stamps FILE] [--save-out PATH]")
    session_bin, pack_dir, x_path = sys.argv[1:4]
    rounds, verify = 30, False
    link, chain = transport_flags(sys.argv[4:])
    reuse = reuse_input(sys.argv[4:], chain)
    save_out = None
    stamps_file = os.path.join(pack_dir, "session_block_stamps.json")

    def arg_value(flag):
        try:
            return sys.argv[i + 1]
        except IndexError:
            raise SystemExit(f"{flag} needs a value")

    i = 4
    while i < len(sys.argv):
        a = sys.argv[i]
        if a == "--rounds":
            v = arg_value(a)
            try:
                rounds = int(v)
            except ValueError:
                raise SystemExit(f"{a} must be an integer, got {v!r}")
            i += 2
        elif a in TRANSPORT_FLAGS:
            i += 1
        elif a == "--no-reuse":
            i += 1
        elif a == "--verify":
            verify, i = True, i + 1
        elif a == "--save-out":
            save_out = arg_value(a)
            i += 2
        elif a == "--stamps":
            stamps_file = arg_value(a)
            i += 2
        else:
            raise SystemExit(f"bad arg {a}")
    if rounds < 1:
        raise SystemExit("--rounds must be >= 1")

    manifest = json.load(open(os.path.join(pack_dir, "out/manifest.json")))
    x = np.load(x_path).astype(np.float16)
    loads, links, calls = build_plan(manifest, link)

    # Static x-slice parts keyed by wire-input position; intermediates
    # are packed per round from the producer's saved reply bytes.
    xparts = {}
    for name, wire_ins, _wo in calls:
        for k, src, _sp, inp in wire_ins:
            if src is not None:
                continue
            sl = inp.get("slice") or {}
            off = sl.get("elementOffset", 0)
            cnt = sl.get("elementCount", 512)
            xparts[(name, k)] = pack(x[off : off + cnt])

    sess = Session(session_bin)
    final_out = None
    try:
        sess.lock()
        for name, f, ins, outs in loads:
            reply = sess.cmd(
                f"LOADIDX {name} {os.path.join(pack_dir, 'out', f)} "
                f"{ins} {outs}")
            if not reply.startswith("OK LOADIDX"):
                raise RuntimeError(f"LOADIDX {name}: {reply}")
        for cons, k, src, dirn, spos in links:
            reply = sess.cmd(f"LINK {cons} {k} {src} {dirn} {spos}")
            if not reply.startswith("OK LINK"):
                raise RuntimeError(f"LINK {cons}: {reply}")

        stamps = []
        names = [name for name, _wi, _wo in calls]
        for r in range(rounds):
            t0 = time.time()
            dev = 0.0
            saved = {}  # (name, out_pos) -> tile bytes from the reply
            if chain:
                # Every wire input is an x slice in link mode; a
                # chained intermediate never crosses the host. The
                # reply concatenates each call's wire outputs.
                payload = b"".join(
                    b"".join(
                        xparts[(name, k)] if src is None else b""
                        for k, src, _sp, _inp in wire_ins)
                    for name, wire_ins, _wo in calls)
                if any(src is not None
                       for _n, wi, _o in calls for _k, src, _s, _i in wi):
                    raise RuntimeError(
                        "--chain needs every intermediate LINKed")
                n_out = sum(b for _n, _w, wo in calls for _p, b in wo)
                if reuse and r > 0:
                    eu, out = sess.chainr(names, n_out)
                else:
                    eu, out = sess.chain(names, payload, n_out)
                dev += eu / 1000.0
                off = 0
                for name, _wi, wire_outs in calls:
                    for pos, nbytes in wire_outs:
                        saved[(name, pos)] = out[off : off + nbytes]
                        off += nbytes
            else:
                for name, wire_ins, wire_outs in calls:
                    parts = []
                    for k, src, spos, _inp in wire_ins:
                        if src is None:
                            parts.append(xparts[(name, k)])
                        else:
                            parts.append(saved[(src, spos)])
                    out_tile = sum(b for _p, b in wire_outs)
                    eu, out = sess.call(name, b"".join(parts), out_tile)
                    dev += eu / 1000.0
                    off = 0
                    for pos, nbytes in wire_outs:
                        saved[(name, pos)] = out[off : off + nbytes]
                        off += nbytes
            final_out = out[-wire_outs[-1][1]:] if wire_outs else out
            stamps.append(
                (round((time.time() - t0) * 1000, 2), round(dev, 3)))
            print(f"pass {r}: wall {stamps[-1][0]} ms "
                  f"device {stamps[-1][1]} ms", flush=True)
    finally:
        sess.quit()

    json.dump({"link": link, "chain": chain, "reuse": reuse,
               "stamps": stamps},
              open(stamps_file, "w"))

    if save_out:
        open(save_out, "wb").write(final_out)
        print(f"saved {len(final_out)} B -> {save_out}")
    ref = os.path.join(pack_dir, "run",
                       f"{len(manifest['programs']) - 1}.out.f16")
    if verify:
        if not os.path.exists(ref):
            print(f"VERIFY-SKIP no {ref}")
        elif open(ref, "rb").read()[: len(final_out)] == final_out:
            print("VERIFY-OK product tile bit-exact vs ane-run")
        else:
            print("VERIFY-DIFF product tile differs!")
    print("ANE-BLOCK-DONE")


if __name__ == "__main__":
    main()
