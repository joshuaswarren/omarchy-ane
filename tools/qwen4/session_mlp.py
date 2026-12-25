#!/usr/bin/env python3
"""Resident-session full-MLP driver: the Qwen4 shared-expert block
mm_gate + mm_up + silu*mul + mm_down as one linked, chained pass on
jw16 (M1, ABI-1).

Four pack dirs, one session. Intra-pack edges come from each pack's
manifest ($-named intermediates and fan-out input shares, same rules
as session_block.py); the cross-pack seams are explicit:

    mm_gate.product  -> silu_mul program-0 input `gate`  (dir out)
    mm_up.product    -> silu_mul program-1 input `up`    (dir out)
    silu_mul.product -> mm_down program-N input `x`      (dir out)

--link carries every edge device-side; --no-link round-trips the same
edges through the host. --chain implies --link and
runs the whole 20-program pass as ONE CHAIN command (one pipe
round-trip per token's MLP). CHAIN is the DEFAULT with no transport
flag: on jw16 the per-CALL pipe round-trip is the last measurable
host tax on a multi-block pass (~0.07 ms/program, so ~1.3 ms per
8-block pass), and CHAIN removes it while staying bit-exact.
With CHAIN, every pass after the first runs as CHAINR (no input
payload): the static wire inputs stay in the BO maps between passes
(no exec writes a wire-input port), so the re-run is bit-identical
and only the reply crosses the pipe. --no-reuse pins the
always-send-payload arm. --no-chain selects the LINKed per-CALL ABBA
arm; --no-link forces every port onto the wire. Verification compares
the chained run against the sequential no-link run byte-for-byte
(bit-exact), and optionally against a numpy fp16 reference for
numeric sanity.

--blocks N runs the block N times back to back as a multi-block
sequence: block i's four down-product tiles feed block i+1's x slices
(slice offset o takes down tile o//512 mod 4), so each block boundary
adds 14 device-carried edges and names gain a `b<i>` suffix.

Usage:
    session_mlp.py SESSION_BIN BASE_DIR X_NPY [--rounds N]
                   [--link|--no-link|--chain|--no-chain] [--verify]
                   [--stamps FILE] [--save-out PATH] [--ref-out PATH]
                   [--blocks N]

BASE_DIR holds mm_gate/ mm_up/ silu_mul/ mm_down/ pack dirs.
"""
import json
import os
import re
import subprocess
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from ane_run_lock import held_lock_fd
from ane_session_cpus import spawn_mask

STRIDE = 32

# (prefix, pack dir)
PACKS = [("g", "mm_gate"), ("u", "mm_up"), ("s", "silu_mul"),
         ("d", "mm_down")]

TRANSPORT_FLAGS = ("--link", "--no-link", "--chain", "--no-chain")


def transport_flags(argv, link_skip=frozenset()):
    """Resolve (link, chain) from the transport flags in argv.

    With no transport flag at all the pass runs LINKed and CHAINed --
    one pipe round-trip per pass, every intermediate device-carried (the
    default; measured faster on jw16). Any explicit transport flag pins
    both settings so the historical A/B arms are unchanged: --link and
    --no-chain give LINKed per-CALL, --no-link gives every port on the
    wire, --chain forces LINK+CHAIN. A non-empty link_skip forces
    chain off: skipped edges stay on the wire, and CHAIN requires
    every intermediate LINKed.
    """
    flags = [a for a in argv if a in TRANSPORT_FLAGS]
    if not flags:
        link, chain = True, True
    else:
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
    if link_skip:
        chain = False
    return link, chain


def reuse_input(argv, chain):
    """Whether a chained pass reuses the armed CHAIN's wire inputs.

    Default ON with CHAIN: rounds after the first send no input
    payload (CHAINR), since the input BOs are unchanged between passes
    -- bit-exact, and removes the per-pass payload pipe transfer.
    --no-reuse pins the historical always-send-payload arm."""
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
        held = held_lock_fd(lock)
        with spawn_mask():  # ANE_SESSION_CPUS: the session's CPUs, see tools/ane_session_cpus.py
            self.proc = subprocess.Popen(
                [binary, "--lock", lock],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                pass_fds=() if held is None else (held,),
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
        """CHAINR: re-run the armed CHAIN with no input payload.

        The wire-input bytes the previous CHAIN left in the BO maps
        are reused bit-exactly (no exec writes a wire-input port), so
        only the reply crosses the pipe. Requires the same name list as
        the arming CHAIN."""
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
        except (RuntimeError, BrokenPipeError):
            pass
        self.proc.wait(timeout=10)


def load_manifests(base):
    """{prefix: (manifest, pack_out_dir)}; names are prefix + program index."""
    mans = {}
    for pre, d in PACKS:
        od = os.path.join(base, d, "out")
        mans[pre] = (json.load(open(os.path.join(od, "manifest.json"))), od)
    return mans


def build_plan(mans, link, blocks=1, link_skip=frozenset()):
    """Return (loads, links, calls) across all packs and blocks.

    loads: [(name, anec_path, ins_csv, outs_csv)]
    links: [(cons_name, cons_in_pos, src_name, dir, src_pos)]
    calls: [(name, wire_ins, wire_outs)]
      wire_ins  = [(in_pos, src_name_or_None, src_out_pos, inp)]
      wire_outs = [(out_pos, bytes)]
    Names: <pack prefix><program index>, plus a `b<block>` suffix when
    blocks > 1 (g0..g6, u0..u6, s0, s1, d0..d3 per block).
    """
    loads, links, calls = [], [], []
    last = {pre: len(mans[pre][0]["programs"]) - 1 for pre, _ in mans.items()}

    def sfx(blk):
        return f"b{blk}" if blocks > 1 else ""

    # Cross-pack seams first: the src outputs leave the wire in link
    # mode; in no-link mode the consumer's wire input reads the
    # producer's saved reply tile, keyed (src_name, src_out_pos)
    # exactly like intra-pack intermediate edges. A cross-linked input
    # must also stay out of the pack's fan-out dedup -- its BO is a
    # per-exec borrow of the src output, so a fan-out in-link to it
    # would read a stale owner BO. Block i>0's gate/up x slices chain
    # from block i-1's four down tiles (slice offset o -> tile o//512
    # mod 4).
    cross = []  # (blk, pre, prog_i, in_pos, src_name, src_out_pos)
    for blk in range(blocks):
        for pre, (manifest, _od) in mans.items():
            progs = manifest["programs"]
            for i, p in enumerate(progs):
                for k, inp in enumerate(p["inputs"]):
                    t = inp["name"]
                    src = None
                    if pre == "s" and t == "gate":
                        src = (f"g{last['g']}{sfx(blk)}", 0)
                    elif pre == "s" and t == "up":
                        src = (f"u{last['u']}{sfx(blk)}", 0)
                    elif pre == "d" and t == "x":
                        src = (f"s{last['s']}{sfx(blk)}", 0)
                    elif blk and pre in "gu" and t == "x":
                        o = (inp.get("slice") or {}).get(
                            "elementOffset", 0)
                        src = (f"d{o // 512 % 4}b{blk - 1}", 0)
                    if src:
                        cross.append((blk, pre, i, k, src[0], src[1]))
    cross_at = {(b, pre, i, k) for b, pre, i, k, _s, _sp in cross}

    for blk in range(blocks):
        for pre, (manifest, od) in mans.items():
            progs = manifest["programs"]
            order = manifest.get("dispatchPlan", list(range(len(progs))))
            # Intermediates are $-named in the matmul packs; the
            # elementwise packs name them plainly and list them in
            # "intermediates".
            inames = set(manifest.get("intermediates", []))
            tensor_src = {}
            for i, p in enumerate(progs):
                for k, o in enumerate(p["outputs"]):
                    tensor_src[o["name"]] = (i, k)

            def is_inter(t):
                return t.startswith("$") or t in inames

            edges = []  # intermediate edges: (cons, in_pos, src, out_pos)
            for i in order:
                for k, inp in enumerate(progs[i]["inputs"]):
                    t = inp["name"]
                    if link and is_inter(t) and t in tensor_src:
                        si, spos = tensor_src[t]
                        edges.append((i, k, si, spos))

            linked_in = {i: set() for i in order}
            linked_out = {i: set() for i in order}
            for ci, k, si, spos in edges:
                linked_in[ci].add(k)
                linked_out[si].add(spos)

            # Fan-out edges: identical non-intermediate input slices
            # shared by several programs in the same pack -- first
            # consumer keeps the wire.
            in_edges = []
            first_in = {}
            for i in order:
                for k, inp in enumerate(progs[i]["inputs"]):
                    t = inp["name"]
                    if (not link or is_inter(t) or k in linked_in[i]
                            or (blk, pre, i, k) in cross_at):
                        continue
                    sl = inp.get("slice") or {}
                    key = (t, sl.get("elementOffset"),
                           sl.get("elementCount"))
                    if key in first_in:
                        si, spos = first_in[key]
                        in_edges.append((i, k, si, spos))
                        linked_in[i].add(k)
                    else:
                        first_in[key] = (i, k)

            for i in order:
                p = progs[i]
                name = f"{pre}{i}{sfx(blk)}"
                ins, outs = p["inputs"], p["outputs"]
                for c2, k, s, sp in edges:
                    if c2 == i:
                        links.append((name, k, f"{pre}{s}{sfx(blk)}",
                                      "out", sp))
                for c2, k, s, sp in in_edges:
                    if c2 == i:
                        links.append((name, k, f"{pre}{s}{sfx(blk)}",
                                      "in", sp))
                ins_csv = ",".join(str(k) for k in range(len(ins))) or "0"
                outs_csv = ",".join(str(k) for k in range(len(outs))) or "0"
                loads.append((name, os.path.join(od, p["file"]), ins_csv,
                              outs_csv))
                wire_ins = []
                for k, inp in enumerate(ins):
                    if k in linked_in[i]:
                        continue
                    t = inp["name"]
                    if is_inter(t) and t in tensor_src:
                        si, spos = tensor_src[t]
                        wire_ins.append((k, f"{pre}{si}{sfx(blk)}", spos,
                                         inp))
                    else:
                        wire_ins.append((k, None, 0, inp))
                wire_outs = [(k, o["allocationBytes"]) for k, o in
                             enumerate(outs) if k not in linked_out[i]]
                calls.append((blk, name, wire_ins, wire_outs))

    calls2 = []
    prod_linked = set()  # (name, out_pos) borrowed by a cross edge
    if link:
        for blk, pre, i, k, sname, spos in cross:
            if (f"{pre}{i}{sfx(blk)}", k) not in link_skip:
                prod_linked.add((sname, spos))
    for blk, name, wire_ins, wire_outs in calls:
        pre = name[0]
        i = int(name[1:].split("b")[0]) if blocks > 1 else int(name[1:])
        new_ins = []
        for k, sname, spos, inp in wire_ins:
            edge = next((e for e in cross
                         if e[0] == blk and e[1] == pre and e[2] == i
                         and e[3] == k),
                        None)
            if edge is None:
                new_ins.append((k, sname, spos, inp))
            elif link and (name, k) not in link_skip:
                links.append((name, k, edge[4], "out", edge[5]))
            else:
                new_ins.append((k, edge[4], edge[5], inp))
        new_outs = [(p, b) for p, b in wire_outs
                    if (name, p) not in prod_linked]
        calls2.append((name, new_ins, new_outs))
    return loads, links, calls2


def main():
    session_bin, base, x_path = sys.argv[1:4]
    rounds, verify, blocks = 30, False, 1
    save_out = ref_out = None
    link_skip = set()
    stamps_file = os.path.join(base, "session_mlp_stamps.json")
    i = 4
    while i < len(sys.argv):
        a = sys.argv[i]
        if a == "--rounds":
            rounds = int(sys.argv[i + 1])
            i += 2
        elif a in TRANSPORT_FLAGS:
            i += 1
        elif a == "--no-reuse":
            i += 1
        elif a == "--verify":
            verify, i = True, i + 1
        elif a == "--save-out":
            save_out = sys.argv[i + 1]
            i += 2
        elif a == "--ref-out":
            ref_out = sys.argv[i + 1]
            i += 2
        elif a == "--link-skip":
            for spec in sys.argv[i + 1].split(","):
                nm, k = spec.rsplit(":", 1)
                link_skip.add((nm, int(k)))
            i += 2
        elif a == "--stamps":
            stamps_file = sys.argv[i + 1]
            i += 2
        elif a == "--blocks":
            blocks = int(sys.argv[i + 1])
            i += 2
        else:
            raise SystemExit(f"bad arg {a}")
    if blocks < 1:
        raise SystemExit(f"bad --blocks {blocks}")
    if rounds < 1:
        raise SystemExit(f"bad --rounds {rounds}")

    link, chain = transport_flags(sys.argv[4:], link_skip)
    reuse = reuse_input(sys.argv[4:], chain)
    mans = load_manifests(base)
    x = np.load(x_path).astype(np.float16)
    loads, links, calls = build_plan(mans, link, blocks, link_skip)

    # Static x-slice parts keyed by (name, in_pos); cross edges and $s
    # read saved producer tiles instead.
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
            reply = sess.cmd(f"LOADIDX {name} {f} {ins} {outs}")
            if not reply.startswith("OK LOADIDX"):
                raise RuntimeError(f"LOADIDX {name}: {reply}")
        for cons, k, src, dirn, spos in links:
            reply = sess.cmd(f"LINK {cons} {k} {src} {dirn} {spos}")
            if not reply.startswith("OK LINK"):
                raise RuntimeError(f"LINK {cons}: {reply}")

        stamps = []
        names = [name for name, _wi, _wo in calls]
        n_out = sum(b for _n, _w, wo in calls for _p, b in wo)
        for r in range(rounds):
            t0 = time.time()
            dev = 0.0
            saved = {}
            if chain:
                payload = b"".join(
                    b"".join(
                        xparts[(name, k)] if src is None else b""
                        for k, src, _sp, _inp in wire_ins)
                    for name, wire_ins, _wo in calls)
                if any(src is not None for _n, wi, _o in calls
                       for _k, src, _s, _i in wi):
                    raise RuntimeError(
                        "--chain needs every intermediate LINKed")
                if reuse and r > 0:
                    eu, out = sess.chainr(names, n_out)
                else:
                    eu, out = sess.chain(names, payload, n_out)
                dev += eu / 1000.0
            else:
                out = b""
                for name, wire_ins, wire_outs in calls:
                    parts = []
                    for k, src, spos, _inp in wire_ins:
                        if src is None:
                            parts.append(xparts[(name, k)])
                        else:
                            parts.append(saved[(src, spos)])
                    out_tile = sum(b for _p, b in wire_outs)
                    eu, seg = sess.call(name, b"".join(parts), out_tile)
                    dev += eu / 1000.0
                    off = 0
                    for pos, nbytes in wire_outs:
                        saved[(name, pos)] = seg[off : off + nbytes]
                        off += nbytes
                    out += seg
            # split the wire reply per call for intermediate feeding
            off = 0
            for name, _wi, wire_outs in calls:
                for pos, nbytes in wire_outs:
                    saved[(name, pos)] = out[off : off + nbytes]
                    off += nbytes
            # The saved/compared product is always the down pack's
            # tiles -- no-link mode's wire carries intermediates too,
            # so never compare against a raw prefix of `out`.
            final_keys = [(name, pos) for name, _wi, wire_outs in calls
                          if name.startswith(PACKS[-1][0])
                          and (blocks == 1
                               or name.endswith(f"b{blocks - 1}"))
                          for pos, _nb in wire_outs]
            final_out = b"".join(saved[k] for k in final_keys)
            stamps.append(
                (round((time.time() - t0) * 1000, 2), round(dev, 3)))
            print(f"pass {r}: wall {stamps[-1][0]} ms "
                  f"device {stamps[-1][1]} ms", flush=True)
    finally:
        sess.quit()

    json.dump({"link": link, "chain": chain, "reuse": reuse,
               "blocks": blocks, "stamps": stamps},
              open(stamps_file, "w"))

    if save_out:
        open(save_out, "wb").write(final_out)
        print(f"saved {len(final_out)} B -> {save_out}")
    if verify and ref_out and os.path.exists(ref_out):
        ref = open(ref_out, "rb").read()
        # Down tiles are the wire's tail in every mode: a full-dump ref
        # (655KB) and a products-only ref (131KB) both match at the tail.
        expected = ref[-len(final_out):] if len(ref) >= len(final_out) else b""
        if expected == final_out:
            print("VERIFY-OK block output bit-exact vs reference")
        else:
            a = np.frombuffer(expected, dtype="<f2")
            b = np.frombuffer(final_out, dtype="<f2")
            d = np.abs(a - b).max() if len(a) == len(b) else 9e9
            print(f"VERIFY-DIFF maxabs {float(d)}")
    elif verify:
        print("VERIFY-SKIP no reference")
    print("ANE-MLP-DONE")


if __name__ == "__main__":
    main()
