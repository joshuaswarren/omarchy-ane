#!/usr/bin/env python3
"""PLAN-wired multi-block Qwen4 MLP driver: emits one ANCP chain-plan
image per MLP block and lets ane-session's PLAN command (#648) wire
every intra-block edge as a LINK borrow, instead of the hand-computed
LINKs session_mlp.py issues.

Per block the plan covers all 20 programs (mm_gate 7, mm_up 7,
silu_mul 2, mm_down 4): every $-intermediate, the gate->silu /
up->mul / mul->down cross-pack seams, and the s1.product fan-out to the
four down matmuls are plan-bound slots whose borrows PLAN derives.
The block-boundary edges (block b-1's four down-product tiles -> block
b's gate/up x slices, slice offset o -> tile o//512) stay explicit
LINKs -- a plan's borrows can only reach producers inside its own
image, and gate/up x values must stay distinct values so the dir-"in"
aliases never collide with the seam-linked inputs (a dir-in borrow
aliases the port's own BO, which a later out-borrow on the same input
does not redirect).

Program-name caps: one block's plan is 20 programs (ANCP bound 64);
the session's name table is --max-progs (default 250 -> 12 blocks),
raised here when blocks*20 exceeds it. The kernel dedups
byte-identical LOADs, so N copies of the same anec cost session names,
not device programs.

Wire shape per block CHAIN: block 0 carries the eight 32768-byte x
tiles (gate slices then up slices, in step order); blocks >0 carry no
wire inputs at all -- every input is a borrow. Only the last block's
four down tiles answer bytes to the host.

Usage:
    session_mlp_plan.py SESSION_BIN BASE_DIR X_NPY [--rounds N]
        [--blocks N] [--chain|--link] [--plan-dir DIR]
        [--max-progs N] [--save-out PATH] [--ref-out PATH]
        [--oracle WEIGHTS_DIR] [--stamps FILE] [--verify]

BASE_DIR holds mm_gate/ mm_up/ silu_mul/ mm_down/ pack dirs (the v2
dimension-true packs). --oracle computes the iterated fp64 reference
y <- Wd @ (silu(Wg @ y) * (Wu @ y)) per block from gate/up/down.npy.
--verify compares against a byte-exact reference saved by
session_mlp.py --chain --save-out (the LINK-wired driver -- the two
wirings must agree bit-for-bit).
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import session_mlp
import ane_chain_plan

STRIDE = 32
TILE_BYTES = 32768
PACKS = session_mlp.PACKS
pack = session_mlp.pack


def block_spec(blk, blocks):
    """(spec, step_names): the ane_chain-style spec _collect_steps reads,
    plus the step-ordered program names for one block. Surfaces are
    bind positions (the idx path's buffer_ids), which are the input /
    output list ordinals session_mlp.py's LOADIDX passes."""
    b = f"b{blk}"
    steps = []

    def st(name, ins, outs):
        steps.append({"program": name,
                      "inputs": {str(k): v for k, v in ins.items()},
                      "outputs": {str(k): v for k, v in outs.items()}})

    data = {}
    for i in range(4):
        st(f"g{i}{b}", {0: f"xg{i}{b}"}, {0: f"gp{i}{b}"})
        data[f"xg{i}{b}"] = {}
    st(f"g4{b}", {0: f"gp0{b}", 1: f"gp1{b}"}, {0: f"ga1{b}"})
    st(f"g5{b}", {0: f"ga1{b}", 1: f"gp2{b}"}, {0: f"ga2{b}"})
    st(f"g6{b}", {0: f"ga2{b}", 1: f"gp3{b}"}, {0: f"gprod{b}"})
    for i in range(4):
        st(f"u{i}{b}", {0: f"xu{i}{b}"}, {0: f"up{i}{b}"})
        data[f"xu{i}{b}"] = {}
    st(f"u4{b}", {0: f"up0{b}", 1: f"up1{b}"}, {0: f"ua1{b}"})
    st(f"u5{b}", {0: f"ua1{b}", 1: f"up2{b}"}, {0: f"ua2{b}"})
    st(f"u6{b}", {0: f"ua2{b}", 1: f"up3{b}"}, {0: f"uprod{b}"})
    st(f"s0{b}", {0: f"gprod{b}"}, {0: f"sil{b}"})
    st(f"s1{b}", {0: f"sil{b}", 1: f"uprod{b}"}, {0: f"sprod{b}"})
    emit = {}
    for i in range(4):
        st(f"d{i}{b}", {0: f"sprod{b}"}, {0: f"dp{i}{b}"})
        if blk == blocks - 1:
            emit[f"dp{i}{b}"] = f"dp{i}{b}.bin"
    spec = {"engines": ["eng0"], "data": data, "steps": steps,
            "emit": emit}
    return spec, [s["program"] for s in steps]


def block_image(spec, step_names):
    """ANCP bytes for one block's spec: reuse the verified emitter with
    manifest-derived surfaces; skips build_plan's ANEP file parsing
    (pack programs are .anec, and the session only reads names, steps,
    slots and bindings out of the image)."""
    values, step_ios = ane_chain_plan._collect_steps(spec)
    for ent in values.values():
        ent["size"] = TILE_BYTES
    slots, arena_size = ane_chain_plan._pack_slots(values)
    bindings = []
    for i, io in enumerate(step_ios):
        for sid, v in sorted(io["inputs"].items()):
            bindings.append({"step": i, "surface": sid,
                             "dir": 0, "value": v})
        for sid, v in sorted(io["outputs"].items()):
            bindings.append({"step": i, "surface": sid,
                             "dir": 1, "value": v})
    groups = {}
    for j, bd in enumerate(bindings):
        groups.setdefault(bd["step"], []).append(j)
    emitted = [n for n in spec["emit"] if n in values]
    handles = {"bank1": [{"handle": si + 1, "off": s["off"],
                          "size": s["size"]}
                         for si, s in enumerate(slots)],
               "bank2": [{"handle": 0x100 + j,
                          "off": slots[values[n]["slot"]]["off"],
                          "size": slots[values[n]["slot"]]["size"]}
                         for j, n in enumerate(emitted)]}
    input_sets = {si: k for k, si in enumerate(sorted(
        {values[bd["value"]]["slot"]
         for bd in bindings if bd["dir"] == 0}))}
    output_sets = {si: k for k, si in enumerate(sorted(
        {values[bd["value"]]["slot"]
         for bd in bindings if bd["dir"] == 1}))}
    prog_names = sorted(set(step_names))
    prog_idx = {n: i for i, n in enumerate(prog_names)}
    plan = {
        "arena_base": 0, "arena_size": arena_size,
        "programs": [{"name": n, "index": prog_idx[n], "engine": 0,
                      "kern_slot": 0, "bufs": 0, "text": 0, "kern": 0,
                      "text_const": 0} for n in prog_names],
        "steps": [{"index": i, "program": s["program"],
                   "program_idx": prog_idx[s["program"]],
                   "engine": 0,
                   "bindings": groups.get(i, [])}
                  for i, s in enumerate(spec["steps"])],
        "slots": slots, "bindings": bindings, "values": values,
        "handles": handles, "emitted": emitted,
        "input_sets": input_sets, "output_sets": output_sets,
    }
    return ane_chain_plan.emit_image(plan)


def oracle(wdir, x, blocks):
    """fp64 multi-block reference: y <- Wd @ (silu(Wg@y) * (Wu@y))."""
    wg = np.load(os.path.join(wdir, "gate.npy")).astype(np.float64)
    wu = np.load(os.path.join(wdir, "up.npy")).astype(np.float64)
    wd = np.load(os.path.join(wdir, "down.npy")).astype(np.float64)
    y = x.astype(np.float64)
    for _ in range(blocks):
        g, u = wg @ y, wu @ y
        y = wd @ (g / (1 + np.exp(-g)) * u)
    return y


def main():
    if len(sys.argv) < 4:
        raise SystemExit(
            "usage: session_mlp_plan.py SESSION_BIN BASE_DIR X.npy "
            "[--rounds N] [--chain|--link|--no-link] [--verify] "
            "[--blocks N] [--save-out F] [--ref-out F] [--oracle DIR] "
            "[--stamps F] [--plan-dir DIR] [--max-progs N]")
    session_bin, base, x_path = sys.argv[1:4]
    rounds, mode, verify, blocks = 30, "chain", False, 1
    save_out = ref_out = oracle_dir = stamps_file = plan_dir = None
    max_progs = None
    i = 4

    def int_opt(name):
        if i + 1 >= len(sys.argv):
            raise SystemExit(f"{name} needs a value")
        try:
            return int(sys.argv[i + 1])
        except ValueError:
            raise SystemExit(
                f"{name} needs an integer, got {sys.argv[i + 1]!r}"
            ) from None

    def str_opt(name):
        if i + 1 >= len(sys.argv):
            raise SystemExit(f"{name} needs a value")
        return sys.argv[i + 1]

    while i < len(sys.argv):
        a = sys.argv[i]
        if a == "--rounds":
            rounds, i = int_opt("--rounds"), i + 2
        elif a == "--chain":
            mode, i = "chain", i + 1
        elif a == "--link":
            mode, i = "link", i + 1
        elif a == "--no-link":
            mode, i = "nolink", i + 1
        elif a == "--verify":
            verify, i = True, i + 1
        elif a == "--blocks":
            blocks, i = int_opt("--blocks"), i + 2
        elif a == "--save-out":
            save_out, i = str_opt("--save-out"), i + 2
        elif a == "--ref-out":
            ref_out, i = str_opt("--ref-out"), i + 2
        elif a == "--oracle":
            oracle_dir, i = str_opt("--oracle"), i + 2
        elif a == "--stamps":
            stamps_file, i = str_opt("--stamps"), i + 2
        elif a == "--plan-dir":
            plan_dir, i = str_opt("--plan-dir"), i + 2
        elif a == "--max-progs":
            max_progs, i = int_opt("--max-progs"), i + 2
        else:
            raise SystemExit(f"bad arg {a}")
    if rounds < 1:
        raise SystemExit("--rounds must be >= 1: no passes means no output")
    if blocks < 1:
        raise SystemExit("--blocks must be >= 1: per-block wall divides by it")
    if max_progs is not None and max_progs < 1:
        raise SystemExit("--max-progs must be >= 1")
    if stamps_file is None:
        stamps_file = os.path.join(
            base if os.path.isdir(base) else ".",
            "session_mlp_plan_stamps.json")

    mans = session_mlp.load_manifests(base)
    x = np.load(x_path).astype(np.float16)

    if mode == "nolink":
        # Matched A arm: the merged LINK driver runs the same blocks
        # with every edge host-round-tripped.
        cmd = [sys.executable, str(HERE / "session_mlp.py"),
               session_bin, base, x_path, "--rounds", str(rounds),
               "--no-link", "--blocks", str(blocks),
               "--stamps", stamps_file]
        if save_out:
            cmd += ["--save-out", save_out]
        raise SystemExit(subprocess.run(cmd).returncode)

    # Emit one ANCP image per block.
    plan_dir = plan_dir or tempfile.mkdtemp(prefix="mlp-plan-")
    Path(plan_dir).mkdir(parents=True, exist_ok=True)
    block_names = []
    for b in range(blocks):
        spec, names = block_spec(b, blocks)
        img = block_image(spec, names)
        path = os.path.join(plan_dir, f"block{b}.ancp")
        Path(path).write_bytes(img)
        block_names.append((names, path))

    # LOADIDX mirrors session_mlp.build_plan's load list: name ->
    # (anec path, n_ins, n_outs).
    loads = {}
    for b in range(blocks):
        sfx = f"b{b}"
        for pre, (manifest, od) in mans.items():
            for j, p in enumerate(manifest["programs"]):
                ins_csv = ",".join(
                    str(k) for k in range(len(p["inputs"]))) or "0"
                outs_csv = ",".join(
                    str(k) for k in range(len(p["outputs"]))) or "0"
                loads[f"{pre}{j}{sfx}"] = (
                    os.path.join(od, p["file"]), ins_csv, outs_csv)

    # Per-block CHAIN order = plan step order.
    chain_names = [[f"g{k}b{b}" for k in range(7)] +
                   [f"u{k}b{b}" for k in range(7)] +
                   [f"s0b{b}", f"s1b{b}"] +
                   [f"d{k}b{b}" for k in range(4)]
                   for b in range(blocks)]

    # Chunked sessions: the session name table holds <=250 names
    # (ANE_T6021_MAX_PROGRAMS), so a chain deeper than 12 blocks gets
    # one resident session per <=12-block span; the span boundary's
    # four down tiles cross the host pipe once per round. All chunk
    # sessions stay open across rounds -- every block's names stay
    # resident, only the boundary tiles round-trip.
    CHUNK = 12
    spans = [(s, min(s + CHUNK, blocks))
            for s in range(0, blocks, CHUNK)]

    def spawn(lock):
        sess = session_mlp.Session.__new__(session_mlp.Session)
        argv = [session_bin, "--lock", "/var/tmp/ane-run.lock"]
        if max_progs:
            argv += ["--max-progs", str(max_progs)]
        sess.proc = subprocess.Popen(argv, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE)
        if lock:
            sess.lock()
        return sess

    def load_block(sess, b):
        for nm in chain_names[b]:
            f, ins, outs = loads[nm]
            reply = sess.cmd(f"LOADIDX {nm} {f} {ins} {outs}")
            if not reply.startswith("OK LOADIDX"):
                raise RuntimeError(f"LOADIDX {nm}: {reply}")

    def plan_block(sess, b):
        reply = sess.cmd(f"PLAN {block_names[b][1]}")
        m = re.match(r"OK PLAN \S+ (\d+)", reply)
        if not m:
            raise RuntimeError(f"PLAN b{b}: {reply}")
        return int(m.group(1))

    def seam(sess, b):
        # Edge b-1 -> b: g/u{k}b.in0 borrows d{k}b-1.out0.
        n = 0
        for k in range(4):
            for pre in "gu":
                reply = sess.cmd(
                    f"LINK {pre}{k}b{b} 0 d{k}b{b - 1} out 0")
                if not reply.startswith("OK LINK"):
                    raise RuntimeError(f"LINK {pre}{k}b{b}: {reply}")
                n += 1
        return n

    x_wire = b"".join(
        pack(x[512 * k:512 * k + 512]) for _g in (0, 1)
        for k in range(4))

    sesses = []
    nlinks = 0
    try:
        for ci, (b0, b1) in enumerate(spans):
            sess = spawn(ci == 0)
            sesses.append(sess)
            for b in range(b0, b1):
                load_block(sess, b)
            for b in range(b0, b1):
                nlinks += plan_block(sess, b)
            # Internal seams only: an edge crossing the span boundary
            # is carried on the pipe (names live in another session).
            for b in range(b0 + 1, b1):
                nlinks += seam(sess, b)
        print(f"wired {nlinks} borrows "
              f"({nlinks - 8 * (blocks - len(spans))} via PLAN, "
              f"{8 * (blocks - len(spans))} seam LINKs) "
              f"over {len(spans)} session(s)", flush=True)

        stamps = []
        final_out = None
        for r in range(rounds):
            t0 = time.time()
            dev = 0.0
            carry = x_wire  # block 0 / span-head payload
            for ci, (b0, b1) in enumerate(spans):
                sess = sesses[ci]
                for b in range(b0, b1):
                    payload = carry if b == b0 else b""
                    # A span's last block answers its four down tiles
                    # on the wire (next span's carry or the product).
                    out_bytes = 4 * TILE_BYTES if b == b1 - 1 else 0
                    names = chain_names[b]
                    if mode == "chain":
                        eu, out = sess.chain(names, payload,
                                             out_bytes)
                        dev += eu / 1000.0
                    else:
                        out = b""
                        for nm in names:
                            pl = b""
                            if b == b0 and nm[0] in "gu" \
                                    and nm[1] in "0123":
                                pl = carry[int(nm[1])
                                           * TILE_BYTES:
                                           (int(nm[1]) + 1)
                                           * TILE_BYTES]
                                if nm[0] == "u":
                                    pl = carry[(4 + int(nm[1]))
                                               * TILE_BYTES:
                                               (5 + int(nm[1]))
                                               * TILE_BYTES]
                            outb = TILE_BYTES if (
                                b == b1 - 1 and nm[0] == "d") else 0
                            eu, seg = sess.call(nm, pl, outb)
                            dev += eu / 1000.0
                            out += seg
                    if b == b1 - 1:
                        carry = out
                # Next span's first block reads the carry as its
                # eight x tiles: d0..d3 for g0..g3, same for u0..u3.
                carry = carry + carry if b1 < blocks else carry
            final_out = carry
            stamps.append((round((time.time() - t0) * 1000, 2),
                           round(dev, 3)))
            print(f"pass {r}: wall {stamps[-1][0]} ms "
                  f"device {stamps[-1][1]} ms "
                  f"({stamps[-1][0] / blocks:.2f} ms/block)",
                  flush=True)
    finally:
        for sess in sesses:
            sess.quit()

    json.dump({"mode": mode, "blocks": blocks, "stamps": stamps,
               "plan_dir": plan_dir},
              open(stamps_file, "w"))
    if save_out and final_out:
        open(save_out, "wb").write(final_out)
        print(f"saved {len(final_out)} B -> {save_out}")
    if ref_out and final_out and os.path.exists(ref_out):
        ref = open(ref_out, "rb").read()
        expected = ref[-len(final_out):]
        if expected == final_out:
            print("VERIFY-OK PLAN output bit-exact vs LINK driver")
        else:
            a = np.frombuffer(expected, dtype="<f2")
            c = np.frombuffer(final_out, dtype="<f2")
            d = np.abs(a - c).max() if len(a) == len(c) else 9e9
            print(f"VERIFY-DIFF maxabs {float(d)}")
    elif verify:
        print("VERIFY-SKIP no reference")
    if oracle_dir and final_out:
        got = np.frombuffer(final_out, dtype="<f2")[
            :4 * STRIDE * 512].reshape(4, STRIDE * 512)
        got = got[:, ::STRIDE].reshape(-1)[:2048].astype(np.float64)
        if not np.all(np.isfinite(got)):
            print(f"oracle({blocks} blocks): NON-FINITE output")
            print("ORACLE-FAIL")
            sys.exit(1)
        ref = oracle(oracle_dir, x, blocks)
        d = float(np.abs(got - ref).max())
        print(f"oracle({blocks} blocks): maxdiff {d:.5f}")
        if d > 0.03:
            print("ORACLE-FAIL")
            sys.exit(1)
    print("ANE-MLP-PLAN-DONE")


if __name__ == "__main__":
    main()
