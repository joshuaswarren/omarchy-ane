#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""hwx2anep: turn a mil-hwxc HWX program into the ANEP program file the
ane/h18 loader takes (hs_prog=1, prog_fw).

The shipped packer (tools/ane-prog-pack) only builds a program file from an
ANEC, and mil-hwxc refuses `--format anec` for H18 ("H18 artifact format must
be 'hwx'"). The loader, however, reads a program file whose sections are the
HWX's own (ane/h18/ane_h18_main.c: prog_iova_text maps section 3, the task
stream; prog_text_const optionally copies the first 0x4000 bytes of
section 2; prog_iova_kern takes the weights behind those 0x4000 bytes).
This converter writes that file straight from the HWX.

File format (ane-prog-pack's writer, read back by the driver's
ane_h18_prog_parse):

    +0x00 u32 magic 'ANEP' | u32 version 1 | u32 nsec | u32 nio
    +0x10 u64 file size | u64 reserved
    +0x20 nsec records of 0x20: u32 section id | u32 0 | u64 size |
           u64 offset (16 byte aligned) | u64 0
    then nio records of 0x20: u32 buffer id | u32 direction (0 in, 1 out,
           2 scratch) | u64 size | u64 data offset | u64 data size
    then the payloads, each 16 byte aligned.

Section ids follow the loader's expectations, not the T6021 builder's:
id 2 carries the const (first 0x4000 bytes) and, behind it, the weights;
id 3 carries the task stream. Native H18 packs and streams over 16 KiB
include __const at its compiled offset in section 3. Use text_const=0
for these packs. Buffers keep their manifest ids in HWX reference order.

Supported HWX subtypes: 9 (H17 - the T6050/T814x ANE generation), 10 (H18),
11 (H18G, with --h18g for its PE-write retarget). H17 specifics: its
__FVMLIB buffer surfaces record the manifest's logicalBytes, not the
16 KiB-floored allocationBytes, and a matmul program binds io on the
device-proven H14 matvec slot order (kern at slot 1, output at slot 4,
input at slot 5 - fixtures/h14-anec/matvec/operation.bin), not the
elementwise order.

Usage:
    hwx2anep.py --hwx program.hwx --manifest manifest.json -o prog.bin
"""
import argparse
import json
import struct
import sys

HWX_MAGIC = 0xBEEFFACE
H17_SUBTYPE = 9
H18_SUBTYPE = 10
H18G_SUBTYPE = 11
SUPPORTED_SUBTYPES = (H17_SUBTYPE, H18_SUBTYPE, H18G_SUBTYPE)
SUBTYPE_NAMES = {H17_SUBTYPE: "H17", H18_SUBTYPE: "H18", H18G_SUBTYPE: "H18G"}
# PE scatter subtarget word (ane/h18/ane_h18_main.c state-3 trap receipts,
# 2026-12-06): the H18 compiler emits 0x80021241; M6 (H18G) silicon traps
# state-3 on it. The task stream must carry 0x80021242 on H18G boards.
H18_SUBTARGET_WORD = 0x80021241
H18G_SUBTARGET_WORD = 0x80021242
# Multi-task store record (m6 boot 16ce3766 receipt): emits whose task
# stream header declares more than one task (stream word 11 = 7 on the
# 64-row matvec) carry a different second write site - 0x80049240 instead
# of the second 0x80021241. On H18G that record needs the same +1
# retarget (one register slot); without it the call returns success but
# the engine writes nothing, with it the stream executes and stores real
# output. The identical word in a single-task stream (clip/elu elementwise
# at word 47, the matvec fixture at word 144) is a different record that
# H18G already runs as-is, so the retarget applies to multi-task streams
# only.
H18_MT_STORE_WORD = 0x80049240
H18G_MT_STORE_WORD = 0x80049241
ANEP_MAGIC = 0x50454E41      # 'ANEP', ane/h18/ane_h18.h:127
ANEP_VERSION = 1
ANEP_MAX_SECS = 9
ANEP_MAX_IO = 8
ANEP_MAX_BUF = 0x4000000     # 64 MiB
CONST_BYTES = 0x4000         # the loader's const window (prog_text_const)
DTYPE_BYTES = {"float16": 2, "float32": 4, "int8": 1, "uint8": 1}
TILE_STRIDE = 64
FIXED_IOVA_LIMIT = 0xE0000000  # ane/h18/ane_h18_progtab.h ANE_H18_FIXED_IOVA_LIMIT


def cstring(raw):
    return raw.split(b"\0", 1)[0].decode("utf-8", "replace")


def parse_hwx(data):
    """Return (subtype, sections, buffer_refs) from an HWX container.

    sections: {(segment, section): {"addr", "size", "offset"}}
    buffer_refs: [(address, name)] in file order.
    """
    if len(data) < 32:
        raise ValueError("HWX shorter than its header")
    magic, _, subtype, _, command_count, command_bytes, _, _ = \
        struct.unpack_from("<8I", data, 0)
    if magic != HWX_MAGIC:
        raise ValueError("invalid HWX magic 0x%08x" % magic)
    if 32 + command_bytes > len(data):
        raise ValueError("the load command table does not fit in the file")
    sections = {}
    refs = []
    cursor = 32
    for _ in range(command_count):
        if cursor + 8 > 32 + command_bytes:
            raise ValueError("load command at 0x%x is out of range" % cursor)
        command, command_size = struct.unpack_from("<2I", data, cursor)
        if command_size < 8 or cursor + command_size > 32 + command_bytes:
            raise ValueError("load command at 0x%x is out of range" % cursor)
        if command == 0x19:            # LC_SEGMENT_64
            if command_size < 72:
                raise ValueError("segment command at 0x%x is too short" % cursor)
            fields = struct.unpack_from("<2I16s4Q4I", data, cursor)
            segment = cstring(fields[2])
            filesize = fields[6]
            section_count = fields[-2]
            if section_count * 80 > command_size - 72:
                raise ValueError("segment at 0x%x declares sections outside "
                                 "the command" % cursor)
            sc = cursor + 72
            for index in range(section_count):
                sf = struct.unpack_from("<16s16s2Q8I", data, sc)
                name = cstring(sf[0])
                addr, size, offset = sf[2], sf[3], sf[4]
                if filesize and (offset + size > len(data)):
                    raise ValueError("section %s/%s runs past the file"
                                     % (segment, name))
                # A segment can hold several sections with the same name
                # (the HWX has two __FVMLIB/__const surfaces), so keep them
                # all.
                sections.setdefault((segment, name), []).append(
                    {"addr": addr, "size": size, "offset": offset})
                sc += 80
        elif command == 0x40 and command_size == 0x20:
            address = struct.unpack_from("<Q", data, cursor + 0x10)[0]
            refs.append((address, cstring(data[cursor + 0x18:cursor + 0x20])))
        cursor += command_size
    return subtype, sections, refs


def one(sections, key):
    """The single section with that (segment, name), or None."""
    found = sections.get(key, [])
    return found[0] if len(found) == 1 else None


def match_buffers(refs, inputs, outputs, sections, subtype=H18_SUBTYPE):
    """Match the HWX's buffer references to the manifest's entries.

    The references carry an address and a name ('input0', 'output0'); the
    manifest carries the buffer id, the MIL name and the allocation size.
    Neither list is trusted on its own: every reference must find the
    manifest entry of the same kind (by name when the names agree, by kind
    otherwise), the HWX surface must match the allocation, logical size
    or H18 tile footprint, and the addresses must form the ladder the
    loader maps them on - consecutive, 16 KiB aligned, each step the
    aligned size of the previous buffer.

    H17 (subtype 9) writes compact __FVMLIB surfaces: the section size is
    the manifest's logicalBytes, not the 16 KiB-floored allocationBytes
    (measured on mil-hwxc --target H17 emits: [1,256] and [1,1024] fp16
    inputs both declare allocationBytes 16384 while their __FVMLIB
    sections carry 512 and 2048 bytes).
    """
    if len(refs) != len(inputs) + len(outputs):
        raise ValueError("the HWX names %d buffers, the manifest %d inputs "
                         "and %d outputs" % (len(refs), len(inputs),
                                             len(outputs)))
    surfaces = {}
    for (segment, name), infos in sections.items():
        if segment == "__FVMLIB":
            for info in infos:
                surfaces[info["addr"]] = info["size"]

    entries = [(entry, 0) for entry in inputs] + [(entry, 1) for entry in outputs]
    by_name = {}
    for entry, kind in entries:
        by_name.setdefault(entry.get("name", ""), []).append((entry, kind))

    def kind_of(ref_name):
        lowered = ref_name.lower()
        if lowered.startswith("input"):
            return 0
        if lowered.startswith("output"):
            return 1
        # mil-hwxc packages name buffers positionally, but direct captures
        # keep the MIL tensor names; the manifest resolves the direction.
        named = by_name.get(ref_name)
        if named:
            return named[0][1]
        raise ValueError("buffer reference %r names no direction" % ref_name)

    ios = []
    used = set()
    for position, (address, ref_name) in enumerate(refs):
        kind = kind_of(ref_name)
        candidates = [item for item in entries
                      if item[1] == kind and id(item[0]) not in used]
        if not candidates:
            raise ValueError("buffer reference %r has no manifest entry"
                             % ref_name)
        # Prefer an exact name match; otherwise take the first free entry of
        # the same kind and let the address and size checks confirm it.
        match = None
        for entry, entry_kind in candidates:
            if entry.get("name") == ref_name:
                match = (entry, entry_kind)
                break
        if match is None:
            match = candidates[0]
        entry, _ = match
        used.add(id(entry))
        size = entry["allocationBytes"]
        surface = surfaces.get(address)
        if surface is None:
            raise ValueError("buffer reference %r at 0x%x has no __FVMLIB "
                             "surface" % (ref_name, address))
        logical = entry.get("logicalBytes")
        if surface != size and surface != logical:
            # H18 can describe a dense tensor in the manifest but reserve
            # one sector per element in __FVMLIB. Map the entire surface.
            width = DTYPE_BYTES.get(entry.get("dtype"))
            if (subtype != H18_SUBTYPE or not width or not logical
                    or logical % width or surface != logical // width * TILE_STRIDE):
                raise ValueError("buffer reference %r at 0x%x covers %d bytes, "
                                 "the manifest says %d" % (ref_name, address,
                                                           surface, size))
            size = max(size, surface)
        if position:
            previous = ios[-1]
            step = (previous["size"] + 0x3FFF) & ~0x3FFF
            if address != previous["addr"] + step:
                raise ValueError("buffer reference %r at 0x%x does not follow "
                                 "0x%x by its aligned size 0x%x"
                                 % (ref_name, address, previous["addr"], step))
            if address % 0x4000:
                raise ValueError("buffer reference %r at 0x%x is not 16 KiB "
                                 "aligned" % (ref_name, address))
        ios.append({"id": entry["index"], "dir": kind, "size": size,
                    "addr": address, "name": ref_name,
                    "logical": logical or size,
                    "dense": logical is not None,
                    "dtype": entry.get("dtype")})
    return ios


def build(hwx, manifest, input_data=None, h18g=False, iova_base=None):
    """Build the ANEP bytes from an HWX image and its compile manifest.

    input_data: raw bytes embedded into the input buffers' data regions
    (little-endian fp16 order); without it input buffers are zero filled.

    iova_base: place the program's whole compiled VM at this fixed IOVA
    (16 KiB aligned, below 0xe0000000 - the driver's
    ANE_H18_FIXED_IOVA_LIMIT). The HWX emits one consecutive VM for the
    io ladder, the task stream and the kern, and the resident session
    refuses a retain whose fixed ranges overlap a live slot - so packs
    that must stay resident together need disjoint windows. The ladder
    is rebased at iova_base and every word in the task stream and the
    const/kern section that equals a compiled address is shifted by the
    same delta, matching the PE-write retarget's model: the plan then
    reports the addresses the retain opts (iova_bufs / iova_text /
    iova_kern) must carry.

    h18g: retarget the task stream's H18 PE-write records from 0x4904/0x4910
    to the H18G registers 0x4908/0x4914 (the mil-hwx-compiler H18G encoder
    writes 0x80020000 | reg/4 at the same slots; the M6 engine's exec queue
    hangs on the H18 addresses), bind the
    operation section's slots to the H18-emitted task's io ports (loads on
    slot 6, stores on slot 7 - the H14 fixture's 4/5 leave the call a
    zero-io no-op), and write embedded input in the engine's tile layout
    (one fp16 element per 64-byte sector, element k at byte k*64, which is
    why the manifest's allocationBytes is 64x an fp16). Proven end to end
    on relu-c512 (m6 boot 23a8dae9, digest 5af9122c92e63d25, bit-exact
    against the CPU reference).
    """
    subtype, sections, refs = parse_hwx(hwx)
    if subtype not in SUPPORTED_SUBTYPES:
        raise ValueError("HWX subtype 0x%04x is not %s (%s)"
                         % (subtype, "/".join(SUBTYPE_NAMES.values()),
                            ", ".join("0x%04x" % s
                                      for s in SUPPORTED_SUBTYPES)))
    text = one(sections, ("__TEXT", "__text"))
    const = one(sections, ("__TEXT", "__const"))
    if text is None:
        raise ValueError("the HWX has no __TEXT/__text section")
    if const is None:
        raise ValueError("the HWX has no __TEXT/__const section")
    if const["size"] < CONST_BYTES:
        raise ValueError("__TEXT/__const is %d bytes, the loader's const "
                         "window is %d" % (const["size"], CONST_BYTES))
    # Section 2 has one record but two spans. Keep the unmodified kernel
    # weights as a view until assembling the final ANEP image.
    image = memoryview(hwx)
    sec2_const = image[const["offset"]:const["offset"] + CONST_BYTES]
    kern = one(sections, ("__KERN_0", "__kern_0")) or \
        one(sections, ("__FVMLIB", "__KERN_0")) or \
        one(sections, ("__KERN", "__KERN_0"))
    sec2_kern = (image[kern["offset"]:kern["offset"] + kern["size"]]
                 if kern is not None else b"")
    # Only the stream contains PE writes. Append the same const window
    # as section 2 after relocation, never scan it as instructions.
    sec3 = bytearray(image[text["offset"]:text["offset"] + text["size"]])
    const_offset = const["addr"] - text["addr"]
    # The loader's separate 16 KiB copy must fit in the first 32 KiB.
    if const_offset < len(sec3):
        raise ValueError("__TEXT/__const overlaps the task stream")
    inline_const = (subtype == H18_SUBTYPE and not h18g) or const_offset > CONST_BYTES
    text_size = const_offset + CONST_BYTES if inline_const else len(sec3)
    if text_size > ANEP_MAX_BUF:
        raise ValueError("section 3 is larger than the loader allows")
    retargeted = 0
    retarget = h18g or subtype == H18G_SUBTYPE
    multitask = len(sec3) >= 48 and \
        struct.unpack_from("<I", sec3, 44)[0] > 1
    found = 0
    for off in range(0, len(sec3) - 3, 4):
        word, = struct.unpack_from("<I", sec3, off)
        if multitask and word == H18_MT_STORE_WORD:
            found += 1
            if retarget:
                struct.pack_into("<I", sec3, off, H18G_MT_STORE_WORD)
                retargeted += 1
            continue
        if word & 0xffff0000 != 0x80020000:
            continue
        reg = (word & 0xffff) * 4
        if reg == 0x4904 or reg == 0x4910:
            found += 1
            if retarget:
                struct.pack_into("<I", sec3, off, word + 1)
                retargeted += 1
    if retarget and not found:
        # mul/add-shaped streams carry no scatter write at all and run
        # unpatched; only warn, do not fail the conversion.
        print("hwx2anep: --h18g: no H18 PE-write records "
              "(0x4904/0x4910) in the task stream, left as is",
              file=sys.stderr)
    elif not retarget and found and subtype == H18_SUBTYPE:
        # An H18-subtype stream wrapped without --h18g keeps the
        # 0x80021241-class PE-write words that trap H18G silicon at
        # state-3 (the procedure call hangs) and, in a multi-task
        # stream, the 0x80049240 store that returns success with no
        # writes. The pack is still correct for H18 silicon - warn,
        # do not fail.
        print("hwx2anep: %d H18 PE-write record(s) in an H18-subtype "
              "stream; pass --h18g for M6 (H18G) targets" % found,
              file=sys.stderr)
    # retargeted counts every H18 reg-write site this pass flipped to its
    # H18G word (0x80021241 -> 0x80021242 at 0x4904-class records;
    # 0x80021244 -> 0x80021245 at 0x4910-class records). Both mv18 trap
    # sites (0x24430, 0x24588) are 0x4904-class, so the aligned pass covers
    # them. An unaligned byte scan could only hit coincidental data bytes,
    # so there is deliberately no residual sweep.

    inputs = sorted(manifest["inputs"], key=lambda i: i["index"])
    outputs = sorted(manifest["outputs"], key=lambda o: o["index"])
    ios = match_buffers(refs, inputs, outputs, sections, subtype)

    if h18g or subtype == H18G_SUBTYPE:
        # The H18G engine performs buffer io tile-strided: one element per
        # 64-byte sector, so a surface must declare 64 bytes per element -
        # every proven pack's io record is elements * 64 (mv18p 256 -> 16
        # KiB, relu-c512 512 -> 32 KiB). Elementwise emits already declare
        # that stride in allocationBytes, but the H18 matvec encoder writes
        # dense allocationBytes (elements * dtype bytes). A dense-declared
        # surface lets the engine's tile io run far past the window - the
        # w82 big-shape packs declared 128 KiB where the footprint is 4 MiB
        # and the overflow scribbled host memory (m6 c8086935 oops).
        for entry in ios:
            if not entry["dense"]:
                # No logicalBytes in the manifest: the emit already
                # counts the 64-byte stride in allocationBytes
                # (elementwise H18G emits, e.g. relu-c512's 512 -> 32
                # KiB). Expanding again would 32x the surface.
                continue
            if not entry["dtype"]:
                # The element width sizes the surface; guessing fp16
                # would silently halve an int8 buffer.
                raise ValueError("buffer %d is dense-declared but names "
                                 "no dtype" % entry["id"])
            width = DTYPE_BYTES.get(entry["dtype"])
            if width is None:
                raise ValueError("buffer %d dtype %r has no known element "
                                 "width" % (entry["id"], entry["dtype"]))
            entry["size"] = (entry["logical"] // width) * TILE_STRIDE
        # The loader maps buffers consecutively from prog_iova_bufs, each
        # after the previous buffer's aligned ANEP size
        # (ane/h18/ane_h18_main.c ane_h18_io_at) - an expansion shifts
        # every later buffer off its compiled HWX address. Recompute the
        # ladder so the plan reports the positions the driver will map;
        # compiled_addr keeps the address the stream was built against.
        at = ios[0]["addr"] if ios else 0
        for entry in ios:
            entry["compiled_addr"] = entry["addr"]
            entry["addr"] = at
            at += (entry["size"] + 0x3FFF) & ~0x3FFF

    if iova_base is not None:
        # Re-anchor the whole fixed-IOVA window at iova_base so packs
        # that must stay resident together carry disjoint ranges. The
        # resident session maps buffers consecutively from
        # opts.iova_bufs and refuses a retain whose ranges overlap a
        # live slot, so the emitted plan below is what the caller
        # passes back (ane/h18/ane_h18_progtab.h ane_h18_res_opts).
        if (isinstance(iova_base, bool) or not isinstance(iova_base, int)
                or iova_base <= 0 or (iova_base & 0x3FFF)
                or iova_base >= FIXED_IOVA_LIMIT):
            raise ValueError("--iova-base must be a positive 16 KiB aligned "
                             "address below 0xe0000000")
        if not ios:
            raise ValueError("--iova-base needs a program with io buffers")
        anchor = ios[0]["addr"]
        rebased = 0
        addr_map = {}
        rebased_addrs = []
        for entry in ios:
            new_addr = entry["addr"] + (iova_base - anchor)
            rebased_addrs.append(new_addr)
            addr_map[entry.get("compiled_addr", entry["addr"])] = new_addr
        ladder_end = rebased_addrs[-1] + \
            ((ios[-1]["size"] + 0x3FFF) & ~0x3FFF)
        # Sections move above the rebased ladder end; the const copy
        # keeps its offset inside the text window, and baked section
        # references in the stream or the const/kern data are shifted
        # to the addresses the plan reports.
        text_addr = (ladder_end + 0x7FFF) & ~0x7FFF
        # The driver maps the text region as ALIGN(section 3, 0x8000)
        # (ane_h18_main.c hs_alloc_at under iova_text), so kern goes
        # above that whole span, not a fixed 32 KiB step.
        text_span = (text_size + 0x7FFF) & ~0x7FFF
        const_addr = text_addr + const_offset
        kern_addr = text_addr + text_span if kern is not None else None
        kern_span = ((kern["size"] + 0x3FFF) & ~0x3FFF) if kern is not None else 0
        window_end = (kern_addr + kern_span) if kern is not None else (text_addr + text_span)
        hi_end = max(window_end, const_addr + CONST_BYTES)
        if (const_addr < 0 or hi_end > FIXED_IOVA_LIMIT
                or (kern is not None and kern_addr >= FIXED_IOVA_LIMIT)):
            raise ValueError(
                "rebased fixed-IOVA window [0x%x, 0x%x) exceeds the 0x%x limit"
                % (iova_base, hi_end, FIXED_IOVA_LIMIT))
        for entry, new_addr in zip(ios, rebased_addrs):
            entry["addr"] = new_addr
        addr_map[text["addr"]] = text_addr
        addr_map[const["addr"]] = const_addr
        if kern is not None:
            addr_map[kern["addr"]] = kern_addr
        # Only the task stream and the const window may carry baked
        # section references. The kern payload is weight data: two
        # adjacent fp16 halfwords can read as a compiled IOVA
        # ((0x0000, 0x3001) is 0x30010000 == the kern section's own
        # address in the measured Qwen4 packs), and "relocating" it
        # silently corrupts one output column.
        sec2_const = bytearray(sec2_const)
        for blob in (sec3, sec2_const):
            for off in range(0, len(blob) - 3, 4):
                word, = struct.unpack_from("<I", blob, off)
                moved = addr_map.get(word)
                if moved is not None:
                    struct.pack_into("<I", blob, off, moved)
                    rebased += 1

    # The firmware's program parser walks the LOAD_PROGRAM section table and
    # asserts pbuf->size != 0 on a record the task stream expects but that was
    # sent empty (proven on the M6: an empty record aborts the load). The
    # proven packs
    # always carry the four skeleton sections around const+stream: generic
    # (id 1, the io records), operation (4), procedure (5) and tdprop (7).
    # Emit them with the layout the mil-hwx-compiler H18G encoder writes.
    in_buf = next((e["id"] for e in ios if e["dir"] == 0), 5)
    out_buf = next((e["id"] for e in ios if e["dir"] == 1), 4)

    sec1 = bytearray(0x208 + len(ios) * 0x30)
    struct.pack_into("<II", sec1, 0, 1, 0x10)
    struct.pack_into("<I", sec1, 0x204, len(ios))
    for index, entry in enumerate(
            sorted(ios, key=lambda e: e["dir"])):
        struct.pack_into("<IIIIIIIIIII", sec1, 0x208 + index * 0x30,
                         1, entry["id"], entry["dir"], 0, index + 1,
                         0, 0, 0, entry["size"], 0, 0xffff)

    # The operation section binds task-stream BAR slots to buffer ids.
    # Fixture shapes (fixtures/h14-anec/*/operation.bin): slot 1 is the
    # kern surface (buffer id 2); elementwise ops bind input at slot 4 and
    # output at slot 5, a second input takes slot 6. Wrong slot numbers
    # leave the task's loads and stores unbound: the procedure call then
    # succeeds but reads and writes nothing (m6 boot 71414f7e).
    ins = [e for e in sorted(ios, key=lambda e: e["id"]) if e["dir"] == 0]
    outs = [e for e in sorted(ios, key=lambda e: e["id"]) if e["dir"] == 1]
    matvec = manifest.get("operation") == "matmul"
    if h18g:
        # The slot numbers are the task stream's own io ports, an emitter
        # property: the H18 elementwise stream numbers its buffer
        # references from port 6 in stream order - relu loads on 6 and
        # stores on 7 (proven on relu-c512, m6 boot 23a8dae9 - fixture
        # slots 4/5 left the call a zero-io no-op), the two-input mul
        # stream loads on 6 and 7 and stores on 8. Kern binds at port 8,
        # the binding the proven H18G matvec uses.
        pairs = [(6 + i, e["id"]) for i, e in enumerate(ios)]
        if kern is not None:
            if any(slot == 8 for slot, _ in pairs):
                # The proven kern binding occupies port 8; where the
                # stream puts its third io record when a kern exists is
                # unproven. Refuse rather than emit a colliding binding.
                raise ValueError(
                    "the task stream's io ports collide with the kern "
                    "binding at port 8 (%d buffers); this layout needs a "
                    "proven port map before it can be packed"
                    % len(ios))
            pairs.insert(0, (8, 2))
    elif subtype == H17_SUBTYPE and matvec:
        # The H17 matvec task stream shares the h14-family encoder's io
        # port order: the device-proven H14 matvec fixture binds the
        # output at slot 4 and the input at slot 5 (the elementwise
        # convention is the reverse), the kern surface stays at slot 1
        # (fixtures/h14-anec/matvec/operation.bin).
        pairs = [(4, outs[0]["id"]), (5, ins[0]["id"])]
        pairs += [(6 + i, e["id"]) for i, e in enumerate(ins[1:])]
        if kern is not None:
            pairs.insert(0, (1, 2))
    else:
        pairs = [(4, ins[0]["id"]), (5, outs[0]["id"])]
        pairs += [(6 + i, e["id"]) for i, e in enumerate(ins[1:])]
        if kern is not None:
            pairs.insert(0, (1, 2))
    sec4 = bytearray(0x410)
    struct.pack_into("<4I", sec4, 0, 1, 0, 0, len(pairs))
    for i, (slot, bid) in enumerate(pairs):
        struct.pack_into("<II", sec4, 0x10 + i * 8, slot, bid)

    sec5 = bytearray(0x38)
    struct.pack_into("<14I", sec5, 0, 1, 0, 0x18, 0, 0x20, 0, 1, 3,
                     0, 0, 1, 0, 0xffffffff, out_buf)

    sec7 = bytearray(0x28)
    task_count = manifest.get("taskDescriptors") or 1
    struct.pack_into("<9I", sec7, 0, 1, 0, 0, task_count,
                     0, 0, 0, 0, len(sec3))

    text_parts = (sec3,)
    if inline_const:
        text_parts = (sec3, bytes(const_offset - len(sec3)), sec2_const)
    payload = [(1, (sec1,)), (2, (sec2_const, sec2_kern)), (3, text_parts),
               (4, (sec4,)), (5, (sec5,)), (7, (sec7,))]

    # Embedded input payload: the driver copies a buffer record's data region
    # into the buffer surface before the call, which is how the proven packs
    # carry their test vectors. Zero-fill without one.
    embedded = {}
    if input_data is not None:
        cursor = 0
        for entry in sorted(ios, key=lambda e: e["dir"]):
            if entry["dir"] != 0:
                continue
            remaining = len(input_data) - cursor
            if h18g:
                # H18G io is tile-strided: one fp16 element per 64-byte
                # sector, element k at byte k*64 (observed on a working
                # pack: a dense vector feeds a few tile lines only). The
                # manifest's allocationBytes already counts the stride.
                take = entry["size"] // TILE_STRIDE
                if remaining < take * 2:
                    raise ValueError(
                        "input data is %d bytes short for buffer %d"
                        % (take * 2 - remaining, entry["id"]))
                body = bytearray(take * TILE_STRIDE)
                for k in range(take):
                    body[k * TILE_STRIDE:k * TILE_STRIDE + 2] = \
                        input_data[cursor + 2 * k:cursor + 2 * k + 2]
                embedded[entry["id"]] = bytes(body)
                cursor += take * 2
            else:
                # allocationBytes is 16 KiB-floored; only the logical
                # tensor bytes belong in the buffer's data region, or the
                # next input's bytes would land in this buffer.
                take = entry["logical"]
                if remaining < take:
                    raise ValueError(
                        "input data is %d bytes short for buffer %d"
                        % (take - remaining, entry["id"]))
                embedded[entry["id"]] = input_data[cursor:cursor + take]
                cursor += take
        if cursor < len(input_data):
            raise ValueError("input data is %d bytes, the input buffers take "
                             "%d" % (len(input_data), cursor))

    nsec, nio = len(payload), len(ios)
    if nsec > ANEP_MAX_SECS or nio > ANEP_MAX_IO:
        raise ValueError("too many sections or buffers")
    for entry in ios:
        if entry["size"] > ANEP_MAX_BUF:
            raise ValueError("buffer %d is larger than the loader allows"
                             % entry["id"])
    # Lay out the small record table first, then join it and the payload
    # spans directly into the immutable result. In particular, the kern
    # span is copied once, without a section-2 or whole-image staging copy.
    records = bytearray(0x20 + (nsec + nio) * 0x20)
    chunks = [records]
    cur = len(records)
    r = 0x20

    def append(parts, size):
        nonlocal cur
        pad = (-size) & 15
        chunks.extend(parts)
        if pad:
            chunks.append(b"\0" * pad)
        cur += size + pad

    section_sizes = []
    for sid, parts in payload:
        size = sum(map(len, parts))
        struct.pack_into("<I4xQQ", records, r, sid, size, cur)
        section_sizes.append({"id": sid, "size": size})
        append(parts, size)
        r += 0x20
    for entry in ios:
        blob = embedded.get(entry["id"])
        offset, size = (cur, len(blob)) if blob is not None else (0, 0)
        struct.pack_into("<IIQQQ", records, r, entry["id"], entry["dir"],
                         entry["size"], offset, size)
        if blob is not None:
            append((blob,), size)
        r += 0x20
    struct.pack_into("<IIIIQ", records, 0, ANEP_MAGIC, ANEP_VERSION, nsec, nio, cur)
    return b"".join(chunks), {
        "subtype": subtype,
        "retargeted_words": retargeted,
        "rebased_words": rebased if iova_base is not None else 0,
        "sections": section_sizes,
        "buffers": ios,
        "text_addr": text_addr if iova_base is not None else text["addr"],
        "const_addr": const_addr if iova_base is not None else const["addr"],
        "const_copy_offset": 0 if inline_const else const_offset,
        "kern_addr": (kern_addr if iova_base is not None
                      else (kern["addr"] if kern is not None else None)),
        "kern_slot": 1 if kern is not None else 0,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--hwx", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("-o", "--output",
                    help="the program file to write (not needed with "
                         "--print-plan)")
    ap.add_argument("--h18g", action="store_true",
                    help="retarget the stream's H18 PE writes to the "
                         "H18G registers (M6)")
    ap.add_argument("--input",
                    help="raw fp16 input data embedded into the input "
                         "buffers (the run's test vector)")
    ap.add_argument("--iova-base", type=lambda s: int(s, 0), default=None,
                    metavar="ADDR",
                    help="rebase the program's whole fixed-IOVA window "
                         "at ADDR (16 KiB aligned, below 0xe0000000) so "
                         "packs retain side by side without slot "
                         "overlap; the plan reports the iova_bufs / "
                         "iova_text / iova_kern the retain opts carry")
    ap.add_argument("--print-plan", action="store_true",
                    help="print the loader's fixed-IOVA plan and write nothing")
    args = ap.parse_args()
    if not args.print_plan and not args.output:
        ap.error("an output path is needed unless --print-plan is given")
    input_data = open(args.input, "rb").read() if args.input else None
    blob, plan = build(open(args.hwx, "rb").read(),
                        json.load(open(args.manifest)), input_data,
                        h18g=args.h18g, iova_base=args.iova_base)
    if args.print_plan:
        print("text IOVA      0x%x" % plan["text_addr"])
        print("subtarget      %d retargeted H18 reg-write word(s)"
              % plan["retargeted_words"])
        if args.iova_base is not None:
            print("iova base      0x%x (%d baked address word(s) moved)"
                  % (args.iova_base, plan["rebased_words"]))
        if plan["const_copy_offset"]:
            print("const IOVA     0x%x (copy at +0x%x in the text region)"
                  % (plan["const_addr"], plan["const_copy_offset"]))
            print("const copy     %d bytes" % CONST_BYTES)
        else:
            print("const IOVA     0x%x (in section 3, text_const=0)" % plan["const_addr"])
            print("const copy     0 bytes")
        if plan["kern_addr"] is not None:
            print("kern IOVA      0x%x (prog_kern_slot=%d)"
                  % (plan["kern_addr"], plan["kern_slot"]))
        else:
            print("kern           absent (no weights)")
        ladder_end = 0
        for entry in plan["buffers"]:
            compiled = entry.get("compiled_addr")
            moved = (" (compiled at 0x%x)" % compiled
                     if compiled is not None and compiled != entry["addr"]
                     else "")
            ladder_end = entry["addr"] + ((entry["size"] + 0x3FFF) & ~0x3FFF)
            print("buffer id=%d dir=%d size=%d addr=0x%x%s name=%s"
                  % (entry["id"], entry["dir"], entry["size"], entry["addr"],
                     moved, entry["name"]))
        sections_in_ladder = [
            addr for addr in (plan["text_addr"], plan["const_addr"],
                              plan["kern_addr"])
            if addr is not None and plan["buffers"]
            and plan["buffers"][0]["addr"] <= addr < ladder_end]
        if sections_in_ladder:
            print("io ladder ends 0x%x: the compiled section IOVA(s) %s sit "
                  "inside the buffer range - map text/kern at or above the "
                  "ladder end" % (ladder_end,
                                  ", ".join("0x%x" % a
                                            for a in sections_in_ladder)))
        if args.iova_base is not None:
            print("retain opts    iova_bufs=0x%x iova_text=0x%x %s"
                  % (plan["buffers"][0]["addr"], plan["text_addr"],
                     ("iova_kern=0x%x kern_slot=1" % plan["kern_addr"])
                     if plan["kern_addr"] is not None else ""))
        return 0
    with open(args.output, "wb") as handle:
        handle.write(blob)
    print("wrote %s: %d bytes, %d sections, %d buffers"
          % (args.output, len(blob), len(plan["sections"]),
             len(plan["buffers"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
