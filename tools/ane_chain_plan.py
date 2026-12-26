#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Zero-remap chain plan builder for multi-program H18 execution.

tools/ane_chain.py moves every intermediate through userspace: each step's
output bytes come back over CALL_MULTI_IO and the next step re-pins them.
A chain plan instead assigns every value a fixed slot in one shared arena
mapped once, so step N+1 reads the slot step N wrote - no host round-trip
per edge, which is what the Apple driver's chaining ABI does with its
program handle's input/output slot tables.

The builder takes the same spec as ane_chain.py plus the packs' surface
sizes, runs liveness on the produced/consumed graph, packs values into
arena slots (two values may share a slot only when their live ranges do
not overlap), and emits the parts below. A value passed from one step to
the next must fill the surface that reads it exactly: ane_chain.py
refuses a longer one and has the driver zero the rest of a shorter one,
and a plan has no host copy in which to do either.

  - a fixed-size ANCP plan image, capped at the decoded 0xa620-byte plan
    bound, holding the program, step, slot and binding tables plus the
    handle-table image;
  - the 0x1408-byte dual-bank handle table - two 64-entry banks of
    0x28-stride entries resolved and wired per submit;
  - per-step prime-request records at the decoded wire shapes
    (H11ANEInputBuffersReadyStruct, 0xc18 bytes;
    H11ANEBufferSetEnqueueRequestStruct, 0x28 bytes) - the userspace
    calls that prime the kernel's per-program slot tables before a
    chained SendRequest.

Which bytes are decoded versus modeled is documented in
receipts/2026-12-04-ane-chain-plan-abi/README.md. The ANCP image is this
project's own format: Apple's 0xa620 plan internals are not decoded, so
the image carries the information a driver needs under the same size
bound, not a byte-compatible Apple plan.

Usage: ane_chain_plan.py SPEC.json [-o plan.bin] [--json summary.json]
       [--dry]  - print the resolved arena map and bindings.
Program names must fit in 15 UTF-8 bytes without a NUL.
"""

import argparse
import json
import struct
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ane_chain import ChainError, read_anep_metadata, _resolve_layout

ANCP_MAGIC = 0x50434E41            # 'ANCP'
ANCP_VERSION = 1
ANCP_SIZE = 0xA620                 # the decoded plan-size bound

MAX_PROGRAMS = 64
MAX_PROGRAM_NAME_BYTES = 15        # char name[16], including the NUL
MAX_STEPS = 256
MAX_SLOTS = 64                     # handle-bank capacity
MAX_BINDINGS = 512
MAX_STEP_IO = 8                    # resident ABI per-call surface cap

GRANULE = 0x4000                   # io-surface alignment in the resident
                                   # ladder / DART granule

SLOT_FREE = 0xFFFFFFFF

# Image section map: header | programs | steps | slots | binds | handles
HDR_OFF, HDR_SIZE = 0x0000, 0x40
PROG_OFF, PROG_STRIDE = 0x0040, 0x40
STEP_OFF, STEP_STRIDE = PROG_OFF + MAX_PROGRAMS * PROG_STRIDE, 0x28
SLOT_OFF, SLOT_STRIDE = STEP_OFF + MAX_STEPS * STEP_STRIDE, 0x90
BIND_OFF, BIND_STRIDE = SLOT_OFF + MAX_SLOTS * SLOT_STRIDE, 0x18
HANDLE_OFF, HANDLE_SIZE = BIND_OFF + MAX_BINDINGS * BIND_STRIDE, 0x1408
assert HANDLE_OFF + HANDLE_SIZE <= ANCP_SIZE

# Decoded request-struct constants (receipt for provenance): the client
# primes per-program slot tables with these two calls; the kernel then
# posts the 0x209/0x20a messages itself.
INPUTS_READY_REQ_SIZE = 0xC18     # H11ANEInputBuffersReadyStruct
OUTPUT_ENQUEUE_REQ_SIZE = 0x28    # H11ANEBufferSetEnqueueRequestStruct
OUTPUT_SET_MAX = 0xD              # +0x14 index bound
HANDLE_TABLE_SIZE = 0x1408
HANDLE_BANK1_OFF = 0x008
HANDLE_BANK2_OFF = 0xA08
HANDLE_ENTRY_STRIDE = 0x28
HANDLE_BANK_CAP = 0x40


class PlanError(ChainError):
    pass


def _align(n, a=GRANULE):
    return (n + a - 1) & ~(a - 1)


def _collect_steps(spec):
    """Validate the producer graph; returns (values, step_ios).

    values: {name: {"size": int|None, "producer": int|-1, "last_use": int,
                    "emit": bool}}
    step_ios: [{"inputs": {surface_id: value}, "outputs": {surface_id:
               value}}].  Mirrors ChainRunner.run's checks so a plan and
    a run agree on what the spec means.
    """
    producers = {}
    for i, step in enumerate(spec["steps"]):
        if not isinstance(step, dict):
            raise PlanError("step %d is not an object" % i)
        if "program" not in step:
            raise PlanError("step %d has no 'program'" % i)
        engine = step.get("engine", 0)
        if not isinstance(engine, int) or isinstance(engine, bool) \
                or not 0 <= engine <= 0xFFFFFFFF:
            raise PlanError(
                "step %d: engine %r does not fit the u32 field" % (i, engine))
        for side in ("inputs", "outputs"):
            if not isinstance(step.get(side, {}), dict):
                raise PlanError("step %d: %r is not an object" % (i, side))
        for alias in step.get("outputs", {}).values():
            if alias in producers:
                raise PlanError("output %r is produced twice" % alias)
            producers[alias] = i
    data_names = set(spec.get("data", {}))
    for i, step in enumerate(spec["steps"]):
        for src in step.get("inputs", {}).values():
            if src not in data_names and src not in producers:
                raise PlanError(
                    "step %d: input %r is never produced" % (i, src))
            if producers.get(src, -1) >= i:
                raise PlanError(
                    "step %d: input %r is produced later" % (i, src))
    emit_names = set(spec.get("emit", {}))
    step_ios = []
    for i, step in enumerate(spec["steps"]):
        io = {}
        for side in ("inputs", "outputs"):
            io[side] = {}
            for s, v in (step.get(side) or {}).items():  # gated dict above
                try:
                    io[side][int(s)] = v
                except (TypeError, ValueError):
                    raise PlanError(
                        "step %d: surface id %r is not an integer"
                        % (i, s)) from None
        step_ios.append(io)
    values = {}
    for name in data_names:
        # The common input walk below extends every value's last use.
        values[name] = {"producer": -1,
                        "last_use": len(step_ios) if name in emit_names else 0,
                        "emit": name in emit_names, "size": None}
    for i, io in enumerate(step_ios):
        for v in io["outputs"].values():
            emitted = v in emit_names
            values[v] = {"producer": i,
                         "last_use": len(step_ios) if emitted else i,
                         "emit": emitted, "size": None}
    for i, io in enumerate(step_ios):
        for v in io["inputs"].values():
            ent = values[v]
            if not ent["emit"]:
                ent["last_use"] = max(ent["last_use"], i)
    return values, step_ios


def _pack_slots(values):
    """First-fit slot packing over live ranges; two values share a slot
    only when their [producer, last_use] intervals do not overlap.
    Returns (slots, arena_size); each value gains a "slot" index."""
    slots = []  # {"size":, "off":, "busy": [(lo,hi)], "names": []}
    occupied = []
    for name in sorted(values,
                       key=lambda n: (-(values[n]["size"] or 0), n)):
        ent = values[name]
        lo, hi = ent["producer"], ent["last_use"]
        # Bit zero is the pre-chain producer (-1); the last bit can be
        # the emit sentinel. Endpoints are inclusive: an input consumed
        # at step i must not alias an output written at that same step.
        live = ((1 << (hi - lo + 1)) - 1) << (lo + 1)
        placed = None
        for si, mask in enumerate(occupied):
            if not live & mask:
                occupied[si] = mask | live
                slot = slots[si]
                slot["busy"].append((lo, hi))
                slot["names"].append(name)
                slot["size"] = max(slot["size"], ent["size"])
                placed = si
                break
        if placed is None:
            if len(slots) >= MAX_SLOTS:
                raise PlanError(
                    "%d live-range-packed slots exceed the %d-entry "
                    "handle bank" % (len(slots) + 1, MAX_SLOTS))
            slots.append({"size": ent["size"], "busy": [(lo, hi)],
                          "names": [name], "off": None})
            occupied.append(live)
            placed = len(slots) - 1
        values[name]["slot"] = placed
    off = 0
    for slot in slots:
        slot["size"] = _align(slot["size"])
        slot["off"] = off
        off += slot["size"]
    return slots, off


def build_plan(spec, arena_base=0):
    """Resolve the spec into (plan dict, image bytes). Pure - no io."""
    if not isinstance(spec, dict):
        raise PlanError("spec must be a JSON object")
    # These land in fixed-width wire fields; a value struct.pack cannot
    # take raises a bare struct.error, not a PlanError naming the field.
    if not isinstance(arena_base, int) or isinstance(arena_base, bool) \
            or not 0 <= arena_base < 1 << 64:
        raise PlanError("arena_base must be an integer in 0..2**64-1")
    programs_spec = spec.get("programs", {})
    data_spec = spec.get("data", {})
    for key in ("programs", "data", "emit"):
        if not isinstance(spec.get(key, {}), dict):
            raise PlanError("%r must be an object" % key)
    steps = spec.get("steps")
    if not isinstance(steps, list):
        raise PlanError("spec needs a 'steps' list")
    programs, descriptors = {}, {}
    for name, pspec in programs_spec.items():
        if not isinstance(pspec, dict) \
                or not isinstance(pspec.get("file"), str):
            raise PlanError("program %r needs a 'file' path" % name)
        path = Path(pspec["file"])
        # Aliases in this plan can share decoding, but their layout/IOVA
        # overrides are per program. Don't cache payloads or across builds.
        if path not in descriptors:
            secs, ios = read_anep_metadata(path)
            inputs = {sid: size for sid, direction, size, off, copied in ios
                      if direction == 0 and not off and not copied}
            outputs = {sid: size for sid, direction, size, _off, _copied in ios if direction == 1}
            descriptors[path] = secs, ios, inputs, outputs
        secs, ios, inputs, outputs = descriptors[path]
        programs[name] = {
            "inputs": inputs, "outputs": outputs,
            "layout": _resolve_layout(name, pspec, secs, ios)}
    if len(programs) > MAX_PROGRAMS:
        raise PlanError("%d programs exceed the %d-entry table"
                        % (len(programs), MAX_PROGRAMS))
    data = {}
    for name, src in data_spec.items():
        if not isinstance(src, dict) or ("file" in src) == ("hex" in src):
            raise PlanError(
                "data %r needs exactly one of 'file' and 'hex'" % name)
        field = "file" if "file" in src else "hex"
        if not isinstance(src[field], str):
            raise PlanError(
                "data %r: %r must be a string" % (name, field))
        try:
            data[name] = (Path(src["file"]).read_bytes() if "file" in src
                          else bytes.fromhex(src["hex"]))
        except ValueError:
            raise PlanError("data %r: invalid hex" % name) from None
    if len(steps) > MAX_STEPS:
        raise PlanError("%d steps exceed the %d-entry table"
                        % (len(steps), MAX_STEPS))
    values, step_ios = _collect_steps(spec)
    seen_programs = set()
    for i, step in enumerate(steps):
        pname = step["program"]
        if pname in seen_programs:
            raise PlanError(
                "step %d: program %r is used at more than one step; the "
                "session's borrows apply per program name" % (i, pname))
        seen_programs.add(pname)
    for name, blob in data.items():
        if name in values:
            values[name]["size"] = len(blob)
    bindings = []
    for i, (step, io) in enumerate(zip(steps, step_ios)):
        pname = step["program"]
        program = programs.get(pname)
        if program is None:
            raise PlanError("step %d: unknown program %r" % (i, pname))
        ins, outs = program["inputs"], program["outputs"]
        if len(io["inputs"]) > MAX_STEP_IO or \
                len(io["outputs"]) > MAX_STEP_IO:
            raise PlanError("step %d: more than %d io surfaces per call"
                            % (i, MAX_STEP_IO))
        for sid, value in sorted(io["inputs"].items()):
            if sid not in ins:
                raise PlanError(
                    "step %d: surface %d is not a plain input surface"
                    % (i, sid))
            ent, want = values[value], ins[sid]
            if ent["producer"] >= 0:
                if ent["size"] != want:
                    raise PlanError(
                        "step %d: input %r has %d bytes from step %d, "
                        "surface %d reads %d; a plan passes a value whole"
                        % (i, value, ent["size"], ent["producer"], sid,
                           want))
            elif len(data[value]) > want:
                raise PlanError(
                    "step %d: %d input bytes exceed surface %d (%d)"
                    % (i, len(data[value]), sid, want))
            # A partially filled data input still needs the surface's
            # full size in the arena: the prime records wire only the
            # slot's iova, and the program's surface descriptor declares
            # the read size, so an undersized slot lets the read run
            # into the next slot's live bytes.
            ent["size"] = max(ent["size"] or 0, want)
            bindings.append({"step": i, "surface": sid, "dir": 0,
                             "value": value})
        for sid, value in sorted(io["outputs"].items()):
            if sid not in outs:
                raise PlanError(
                    "step %d: surface %d is not an output surface"
                    % (i, sid))
            values[value]["size"] = outs[sid]
            bindings.append({"step": i, "surface": sid, "dir": 1,
                             "value": value})
        if io["outputs"] and not io["inputs"]:
            raise PlanError(
                "step %d: reading outputs needs explicit inputs "
                "(the embedded call returns no surface bytes)" % i)
    for name, ent in values.items():
        if ent["size"] is None:
            raise PlanError("value %r never reaches a program surface"
                            % name)
    for name in spec.get("emit", {}):
        if name not in values:
            raise PlanError("emit %r is never produced" % name)
    if len(bindings) > MAX_BINDINGS:
        raise PlanError("%d bindings exceed the %d-entry table"
                        % (len(bindings), MAX_BINDINGS))
    slots, arena_size = _pack_slots(values)

    prog_names = sorted(programs)
    prog_idx = {n: i for i, n in enumerate(prog_names)}
    # Contiguous per-step binding groups in table order.
    order = sorted(bindings,
                   key=lambda b: (b["step"], b["dir"], b["surface"]))
    groups = {}
    for j, b in enumerate(order):
        groups.setdefault(b["step"], []).append(j)
    emitted = [n for n in spec.get("emit", {}) if n in values]
    handles = {"bank1": [], "bank2": []}
    for si, slot in enumerate(slots):
        handles["bank1"].append(
            {"handle": si + 1, "off": slot["off"], "size": slot["size"]})
    for j, name in enumerate(emitted):
        slot = slots[values[name]["slot"]]
        handles["bank2"].append(
            {"handle": 0x100 + j, "off": slot["off"], "size": slot["size"]})
    if len(handles["bank2"]) > HANDLE_BANK_CAP:
        raise PlanError("bank 2 exceeds %d handles" % HANDLE_BANK_CAP)
    # Slot tables: the decoded ABI indexes a per-program input table and
    # a <=0xd-entry output-set table; the plan's ordinals are the
    # distinct bound slots in slot order.
    input_sets = {si: k for k, si in enumerate(sorted(
        {values[b["value"]]["slot"]
         for b in order if b["dir"] == 0}))}
    output_sets = {si: k for k, si in enumerate(sorted(
        {values[b["value"]]["slot"]
         for b in order if b["dir"] == 1}))}
    if len(output_sets) > OUTPUT_SET_MAX:
        raise PlanError("%d output sets exceed the %d-entry "
                        "output-set table" % (len(output_sets),
                                              OUTPUT_SET_MAX))

    plan = {
        "arena_base": arena_base, "arena_size": arena_size,
        "programs": [{"name": n, "index": prog_idx[n],
                      "engine": min((s.get("engine", 0) for s in steps
                                     if s["program"] == n), default=0),
                      **programs[n]["layout"]} for n in prog_names],
        "steps": [{"index": i, "program": s["program"],
                   "program_idx": prog_idx[s["program"]],
                   "engine": s.get("engine", 0),
                   "bindings": groups.get(i, [])}
                  for i, s in enumerate(steps)],
        "slots": slots, "bindings": order, "values": values,
        "handles": handles, "emitted": emitted,
        "input_sets": input_sets, "output_sets": output_sets}
    return plan, emit_image(plan)


def emit_image(plan):
    """The ANCP fixed image: header, four tables, handle image, zero pad
    to the 0xa620 plan bound."""
    img = bytearray(ANCP_SIZE)
    struct.pack_into("<6I2Q", img, HDR_OFF,
                     ANCP_MAGIC, ANCP_VERSION,
                     len(plan["programs"]), len(plan["steps"]),
                     len(plan["slots"]), len(plan["bindings"]),
                     plan["arena_base"], plan["arena_size"])
    for i, p in enumerate(plan["programs"]):
        r = PROG_OFF + i * PROG_STRIDE
        # PLAN resolves this field as a C string against the exact LOAD
        # name. Never shorten it to make it fit in the fixed field.
        program_name = p["name"]
        if not program_name or "\0" in program_name:
            raise PlanError(
                f"program name {program_name!r} must not be empty or contain NUL")
        name = program_name.encode("utf-8")
        if len(name) > MAX_PROGRAM_NAME_BYTES:
            raise PlanError(
                f"program name {program_name!r} exceeds {MAX_PROGRAM_NAME_BYTES} UTF-8 bytes")
        struct.pack_into("<Q", img, r, 0)          # handle: run-time
        img[r + 8:r + 8 + len(name)] = name
        struct.pack_into("<2I4Q", img, r + 0x18,
                         p["engine"], p["kern_slot"],
                         p["bufs"], p["text"], p["kern"], p["text_const"])
    for i, s in enumerate(plan["steps"]):
        r = STEP_OFF + i * STEP_STRIDE
        binds = s["bindings"]
        struct.pack_into("<4I2Q", img, r,
                         s["program_idx"], s["engine"],
                         binds[0] if binds else SLOT_FREE, len(binds),
                         0, 0)
    for i, slot in enumerate(plan["slots"]):
        r = SLOT_OFF + i * SLOT_STRIDE
        name = slot["names"][0].encode()[:31]
        lo = min(b[0] for b in slot["busy"])
        hi = max(b[1] for b in slot["busy"])
        struct.pack_into("<2Q2I", img, r,
                         slot["off"], slot["size"],
                         lo & 0xFFFFFFFF, hi & 0xFFFFFFFF)
        img[r + 0x18:r + 0x18 + len(name)] = name
        struct.pack_into("<I", img, r + 0x38, len(slot["names"]))
    for j, b in enumerate(plan["bindings"]):
        r = BIND_OFF + j * BIND_STRIDE
        struct.pack_into("<4IQ", img, r,
                         b["surface"], b["dir"],
                         plan["values"][b["value"]]["slot"], b["step"], 0)
    img[HANDLE_OFF:HANDLE_OFF + HANDLE_SIZE] = handle_table(plan)
    used = max(BIND_OFF + len(plan["bindings"]) * BIND_STRIDE,
               HANDLE_OFF + HANDLE_SIZE)
    crc = zlib.crc32(bytes(img[HDR_SIZE:used])) & 0xFFFFFFFF
    struct.pack_into("<I", img, HDR_OFF + 0x28, crc)
    return bytes(img)


def handle_table(plan):
    """The decoded 0x1408-byte dual-bank handle table: {count1, count2,
    bank1[64] @ 0x08, bank2[64] @ 0xa08}, each entry 0x28 bytes."""
    tab = bytearray(HANDLE_TABLE_SIZE)
    b1, b2 = plan["handles"]["bank1"], plan["handles"]["bank2"]
    struct.pack_into("<2I", tab, 0, len(b1), len(b2))
    for bank, base in ((b1, HANDLE_BANK1_OFF), (b2, HANDLE_BANK2_OFF)):
        for j, h in enumerate(bank):
            r = base + j * HANDLE_ENTRY_STRIDE
            struct.pack_into("<2I2Q", tab, r, h["handle"], 0,
                             h["off"], h["size"])
    return bytes(tab)


def inputs_ready_request(step, plan):
    """One step's decoded 0xc18 H11ANEInputBuffersReadyStruct: {client
    handle, program handle, seq, count, u32 index[256], u64 addr[256],
    extra-count}. The index array carries plan input-set ordinals; the
    address array carries arena iovas. The kernel posts the 0x209
    message itself."""
    ins = [plan["bindings"][j] for j in step["bindings"]
           if plan["bindings"][j]["dir"] == 0]
    if not ins:
        return b""
    rec = bytearray(INPUTS_READY_REQ_SIZE)
    struct.pack_into("<Q", rec, 0x08, step["program_idx"] + 1)
    struct.pack_into("<2I", rec, 0x10, step["index"], len(ins))
    for k, b in enumerate(ins):
        slot_i = plan["values"][b["value"]]["slot"]
        slot = plan["slots"][slot_i]
        struct.pack_into("<I", rec, 0x18 + k * 4,
                         plan["input_sets"][slot_i])
        struct.pack_into("<Q", rec, 0x418 + k * 8,
                         plan["arena_base"] + slot["off"])
    return bytes(rec)


def output_enqueue_requests(step, plan):
    """One decoded 0x28 H11ANEBufferSetEnqueueRequestStruct per output
    binding: {client handle, program handle, set index <0xd, addr,
    flag, open-loop flag}. The kernel posts the 0x20a message itself."""
    recs = []
    for j in step["bindings"]:
        b = plan["bindings"][j]
        if b["dir"] != 1:
            continue
        slot_i = plan["values"][b["value"]]["slot"]
        slot = plan["slots"][slot_i]
        rec = bytearray(OUTPUT_ENQUEUE_REQ_SIZE)
        struct.pack_into("<Q", rec, 0x08, step["program_idx"] + 1)
        struct.pack_into("<I", rec, 0x14, plan["output_sets"][slot_i])
        struct.pack_into("<Q", rec, 0x18,
                         plan["arena_base"] + slot["off"])
        recs.append(bytes(rec))
    return recs


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("spec", help="the chain spec JSON (ane_chain format)")
    ap.add_argument("-o", "--out", help="write the ANCP plan image")
    ap.add_argument("--json", dest="json_out",
                    help="write the resolved plan summary as JSON")
    ap.add_argument("--arena-base", default="0",
                    help="arena iova base (default 0 = relative offsets)")
    ap.add_argument("--dry", action="store_true",
                    help="print the resolved plan; write nothing")
    args = ap.parse_args()
    try:
        spec = json.loads(Path(args.spec).read_text())
        plan, image = build_plan(spec, arena_base=int(args.arena_base, 0))
    except (OSError, ValueError, ChainError) as error:
        print(f"ane_chain_plan: {error}", file=sys.stderr)
        return 2
    if args.dry:
        print("arena: base %#x, %d bytes, %d slots"
              % (plan["arena_base"], plan["arena_size"],
                 len(plan["slots"])))
        for i, s in enumerate(plan["slots"]):
            print("  slot %d: off %#x size %#x  values %s"
                  % (i, plan["arena_base"] + s["off"], s["size"],
                     ", ".join(s["names"])))
        for s in plan["steps"]:
            binds = [(b["dir"], b["surface"], b["value"])
                     for b in (plan["bindings"][j] for j in s["bindings"])]
            print("step %d: engine %d %s binds %s"
                  % (s["index"], s["engine"], s["program"], binds))
        print("image: %d bytes (bound %#x), handles %d+%d"
              % (len(image), ANCP_SIZE, len(plan["handles"]["bank1"]),
                 len(plan["handles"]["bank2"])))
        return 0
    if args.out:
        Path(args.out).write_bytes(image)
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(plan, indent=2))
    if not args.out and not args.json_out:
        print("nothing to write (use -o, --json or --dry)",
              file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
