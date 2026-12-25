#!/usr/bin/env python3
"""The NE words of every task descriptor of an ANE program, and the difference between two programs.

usage: ane_td_ne.py --target {h13..h18} PROGRAM [--tsv] [--bits LSB:WIDTH]
       ane_td_ne.py --target {h13..h18} PROGRAM --diff OTHER

PROGRAM is an .anec (what libane loads: a 0x1000-byte header, then the task stream) or an .hwx (the
compiler's object; the task stream is its __TEXT,__text section). Nothing is run and no device is
opened.

A task descriptor is a list of register writes. The NE block holds five words this tool names:
KernelCfg, MacCfg, MatrixVectorBias, AccBias and PostScale. For each descriptor it prints the words
the descriptor writes. H14 to H18 descriptors write only some registers, so it also keeps, per word,
the value of the last descriptor that wrote it ("last written"). Whether the engine keeps a register
between two descriptors of a program is not shown by anything here; "last written" is what the
stream says, not what the engine holds. For MacCfg it is likely not what the descriptor runs with:
the reference compiler leaves the word out exactly when it would be 0x00100000, whatever an earlier
descriptor wrote.

One field has a name here: MacCfg's binary point, the fractional bits B of the accumulator that adds
the products. It holds B - 20 in two's complement from bit 8, 5 bits wide on H13 to H15 and 6 on H16
to H18. The compiler accepts 4 to 31 and writes 16 unless the program asks for another. The evidence
is the ANEBinaryPoint sweep in mil-hwx-compiler's research/bitfield_sweeps. `--bits` prints another
bit range of MacCfg in its place.

Only a descriptor with an fp16 kernel (KernelCfg bits 0 and 1 hold 2) has a binary point: the setting
moves the field in those and in no other. The rest show "-". H14 to H18 may leave either word out.
Without MacCfg, an fp16 kernel means B = 20. Without KernelCfg, a field other than 0 marks an fp16
kernel, and a field of 0 shows "-" although it can also mean 20.

The stream formats and the register block tables are the ones mil-hwx-compiler's research/h13_td.py
decodes (same owner, MIT); its block bases and counts for H16 to H18 come from
freedomtan/coreml_to_ane_hwx hwx_dump/ane_hwx_regs.h (BSD-3-Clause).
"""
import argparse
import collections
import struct
import sys

HWX_MAGIC = 0xBEEFFACE
ANEC_HEADER = 0x1000

# Fixed header words before the first register record. One more follows when the last of them has
# both low bits set.
HEADER_WORDS = {"h13": 10, "h14": 8, "h15": 8, "h16": 9, "h17": 9, "h18": 9}

# target -> (block name, first address, words)
BLOCKS = {
    "h13": (("common", 0x00000, 16), ("l2", 0x04800, 18), ("pe", 0x08800, 4), ("ne", 0x0C800, 5),
            ("tile_dma_src", 0x13800, 28), ("tile_dma_dst", 0x17800, 7), ("kernel_dma_src", 0x1F800, 62)),
    "h14": (("common", 0x0000, 19), ("l2", 0x0500, 25), ("pe", 0x0900, 5), ("ne", 0x0D00, 5),
            ("tile_dma_src", 0x1100, 53), ("tile_dma_dst", 0x1500, 10), ("kernel_dma_src", 0x1900, 70)),
    "h15": (("common", 0x0000, 19), ("l2", 0x4100, 25), ("pe", 0x4500, 15), ("ne", 0x4900, 5),
            ("tile_dma_src", 0x4D00, 53), ("tile_dma_dst", 0x5100, 15), ("kernel_dma_src", 0x5500, 72),
            ("cache_dma", 0x5900, 12)),
    "h16": (("common", 0x0000, 23), ("l2", 0x4100, 41), ("pe_index", 0x44D0, 1), ("pe", 0x4500, 15),
            ("ne", 0x4900, 12), ("tile_dma_src", 0x4D00, 81), ("tile_dma_dst", 0x5100, 21),
            ("kernel_dma_src", 0x5500, 72), ("cache_dma", 0x5900, 12)),
    "h17": (("common", 0x0000, 23), ("l2", 0x4100, 42), ("pe", 0x4500, 16), ("ne", 0x4900, 13),
            ("tile_dma_src", 0x4D00, 83), ("tile_dma_dst", 0x5100, 23), ("kernel_dma_src", 0x5500, 74),
            ("cache_dma", 0x5900, 14)),
    "h18": (("common", 0x0000, 23), ("l2", 0x4100, 43), ("pe", 0x4500, 16), ("ne", 0x4900, 13),
            ("tile_dma_src", 0x4D00, 81), ("tile_dma_dst", 0x5100, 27), ("kernel_dma_src", 0x5500, 83),
            ("cache_dma", 0x5900, 14)),
}
TARGETS = tuple(BLOCKS)
NE_WORDS = ("KernelCfg", "MacCfg", "MatrixVectorBias", "AccBias", "PostScale")


OMITTED_MACCFG = 0x00100000  # H14 to H18 programs leave MacCfg out when it would be this
FP16_KERNEL = 2  # KernelCfg bits 0 and 1


def binary_point(word, target):
    """The accumulator's fractional bits in a MacCfg word. The compiler writes 4 to 31 only."""
    if target not in TARGETS:
        raise ValueError(f"unknown ANE target {target!r}")
    width = 5 if target in ("h13", "h14", "h15") else 6
    raw = word >> 8 & (1 << width) - 1
    return 20 + raw - (raw >> width - 1 << width)


def descriptor_binary_point(written, target):
    """The fractional bits of one descriptor from the NE words it writes, or None when it has none or
    does not show them. The same rule as taskBinaryPoints in mil-hwx-compiler."""
    kernel, word = written.get("KernelCfg"), written.get("MacCfg")
    if word is None:
        if target == "h13":  # H13 writes every word
            return None
        word = OMITTED_MACCFG
    value = binary_point(word, target)
    fp16 = kernel & 3 == FP16_KERNEL if kernel is not None else value != 20
    return value if fp16 else None


def binary_point_text(written, target):
    value = descriptor_binary_point(written, target)
    if value is None:
        return "-"
    return str(value) if 4 <= value <= 31 else f"{value} (no such setting)"


def ne_base(target):
    return next(base for name, base, _ in BLOCKS[target] if name == "ne")


def known_address(target, address):
    return any(base <= address < base + 4 * count for _, base, count in BLOCKS[target])


def read_stream(data, name="program"):
    """(task stream, words of the first task or None, task count or None) of an .anec or an .hwx.

    The two numbers are what an H13 stream needs to be split and what any stream can be checked
    against. An .hwx of H14 to H18 states neither, and returns None for both."""
    if len(data) >= 4 and struct.unpack_from("<I", data, 0)[0] == HWX_MAGIC:
        return hwx_stream(data, name)
    if len(data) < ANEC_HEADER:
        raise ValueError(f"{name}: {len(data)} bytes is neither an HWX nor an ANEC with its 0x1000-byte header")
    # libane zero-fills a payload shorter than the header's size, so the file length is not checked
    # against it; the task stream itself has to be in the file.
    _, td_size, td_count, tsk_size = struct.unpack_from("<QIIQ", data, 0)
    if tsk_size > len(data) - ANEC_HEADER or td_size > tsk_size or td_size % 4 or not td_size or not td_count:
        raise ValueError(f"{name}: ANEC header td_size {td_size:#x}, td_count {td_count}, tsk_size {tsk_size:#x} "
                         "do not describe a task stream inside the file")
    return data[ANEC_HEADER:ANEC_HEADER + tsk_size], td_size // 4, td_count


def hwx_stream(data, name="program"):
    """read_stream for an HWX: its one __TEXT,__text section, and the task geometry of its one
    program descriptor (load command 4 of kind 1) when it has one."""
    if len(data) < 32:
        raise ValueError(f"{name}: HWX shorter than its header")
    _, _, _, _, command_count, command_bytes, _, _ = struct.unpack_from("<8I", data, 0)
    end = 32 + command_bytes
    if end > len(data):
        raise ValueError(f"{name}: the load command table does not fit in the file")
    texts, descriptors, cursor = [], [], 32
    for _ in range(command_count):
        if cursor + 8 > end:
            raise ValueError(f"{name}: load command at {cursor:#x} is out of range")
        command, size = struct.unpack_from("<2I", data, cursor)
        if size < 8 or cursor + size > end:
            raise ValueError(f"{name}: load command at {cursor:#x} is out of range")
        if command == 0x19:  # LC_SEGMENT_64
            if size < 72:
                raise ValueError(f"{name}: segment command at {cursor:#x} is too short")
            fields = struct.unpack_from("<2I16s4Q4I", data, cursor)
            if fields[9] * 80 > size - 72:
                raise ValueError(f"{name}: segment at {cursor:#x} declares sections outside the command")
            for index in range(fields[9]):
                section, segment, _, length, offset = struct.unpack_from("<16s16s2QI", data, cursor + 72 + 80 * index)
                if (segment.rstrip(b"\0"), section.rstrip(b"\0")) == (b"__TEXT", b"__text"):
                    if offset + length > len(data):
                        raise ValueError(f"{name}: __TEXT,__text runs past the file")
                    texts.append(data[offset:offset + length])
        elif command == 4 and size >= 0x820 and struct.unpack_from("<I", data, cursor + 8)[0] == 1:
            descriptors.append(struct.unpack_from("<2I", data, cursor + 0x818))
        cursor += size
    if len(texts) != 1:
        raise ValueError(f"{name}: {len(texts)} __TEXT,__text sections; this tool reads a program with one")
    if len(descriptors) > 1:
        raise ValueError(f"{name}: {len(descriptors)} program descriptors; this tool reads a program with one")
    if descriptors:
        return texts[0], descriptors[0][0] + 1, descriptors[0][1]
    return texts[0], None, None


def split_tasks(stream, target, first_words=None, count=None):
    """The task descriptors of a stream, each as a tuple of words.

    H13 tasks are a linked list: word 7 of a task is the offset of the next and bits 24:16 of word 1
    its size less one, so the size of the first and the number of tasks must be given. H14 to H18
    tasks carry their own size in bits 26:16 of word 0 and sit on 16-byte boundaries; a 16-byte frame
    with size 0 is skipped. `count`, when given, must be the number found."""
    tasks = []
    if target == "h13":
        if not first_words or not count:
            raise ValueError("an H13 stream needs the size of its first task and its task count")
        offset, words = 0, first_words
        for index in range(count):
            if words < HEADER_WORDS["h13"] or offset + 4 * words > len(stream):
                raise ValueError(f"task {index} at {offset:#x} with {words} words does not fit the stream")
            task = struct.unpack_from(f"<{words}I", stream, offset)
            tasks.append(task)
            following = task[7]
            if index + 1 == count:
                if following:
                    raise ValueError(f"the last task points to {following:#x}")
                break
            if following % 4 or following < offset + 4 * words or following > len(stream):
                raise ValueError(f"task {index} points to {following:#x}, which is not inside the stream after it")
            if any(stream[offset + 4 * words:following]):
                raise ValueError(f"the padding after task {index} is not zero")
            offset, words = following, (task[1] >> 16 & 0x1FF) + 1
        return tasks
    offset = 0
    while offset + 4 <= len(stream):
        words = struct.unpack_from("<H", stream, offset + 2)[0] & 0x7FF
        if not words:
            offset += 16
            continue
        if words < HEADER_WORDS[target] or offset + 4 * words > len(stream):
            raise ValueError(f"task {len(tasks)} at {offset:#x} with {words} words does not fit the stream")
        tasks.append(struct.unpack_from(f"<{words}I", stream, offset))
        following = min((offset + 4 * words + 15) & ~15, len(stream))
        if any(stream[offset + 4 * words:following]):
            raise ValueError(f"the padding after task {len(tasks) - 1} is not zero")
        offset = following
    if any(stream[offset:]):
        raise ValueError("the bytes after the last task are not zero")
    if count is not None and count != len(tasks):
        raise ValueError(f"the stream holds {len(tasks)} tasks, the program says {count}")
    return tasks


def register_writes(task, target):
    """[(address, value)] in stream order: the registers one task descriptor writes."""
    index = HEADER_WORDS[target]
    if len(task) >= index and task[index - 1] & 3 == 3:
        index += 1
    if len(task) < index:
        raise ValueError(f"a task of {len(task)} words is shorter than the {index}-word header")
    writes = []
    while index < len(task):
        header = task[index]
        if target == "h13":
            first = header & 0x03FFFFFF
            addresses = [first + 4 * step for step in range((header >> 26) + 1)]
        else:
            first = (header & 0x7FFF) * 4
            if header & 0x80000000:
                addresses = [first] + [first + 4 * (bit + 1) for bit in range(16) if header >> 15 >> bit & 1]
            else:
                addresses = [first + 4 * step for step in range((header >> 15 & 0x3F) + 1)]
        if first % 4 or len(addresses) > len(task) - index - 1:
            raise ValueError(f"the record at word {index} (header {header:#010x}) is unaligned or runs past the task")
        writes.extend(zip(addresses, task[index + 1:index + 1 + len(addresses)]))
        index += 1 + len(addresses)
    return writes


def ne_table(tasks, target):
    """One row per task descriptor: {"index", "written": {word name: value}, "last": {word name:
    (value, index of the task that wrote it)}, "unknown": [addresses no block table lists]}.
    `last` includes this descriptor's own writes."""
    base = ne_base(target)
    names = {base + 4 * slot: name for slot, name in enumerate(NE_WORDS)}
    last, rows = {}, []
    for index, task in enumerate(tasks):
        writes = register_writes(task, target)
        written = {names[address]: value for address, value in writes if address in names}
        last.update({name: (value, index) for name, value in written.items()})
        rows.append({"index": index, "written": written, "last": dict(last),
                     "unknown": [address for address, _ in writes if not known_address(target, address)]})
    return rows


def load(path, target):
    with open(path, "rb") as handle:
        data = handle.read()
    stream, first_words, count = read_stream(data, path)
    return ne_table(split_tasks(stream, target, first_words, count), target)


def hexword(value):
    return "-" if value is None else f"0x{value:08x}"


def bit_range(text):
    lsb, _, width = text.partition(":")
    try:
        lsb, width = int(lsb), int(width)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a bit range of two integers, LSB:WIDTH") from None
    if lsb < 0 or width < 1 or lsb + width > 32:
        raise argparse.ArgumentTypeError("LSB:WIDTH must name bits inside a 32-bit word")
    return lsb, width


def summary(rows, target, bits=None):
    """Lines: how many task descriptors write each MacCfg word, with their binary point (or the `bits`
    range asked for) and the KernelCfg words written beside it."""
    if bits:
        label = f"bits {bits[0]} to {sum(bits) - 1}"
    else:
        label = "binary point"

    def reading(word, members):
        if bits:
            return "-" if word is None else word >> bits[0] & (1 << bits[1]) - 1
        points = collections.Counter(binary_point_text(row["written"], target) for row in members)
        if len(points) == 1:
            return next(iter(points))
        return ", ".join(f"{point} x{count}" for point, count in sorted(points.items(), key=lambda item: (-item[1], item[0])))
    lines = [(f"task descriptors: {len(rows)}; writing MacCfg: {sum('MacCfg' in row['written'] for row in rows)}; "
              f"writing any NE word: {sum(bool(row['written']) for row in rows)}")]
    groups = collections.defaultdict(list)
    for row in rows:
        groups[row["written"].get("MacCfg")].append(row)
    lines.append(f"MacCfg written | task descriptors | {label} | first | KernelCfg written beside it")
    for word, members in sorted(groups.items(), key=lambda item: (-len(item[1]), -1 if item[0] is None else item[0])):
        beside = collections.Counter(row["written"].get("KernelCfg") for row in members)
        lines.append(f"{hexword(word)} | {len(members)} | {reading(word, members)} | "
                     f"{members[0]['index']} | "
                     + ", ".join(f"{hexword(kernel)} x{count}" for kernel, count in
                                 sorted(beside.items(), key=lambda item: (-item[1], -1 if item[0] is None else item[0]))))
    carried = sum("MacCfg" not in row["written"] and "MacCfg" in row["last"] for row in rows)
    never = sum("MacCfg" not in row["last"] for row in rows)
    lines.append(f"not writing MacCfg: {carried} after an earlier descriptor wrote it, {never} before any did")
    if carried + never and target != "h13":
        lines.append(f"  (the reference compiler leaves the word out when it would be {hexword(OMITTED_MACCFG)})")
    idle = sum("MacCfg" in row["written"] and descriptor_binary_point(row["written"], target) is None
               for row in rows)
    if idle and not bits:
        lines.append(f"writing MacCfg without a binary point: {idle} (no fp16 kernel, or no KernelCfg and a field of 0)")
    unknown = sorted({address for row in rows for address in row["unknown"]})
    if unknown:
        lines.append(f"register addresses no block table lists: {len(unknown)}, first "
                     + ", ".join(f"{address:#07x}" for address in unknown[:8])
                     + " (wrong --target, or a register this table does not know)")
    return lines


def tsv(rows, target):
    lines = ["task\t" + "\t".join(NE_WORDS) + "\tMacCfg_last_written\tMacCfg_last_written_by\tbinary_point"]
    for row in rows:
        value, by = row["last"].get("MacCfg", (None, None))
        lines.append("\t".join([str(row["index"])] + [hexword(row["written"].get(name)) for name in NE_WORDS]
                               + [hexword(value), "-" if by is None else str(by),
                                  binary_point_text(row["written"], target)]))
    return lines


def difference(left, right, limit=20):
    """Lines comparing the NE words two programs write, task descriptor by task descriptor when
    they have the same number, and as counts of MacCfg words either way."""
    lines = [f"task descriptors: {len(left)} and {len(right)}"]
    counts = [collections.Counter(row["written"].get("MacCfg") for row in rows) for rows in (left, right)]
    lines.append("MacCfg written | in the first | in the second")
    for word in sorted(set(counts[0]) | set(counts[1]), key=lambda word: -1 if word is None else word):
        if counts[0][word] != counts[1][word]:
            lines.append(f"{hexword(word)} | {counts[0][word]} | {counts[1][word]}")
    if len(lines) == 2:
        lines[1] = "the two write each MacCfg word the same number of times"
    if len(left) != len(right):
        lines.append("the numbers of task descriptors differ: no comparison by position")
        return lines, True
    differing = collections.Counter()
    shown = []
    for a, b in zip(left, right):
        names = [name for name in NE_WORDS if a["written"].get(name) != b["written"].get(name)]
        differing.update(names)
        if names and len(shown) < limit:
            shown.append(f"task {a['index']}: " + "; ".join(
                f"{name} {hexword(a['written'].get(name))} and {hexword(b['written'].get(name))}" for name in names))
    if not differing:
        lines.append("every task descriptor writes the same NE words in both")
        return lines, False
    lines.append("task descriptors whose written word differs: "
                 + ", ".join(f"{name} {differing[name]}" for name in NE_WORDS if differing[name]))
    lines += shown
    return lines, True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("program")
    parser.add_argument("--target", required=True, choices=TARGETS)
    parser.add_argument("--diff", metavar="OTHER", help="a second program of the same target to compare with")
    parser.add_argument("--tsv", action="store_true", help="one line per task descriptor instead of the summary")
    parser.add_argument("--bits", type=bit_range, metavar="LSB:WIDTH",
                        help="print these MacCfg bits as a number in the summary instead of the binary point")
    args = parser.parse_args(argv)
    if args.tsv and args.bits:
        parser.error("--bits is a summary option; --tsv prints the table of every word")
    if args.diff and (args.tsv or args.bits):
        parser.error("--diff compares the summaries; it takes neither --tsv nor --bits")
    try:
        rows = load(args.program, args.target)
        other = load(args.diff, args.target) if args.diff else None
    except (OSError, ValueError, struct.error) as error:
        print(f"ane_td_ne: {error}", file=sys.stderr)
        return 2
    unknown = any(row["unknown"] for row in rows + (other or []))
    if other is not None:
        lines, differs = difference(rows, other)
        print("\n".join(lines))
        if unknown:
            print("ane_td_ne: a program writes register addresses no block table lists", file=sys.stderr)
        return 2 if unknown else int(differs)
    print("\n".join(tsv(rows, args.target) if args.tsv else summary(rows, args.target, args.bits)))
    return 2 if unknown else 0


if __name__ == "__main__":
    raise SystemExit(main())
