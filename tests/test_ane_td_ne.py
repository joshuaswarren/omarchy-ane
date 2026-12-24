#!/usr/bin/env python3
"""Host checks for tools/ane_td_ne.py: the task-stream readers (.anec and .hwx), the task split of
both stream formats, the register-record decoder, the per-task NE table and the two-program
comparison. Streams are either built here or the programs under fixtures/; no device is involved."""

import argparse
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_td_ne as ne

FIXTURES = ROOT / "fixtures"


def words(*values):
    return struct.pack(f"<{len(values)}I", *values)


def h13_record(address, *values):
    return [(len(values) - 1) << 26 | address, *values]


def h13_task(records, following=0, next_words=None, extra=None):
    """An H13 task: ten header words (word 7 the next task's offset, bits 24:16 of word 1 its size
    less one), an eleventh when `extra` is given, then the records."""
    header = [0x02400000, 0, 0, 0, 0, 0, 0, following, 0, 0x23 if extra is not None else 0x21]
    if next_words:
        header[1] = (next_words - 1) << 16
    return header + ([extra] if extra is not None else []) + [word for record in records for word in record]


def h14_run(address, *values):
    return [(len(values) - 1) << 15 | address // 4, *values]


def h14_masked(address, pairs):
    """A masked record: the first address, then the listed (word offset 1..16, value) pairs."""
    mask = 0
    for offset, _ in pairs[1:]:
        mask |= 1 << (offset - 1)
    return [0x80000000 | mask << 15 | address // 4, *[value for _, value in pairs]]


def h14_task(records, header_words=8, extra=None):
    body = [word for record in records for word in record]
    header = [0] * header_words
    header[-1] = 0x50003 if extra is not None else 0x50001
    task = header + ([extra] if extra is not None else []) + body
    task[0] = len(task) << 16
    return task


def h14_stream(*tasks, frame=True):
    stream = bytearray(16 if frame else 0)
    for task in tasks:
        stream += words(*task)
        stream += bytes(-len(stream) % 16)
    return bytes(stream)


def anec(stream, td_words, td_count, tail=b"\0" * 64):
    header = struct.pack("<QIIQQII", len(stream) + len(tail), 4 * td_words, td_count, len(stream), len(tail), 1, 1)
    return header + bytes(ne.ANEC_HEADER - len(header)) + stream + tail


def hwx(text, descriptor=None, texts=1, descriptors=1):
    """A minimal HWX: one segment command per __TEXT,__text section, and a kind-1 command 4 with the
    task geometry at +0x818 when `descriptor` is (words of the first task less one, task count)."""
    commands = []
    for _ in range(texts):
        section = struct.pack("<16s16s2Q8I", b"__text", b"__TEXT", 0, len(text), 0, 0, 0, 0, 0, 0, 0, 0)
        commands.append([struct.pack("<2I16s4Q4I", 0x19, 72 + 80, b"__TEXT", 0, 0, 0, len(text), 0, 0, 1, 0), section])
    if descriptor:
        for _ in range(descriptors):
            body = bytearray(0x820)
            struct.pack_into("<3I", body, 0, 4, 0x820, 1)
            struct.pack_into("<2I", body, 0x818, *descriptor)
            commands.append([bytes(body)])
    size = sum(len(part) for command in commands for part in command)
    offset = 32 + size
    out = bytearray(struct.pack("<8I", ne.HWX_MAGIC, 0, 4, 0, len(commands), size, 0, 0))
    for command in commands:
        for part in command:
            out += part
    for index in range(texts):  # the section's file offset: the u32 after its address and size
        struct.pack_into("<I", out, 32 + index * 152 + 72 + 48, offset)
    return bytes(out) + text


# ---- records


def test_h13_records_are_runs_of_consecutive_words():
    task = h13_task([h13_record(0xC800, 0x82, 0x00101C00, 0, 0, 0x3C00), h13_record(0x8800, 0x80000)])
    assert ne.register_writes(tuple(task), "h13") == [
        (0xC800, 0x82), (0xC804, 0x00101C00), (0xC808, 0), (0xC80C, 0), (0xC810, 0x3C00), (0x8800, 0x80000)]


def test_an_h13_record_header_is_six_bits_of_count_over_26_bits_of_address():
    task = h13_task([h13_record(0x2000004, 5, 6)])
    assert ne.register_writes(tuple(task), "h13") == [(0x2000004, 5), (0x2000008, 6)]
    assert ne.ne_table([tuple(task)], "h13")[0]["unknown"] == [0x2000004, 0x2000008]
    full = h13_task([h13_record(0x1F800, *range(64))])
    assert len(ne.register_writes(tuple(full), "h13")) == 64


def test_an_extra_header_word_is_skipped_only_when_both_low_bits_are_set():
    record = h13_record(0xC804, 0x00101C00)
    assert ne.register_writes(tuple(h13_task([record], extra=7)), "h13") == [(0xC804, 0x00101C00)]
    plain = h13_task([record])
    plain[9] = 0x26  # bit 1 alone: no extra word
    assert ne.register_writes(tuple(plain), "h13") == [(0xC804, 0x00101C00)]
    task = h14_task([h14_run(0xD04, 0x00101C00)], extra=0)
    assert ne.register_writes(tuple(task), "h14") == [(0xD04, 0x00101C00)]


@pytest.mark.parametrize("target", ne.TARGETS)
def test_a_task_may_end_with_its_header_but_not_before_the_extra_word_it_announces(target):
    header = [0] * ne.HEADER_WORDS[target]
    assert ne.register_writes(tuple(header), target) == []
    header[-1] = 3
    assert ne.register_writes((*header, 0), target) == []
    with pytest.raises(ValueError, match="shorter than the"):
        ne.register_writes(tuple(header), target)


def test_tasks_of_header_words_alone_may_touch():
    """The smallest task of each format, with no padding before the next."""
    first, last = h13_task([], following=40, next_words=10), h13_task([])
    assert ne.split_tasks(words(*first, *last), "h13", 10, 2) == [tuple(first), tuple(last)]
    small = h14_task([])
    assert ne.split_tasks(words(*small, *small), "h14") == [tuple(small)] * 2
    nine = h14_task([], header_words=9)
    assert ne.split_tasks(h14_stream(nine, nine), "h16") == [tuple(nine)] * 2


def test_h14_records_are_runs_or_a_first_word_with_a_mask():
    task = h14_task([h14_run(0xD00, 0x10082, 0x00101C00),
                     h14_masked(0x1100, [(0, 0x11), (1, 0x22), (16, 0x33)])])
    assert ne.register_writes(tuple(task), "h14") == [
        (0xD00, 0x10082), (0xD04, 0x00101C00), (0x1100, 0x11), (0x1104, 0x22), (0x1140, 0x33)]
    # a run can be 64 words long: its count field is six bits
    long_run = h14_task([h14_run(0x1900, *range(64))])
    assert ne.register_writes(tuple(long_run), "h14")[-1] == (0x1900 + 4 * 63, 63)


@pytest.mark.parametrize("target", ["h16", "h17", "h18"])
def test_h16_to_h18_have_nine_header_words(target):
    task = h14_task([h14_run(0x4900, 0x10082, 0x00103C00)], header_words=9)
    assert ne.register_writes(tuple(task), target) == [(0x4900, 0x10082), (0x4904, 0x00103C00)]
    # read with eight header words, the ninth becomes a record header and the decode goes wrong or fails
    try:
        assert ne.register_writes(tuple(task), "h15") != [(0x4900, 0x10082), (0x4904, 0x00103C00)]
    except ValueError:
        pass


def test_a_record_that_runs_past_the_task_or_is_unaligned_is_refused():
    with pytest.raises(ValueError, match="runs past the task"):
        ne.register_writes(tuple(h13_task([h13_record(0xC800, 1, 2, 3)])[:-1]), "h13")
    with pytest.raises(ValueError, match="unaligned"):
        ne.register_writes(tuple(h13_task([[0xC802, 1]])), "h13")
    with pytest.raises(ValueError, match="shorter than"):
        ne.register_writes((0,) * 9, "h13")
    with pytest.raises(ValueError, match="runs past the task"):
        ne.register_writes(tuple(h14_task([h14_run(0xD00, 1, 2)])[:-1]), "h14")


# ---- split


def h13_pair():
    second = h13_task([h13_record(0xC800, 0x82, 0x00101C00)])
    first = h13_task([h13_record(0xC800, 0x80, 0x00100000)], following=0x40, next_words=len(second))
    return first, second, words(*first) + bytes(0x40 - 4 * len(first)) + words(*second)


def test_h13_tasks_are_followed_through_their_next_pointers():
    first, second, stream = h13_pair()
    assert ne.split_tasks(stream, "h13", len(first), 2) == [tuple(first), tuple(second)]
    rows = ne.ne_table(ne.split_tasks(stream, "h13", len(first), 2), "h13")
    assert [row["written"] for row in rows] == [{"KernelCfg": 0x80, "MacCfg": 0x00100000},
                                                {"KernelCfg": 0x82, "MacCfg": 0x00101C00}]


def test_the_size_of_the_next_h13_task_is_a_nine_bit_field():
    second = h13_task([h13_record(0x1F800, *range(62)) for _ in range(5)])  # 325 words: more than eight bits hold
    assert len(second) == 325
    first = h13_task([h13_record(0xC800, 0x80, 0x00100000)], following=0x40, next_words=len(second))
    stream = words(*first) + bytes(0x40 - 4 * len(first)) + words(*second)
    assert ne.split_tasks(stream, "h13", len(first), 2) == [tuple(first), tuple(second)]


def test_a_broken_h13_chain_is_refused():
    first, _, stream = h13_pair()
    with pytest.raises(ValueError, match="needs the size"):
        ne.split_tasks(stream, "h13")
    with pytest.raises(ValueError, match="does not fit"):
        ne.split_tasks(stream, "h13", len(first) + 40, 2)
    with pytest.raises(ValueError, match="does not fit"):
        ne.split_tasks(stream, "h13", 9, 2)
    with pytest.raises(ValueError, match="padding after task 0 is not zero"):
        ne.split_tasks(stream[:0x3C] + b"\1\0\0\0" + stream[0x40:], "h13", len(first), 2)
    with pytest.raises(ValueError, match="last task points to"):
        ne.split_tasks(stream, "h13", len(first), 1)
    backwards = bytearray(stream)
    struct.pack_into("<I", backwards, 28, 0x10)
    with pytest.raises(ValueError, match="task 0 points to 0x10, which is not inside the stream after it"):
        ne.split_tasks(bytes(backwards), "h13", len(first), 2)
    with pytest.raises(ValueError, match="task 1 points to 0x80"):  # a third task the stream does not hold
        ne.split_tasks(stream[:0x40] + words(*h13_task([h13_record(0xC800, 0x82, 0x00101C00)], following=0x80,
                                                         next_words=11)), "h13", len(first), 3)


def test_h14_tasks_sit_on_16_byte_boundaries_and_empty_frames_are_skipped():
    a = h14_task([h14_run(0xD00, 0x10082, 0x00101C00)])
    b = h14_task([h14_run(0x0504, 1)])
    for frame in (True, False):
        assert ne.split_tasks(h14_stream(a, b, frame=frame), "h14") == [tuple(a), tuple(b)]
    assert ne.split_tasks(h14_stream(a, b), "h14", None, 2) == [tuple(a), tuple(b)]
    assert ne.split_tasks(b"", "h14") == []


def test_an_empty_h14_frame_is_16_bytes_whatever_its_other_words_hold():
    a = h14_task([h14_run(0xD00, 0x10082, 0x00101C00)])
    frame = words(0, 0, 9 << 16, 0)  # size 0 in word 0; word 2 would read as a 9-word task
    assert ne.split_tasks(frame + h14_stream(a, frame=False), "h14") == [tuple(a)]


def test_a_broken_h14_stream_is_refused():
    a = h14_task([h14_run(0xD00, 0x10082, 0x00101C00)])
    stream = h14_stream(a)
    with pytest.raises(ValueError, match="holds 1 tasks, the program says 2"):
        ne.split_tasks(stream, "h14", None, 2)
    with pytest.raises(ValueError, match="does not fit"):
        ne.split_tasks(stream[:-8], "h14")
    assert 4 * len(a) % 16, "the task must end off a 16-byte boundary for the padding check below"
    with pytest.raises(ValueError, match="padding after task 0 is not zero"):
        ne.split_tasks(stream[:-1] + b"\1", "h14")
    short = list(a[:7])
    short[0] = 7 << 16
    with pytest.raises(ValueError, match="does not fit"):
        ne.split_tasks(words(*short) + bytes(4), "h14")
    with pytest.raises(ValueError, match="after the last task are not zero"):
        ne.split_tasks(stream + b"\0\0\1", "h14")


# ---- the NE table


def test_last_written_carries_a_word_past_tasks_that_do_not_write_it():
    tasks = [tuple(h14_task(records)) for records in (
        [h14_run(0x0504, 1)],
        [h14_run(0xD00, 0x10080, 0x0012000C), h14_run(0xD10, 0x3C00)],
        [h14_run(0x0504, 2)],
        [h14_run(0xD04, 0x00101C00)],
        [h14_run(0xD00, 0x10082)],
    )]
    rows = ne.ne_table(tasks, "h14")
    assert [row["written"] for row in rows] == [
        {}, {"KernelCfg": 0x10080, "MacCfg": 0x0012000C, "PostScale": 0x3C00}, {}, {"MacCfg": 0x00101C00},
        {"KernelCfg": 0x10082}]
    assert [row["last"].get("MacCfg") for row in rows] == [
        None, (0x0012000C, 1), (0x0012000C, 1), (0x00101C00, 3), (0x00101C00, 3)]
    assert [row["last"].get("KernelCfg") for row in rows] == [None, (0x10080, 1), (0x10080, 1), (0x10080, 1), (0x10082, 4)]
    assert all(row["unknown"] == [] for row in rows)
    assert [row["index"] for row in rows] == [0, 1, 2, 3, 4]


def test_the_ne_block_is_where_each_target_keeps_it_and_other_addresses_are_not_named():
    assert {target: ne.ne_base(target) for target in ne.TARGETS} == {
        "h13": 0xC800, "h14": 0xD00, "h15": 0x4900, "h16": 0x4900, "h17": 0x4900, "h18": 0x4900}
    # H16 to H18 have more NE words than the five named here: a sixth is known, and not named
    row = ne.ne_table([tuple(h14_task([h14_run(0x4914, 5)], header_words=9))], "h16")[0]
    assert row["written"] == {} and row["unknown"] == []
    assert ne.ne_table([tuple(h14_task([h14_run(0x4914, 5)]))], "h15")[0]["unknown"] == [0x4914]
    # the H13 address of MacCfg means nothing on H14
    row = ne.ne_table([tuple(h14_task([h14_run(0x7000, 5)]))], "h14")[0]
    assert row["written"] == {} and row["unknown"] == [0x7000]


# ---- files


def test_an_anec_gives_its_stream_and_the_geometry_of_its_header():
    first, _, stream = h13_pair()
    data = anec(stream, len(first), 2)
    assert ne.read_stream(data) == (stream, len(first), 2)
    # libane zero-fills a short payload, so a file cut after the task stream still reads
    assert ne.read_stream(data[:ne.ANEC_HEADER + len(stream)]) == (stream, len(first), 2)
    for broken, message in ((data[:ne.ANEC_HEADER + len(stream) - 4], "do not describe"),
                            (anec(stream, len(first), 0), "do not describe"),
                            (anec(stream, 0, 2), "do not describe"),
                            (anec(stream, len(stream) // 4 + 1, 2), "do not describe"),
                            (data[:100], "neither an HWX nor an ANEC")):
        with pytest.raises(ValueError, match=message):
            ne.read_stream(broken, "x.anec")
    odd = bytearray(data)
    struct.pack_into("<I", odd, 8, 4 * len(first) + 2)
    with pytest.raises(ValueError, match="do not describe"):
        ne.read_stream(bytes(odd))


def test_an_hwx_gives_its_text_section_and_its_program_descriptor():
    first, _, stream = h13_pair()
    assert ne.read_stream(hwx(stream, (len(first) - 1, 2))) == (stream, len(first), 2)
    assert ne.read_stream(hwx(stream)) == (stream, None, None)
    with pytest.raises(ValueError, match="2 __TEXT,__text sections"):
        ne.read_stream(hwx(stream, texts=2))
    with pytest.raises(ValueError, match="2 program descriptors"):
        ne.read_stream(hwx(stream, (len(first) - 1, 2), descriptors=2))
    with pytest.raises(ValueError, match="0 __TEXT,__text sections"):
        ne.read_stream(struct.pack("<8I", ne.HWX_MAGIC, 0, 4, 0, 0, 0, 0, 0))
    whole = hwx(stream, (len(first) - 1, 2))
    with pytest.raises(ValueError, match="runs past the file"):
        ne.read_stream(whole[:-4])
    with pytest.raises(ValueError, match="does not fit in the file"):
        ne.read_stream(whole[:40])
    with pytest.raises(ValueError, match="shorter than its header"):
        ne.read_stream(whole[:16])
    bad = bytearray(whole)
    struct.pack_into("<I", bad, 36, 4)  # a command size under 8
    with pytest.raises(ValueError, match="out of range"):
        ne.read_stream(bytes(bad))


def test_the_load_commands_of_an_hwx_are_read_to_the_last_byte_and_no_further():
    text = words(1, 2, 3, 4)
    note = struct.pack("<2I", 0x99, 8)  # the smallest command there can be

    def program(*tail, declared=2, longer=0):
        """One segment with two sections, the second of them the text, then the commands of `tail`."""
        size = 72 + 2 * 80
        segment = struct.pack("<2I16s4Q4I", 0x19, size + longer, b"__TEXT", 0, 0, 0, 0, 0, 0, declared, 0)
        for name, offset in ((b"__const", 0), (b"__text", 32 + size + len(b"".join(tail)))):
            segment += struct.pack("<16s16s2Q8I", name, b"__TEXT", 0, len(text), offset, *[0] * 7)
        table = segment + b"".join(tail)
        return struct.pack("<8I", ne.HWX_MAGIC, 0, 4, 0, 1 + len(tail), len(table), 0, 0) + table + text

    assert ne.read_stream(program()) == (text, None, None)
    assert ne.read_stream(program(note)) == (text, None, None)
    with pytest.raises(ValueError, match="out of range"):
        ne.read_stream(program(longer=8))  # the command ends after the table
    with pytest.raises(ValueError, match="declares sections outside the command"):
        ne.read_stream(program(note, declared=3))
    with pytest.raises(ValueError, match="out of range"):
        ne.read_stream(struct.pack("<8I", ne.HWX_MAGIC, 0, 4, 0, 1, 0, 0, 0))  # one command, and no table


def test_the_hwx_reader_agrees_with_hwx2anep_on_the_h15_fixtures():
    import hwx2anep

    for path in sorted(FIXTURES.glob("h15-hwx/*/model.hwx")):
        data = path.read_bytes()
        _, sections, _ = hwx2anep.parse_hwx(data)
        (text,) = sections[("__TEXT", "__text")]
        stream, first_words, count = ne.read_stream(data, str(path))
        assert stream == data[text["offset"]:text["offset"] + text["size"]], path
        assert (first_words, count) == (None, None), path


def fixture_programs():
    found = [(path, path.parts[-3][:3]) for path in sorted(FIXTURES.glob("h1?-anec/*/program-0.anec"))]
    return found + [(path, path.parts[-3][:3]) for path in sorted(FIXTURES.glob("h1?-hwx/*/model.hwx"))]


def test_every_checked_in_program_decodes_with_no_address_outside_the_block_tables():
    programs = fixture_programs()
    assert len(programs) >= 19 and {target for _, target in programs} == {"h13", "h14", "h15"}
    for path, target in programs:
        rows = ne.load(str(path), target)
        assert rows and all(row["unknown"] == [] for row in rows), path


def test_what_the_fixtures_write():
    def written(relative, target):
        return [row["written"] for row in ne.load(str(FIXTURES / relative), target)]

    assert written("h13-anec/add/program-0.anec", "h13") == [
        {"KernelCfg": 0x80, "MacCfg": 0x00100000, "MatrixVectorBias": 0, "AccBias": 0, "PostScale": 0}]
    assert written("h13-anec/matvec/program-0.anec", "h13") == [
        {"KernelCfg": 0x82, "MacCfg": 0x00101C00, "MatrixVectorBias": 0, "AccBias": 0, "PostScale": 0x3C00}]
    select = ne.load(str(FIXTURES / "h14-anec/island-b-select-runtime/program-0.anec"), "h14")
    assert [row["written"] for row in select] == [
        {"KernelCfg": 0x10080, "MacCfg": 0x0012000C, "PostScale": 0x3C00}, {},
        {"KernelCfg": 0x10080, "MacCfg": 0x0012000C, "PostScale": 0x3C00}, {}, {}]
    assert [row["last"]["MacCfg"] for row in select] == [(0x0012000C, 0), (0x0012000C, 0), (0x0012000C, 2),
                                                         (0x0012000C, 2), (0x0012000C, 2)]
    assert written("h15-hwx/matvec/model.hwx", "h15") == [{}, {"KernelCfg": 0x10082, "MacCfg": 0x00101C00, "PostScale": 0x3C00}]
    assert written("h15-hwx/add/model.hwx", "h15") == [{}]


def test_the_wrong_target_does_not_pass_quietly():
    """An H13 program read as H14, and the reverse, either fails to split or shows addresses no
    block table lists. It must not come back as a clean table."""
    for relative, wrong in (("h13-anec/matvec/program-0.anec", "h14"), ("h14-anec/matvec/program-0.anec", "h13"),
                            ("h14-anec/island-c-pv/program-0.anec", "h13")):
        try:
            rows = ne.load(str(FIXTURES / relative), wrong)
        except (ValueError, struct.error):
            continue
        assert not rows or any(row["unknown"] for row in rows), (relative, wrong)


# ---- output


def table(*written):
    last, rows = {}, []
    for index, words_written in enumerate(written):
        last.update({name: (value, index) for name, value in words_written.items()})
        rows.append({"index": index, "written": words_written, "last": dict(last), "unknown": []})
    return rows


def test_the_summary_counts_words_and_tasks_that_write_none():
    rows = table({}, {"KernelCfg": 0x10080, "MacCfg": 0x0012000C}, {}, {"MacCfg": 0x00101C00},
                 {"KernelCfg": 0x10082, "MacCfg": 0x00101C00})
    assert ne.summary(rows, "h14") == [
        "task descriptors: 5; writing MacCfg: 3; writing any NE word: 3",
        "MacCfg written | task descriptors | binary point | first | KernelCfg written beside it",
        "- | 2 | - | 0 | - x2",
        "0x00101c00 | 2 | 16 | 3 | - x1, 0x00010082 x1",
        "0x0012000c | 1 | - | 1 | 0x00010080 x1",
        "not writing MacCfg: 1 after an earlier descriptor wrote it, 1 before any did",
        "  (the reference compiler leaves the word out when it would be 0x00100000)",
        "writing MacCfg without a binary point: 1 (no fp16 kernel, or no KernelCfg and a field of 0)",
    ]
    # one MacCfg word beside an fp16 kernel and beside another one
    mixed = table(*[{"KernelCfg": kernel, "MacCfg": 0x00100000} for kernel in (0x82, 0x80, 0x82)])
    assert ne.summary(mixed, "h13")[2] == "0x00100000 | 3 | 20 x2, - x1 | 0 | 0x00000082 x2, 0x00000080 x1"
    bits = ne.summary(rows, "h14", (16, 2))
    assert bits[1].split(" | ")[2] == "bits 16 to 17"
    assert bits[3:5] == ["0x00101c00 | 2 | 0 | 3 | - x1, 0x00010082 x1", "0x0012000c | 1 | 2 | 1 | 0x00010080 x1"]
    assert not any("binary point" in line for line in bits)
    # H13 writes every word, so a missing one there is not the compiler's 0x00100000
    assert not any("leaves the word out" in line for line in ne.summary(rows, "h13"))
    rows[2]["unknown"] = [0x7000, 0x7004]
    rows[4]["unknown"] = [0x7000]
    assert ne.summary(rows, "h14")[-1].startswith("register addresses no block table lists: 2, first 0x07000, 0x07004 (")


def test_unknown_targets_cannot_use_a_guessed_binary_point_width():
    with pytest.raises(ValueError, match="unknown ANE target"):
        ne.binary_point(0x3100, "h19")
    with pytest.raises(ValueError, match="unknown ANE target"):
        ne.descriptor_binary_point({"KernelCfg": 2}, "h19")


def test_the_binary_point_is_20_plus_a_signed_field_from_bit_8():
    """Words the reference compiler wrote for ANEBinaryPoint = B (mil-hwx-compiler, research/bitfield_sweeps)."""
    for targets, words in ((("h13", "h14", "h15"), {4: 0x00101000, 16: 0x00101C00, 19: 0x00101F00}),
                           (("h16", "h17", "h18"), {4: 0x00103000, 16: 0x00103C00, 19: 0x00103F00})):
        for target in targets:
            for b, word in {**words, 20: 0x00100000, 21: 0x00100100, 31: 0x00100B00}.items():
                assert ne.binary_point(word, target) == b, (target, b)
                assert ne.binary_point(word | 0x0803C01F, target) == b  # the other bits do not count


def test_settings_that_differ_by_less_than_four_are_told_apart():
    """Bits 10 to 13, what this printed before, read 7 for all four."""
    rows = table(*[{"MacCfg": 0x00101C00 + (step << 8)} for step in range(4)])
    assert [line.split(" | ")[2] for line in ne.summary(rows, "h13")[2:6]] == ["16", "17", "18", "19"]
    assert [line.split(" | ")[2] for line in ne.summary(rows, "h13", (10, 4))[2:6]] == ["7"] * 4


def test_a_reading_the_compiler_never_writes_is_marked():
    assert ne.binary_point_text({"MacCfg": 0x00101C00}, "h16") == "48 (no such setting)"  # an H13 word read as H16
    assert ne.binary_point_text({"MacCfg": 0x00100C00}, "h14") == "32 (no such setting)"
    assert ne.binary_point_text({}, "h14") == "-"


@pytest.mark.parametrize("target", ne.TARGETS)
def test_the_first_and_last_setting_are_not_marked_and_their_neighbours_are(target):
    field = 0x1F if target in ("h13", "h14", "h15") else 0x3F

    def text(b):
        return ne.binary_point_text({"KernelCfg": 0x82, "MacCfg": 0x00100000 | (b - 20 & field) << 8}, target)
    assert [text(4), text(31)] == ["4", "31"]
    # the 5-bit field ends at 31, so 32 is one that only the 6-bit field can hold beside 4
    assert text(3) == ("35 (no such setting)" if field == 0x1F else "3 (no such setting)")
    assert field == 0x1F or text(32) == "32 (no such setting)"


def word_for(target, b):
    """The MacCfg word of the research/bitfield_sweeps H16 table at binary point b, on either width."""
    field = 0x1F if target in ("h13", "h14", "h15") else 0x3F
    return 0x00100000 | (b - 20 & field) << 8


@pytest.mark.parametrize("target", ne.TARGETS)
def test_every_raw_field_value_decodes_to_its_two_complement_setting(target):
    """The 5- and 6-bit fields are B - 20 in two's complement at bit 8: every raw value, every edge."""
    width = 5 if target in ("h13", "h14", "h15") else 6
    for raw in range(1 << width):
        word = 0x00100000 | raw << 8
        expected = 20 + raw - (raw >> width - 1 << width)  # raw >= 2**(width-1) wraps negative
        assert ne.binary_point(word, target) == expected, (target, raw)
    # the four encodings an exhaustive sweep pins at its edges
    assert ne.binary_point(0x00100000, target) == 20                       # raw 0
    assert ne.binary_point(0x00100B00, target) == 31                       # raw 11: last compiler setting
    assert ne.binary_point(0x00100C00, target) == 32                       # raw 12: first the compiler never writes
    edge = 0x00101F00 if width == 5 else 0x00103F00                        # raw 31 (5-bit) / 63 (6-bit)
    assert ne.binary_point(edge, target) == 19                             # the deepest negative wrap


def test_the_same_field_word_reads_differently_on_the_two_family_widths():
    """A raw value that only the 6-bit field reaches: its bit 5 is foreign noise to the 5-bit family."""
    assert ne.binary_point(0x00101F00, "h15") == 19  # 5-bit: raw 31 wraps to -1
    assert ne.binary_point(0x00101F00, "h16") == 51  # 6-bit: raw 31 is a positive 11 over 40
    assert ne.binary_point(0x00103F00, "h16") == 19  # 6-bit: raw 63 wraps to -1
    assert ne.binary_point(0x00103F00, "h15") == 19  # 5-bit: bit 5 sits outside the field and does not count


@pytest.mark.parametrize("target", ne.TARGETS)
def test_no_bit_outside_the_field_changes_the_reading(target):
    """Flipping each foreign bit of a MacCfg word, one at a time, leaves the binary point alone."""
    width = 5 if target in ("h13", "h14", "h15") else 6
    field_bits = set(range(8, 8 + width))
    base = word_for(target, 4)  # raw 16 (5-bit) / 48 (6-bit): the compiler's lowest setting, B = 4
    for bit in range(32):
        if bit in field_bits:
            continue
        assert ne.binary_point(base | 1 << bit, target) == 4, (target, bit)


@pytest.mark.parametrize("target", ne.TARGETS)
def test_the_text_marks_exactly_the_settings_the_compiler_never_writes(target):
    """4..31 are plain on both widths; the positive wrap past 31 is marked up to the field's top."""
    width = 5 if target in ("h13", "h14", "h15") else 6
    marked_top = 35 if width == 5 else 51  # 5-bit: raw 15 -> 35; 6-bit: raw 31 -> 51
    for b in range(4, 32):
        assert ne.binary_point_text({"KernelCfg": 0x82, "MacCfg": word_for(target, b)}, target) == str(b)
    for b in range(32, marked_top + 1):
        assert ne.binary_point_text({"KernelCfg": 0x82, "MacCfg": word_for(target, b)}, target) == f"{b} (no such setting)"


@pytest.mark.parametrize("target", ne.TARGETS)
def test_a_descriptor_at_the_first_and_last_compiler_setting_is_binary_point_or_none_by_kernel(target):
    """B = 4 and B = 31 read through a descriptor only when its kernel is fp16."""
    for b in (4, 31):
        word = word_for(target, b)
        assert ne.descriptor_binary_point({"KernelCfg": 0x82, "MacCfg": word}, target) == b
        for kernel in (0, 1, 3):
            written = {"KernelCfg": (0x82 & ~3) | kernel, "MacCfg": word}
            assert ne.descriptor_binary_point(written, target) is None
        assert ne.binary_point_text({"KernelCfg": 0x82, "MacCfg": word}, target) == str(b)


@pytest.mark.parametrize("program,points", [
    ("add", ["-"]), ("mul", ["-"]), ("matvec", ["-", "16"]), ("relu", ["16"]), ("elu", ["16"]),
    ("clip-high", ["16"]), ("clip-low", ["16"])])
def test_the_checked_in_h18_programs_show_a_binary_point_on_their_fp16_descriptors_only(program, points):
    rows = ne.load(str(ROOT / f"tests/fixtures/h18-{program}/program-0.hwx"), "h18")
    assert [ne.binary_point_text(row["written"], "h18") for row in rows] == points


@pytest.mark.parametrize("target,kernel,words_at", [
    ("h13", 0x10082, {4: 0x00101000, 16: 0x00101C00, 20: 0x00100000, 31: 0x00100B00}),
    ("h13", 0x4082, {4: 0x00101000, 16: 0x00101C00, 20: 0x00100000, 31: 0x00100B00}),
    ("h14", 0x10082, {4: 0x00101000, 16: 0x00101C00, 20: None, 31: 0x00100B00}),
    ("h14", None, {4: 0x0010100C, 16: 0x00101C0C, 31: 0x00100B0C}),
    ("h17", 0x10010082, {4: 0x00103000, 16: 0x00103C00, 20: None, 31: 0x00100B00}),
    ("h17", 0x10082, {4: 0x0012300C, 16: 0x00123C0C, 20: 0x0012000C, 31: 0x00120B0C})])
def test_an_fp16_descriptor_shows_the_setting_it_was_compiled_with(target, kernel, words_at):
    """KernelCfg and MacCfg as the reference compiler wrote them for ANEBinaryPoint = B; None: left out."""
    for b, word in words_at.items():
        written = {name: value for name, value in (("KernelCfg", kernel), ("MacCfg", word)) if value is not None}
        assert ne.descriptor_binary_point(written, target) == b


@pytest.mark.parametrize("target,written", [
    # descriptors whose words stay the same at every setting: the kernel is int8 (1) or KernelCfg holds 0
    ("h13", {"KernelCfg": 0x80, "MacCfg": 0x00100000}), ("h13", {"KernelCfg": 0x1080, "MacCfg": 0x00100000}),
    ("h13", {"KernelCfg": 0x81, "MacCfg": 0x00100000}), ("h14", {"KernelCfg": 0x81}),
    ("h17", {"KernelCfg": 0x10000081}), ("h14", {}),
    # both low bits of KernelCfg set: in no program read so far, and not the fp16 value
    ("h14", {"KernelCfg": 0x83, "MacCfg": 0x00101C00}),
    # fp16 at B = 20 in the sweep, but nothing in the two words shows it
    ("h14", {"MacCfg": 0x0010000C}),
    # H13 writes every word: one that is missing there is not the compiler's 0x00100000
    ("h13", {"KernelCfg": 0x82})])
def test_a_descriptor_that_shows_no_binary_point_gets_none(target, written):
    assert ne.descriptor_binary_point(written, target) is None
    assert ne.binary_point_text(written, target) == "-"


def test_a_task_that_leaves_the_word_out_gets_no_binary_point_from_an_earlier_one():
    rows = table({"MacCfg": 0x00101C00}, {})
    cells = [line.split("\t") for line in ne.tsv(rows, "h14")[1:]]
    assert [(line[6], line[7], line[8]) for line in cells] == [("0x00101c00", "0", "16"), ("0x00101c00", "0", "-")]


def test_only_a_task_with_an_fp16_kernel_has_a_binary_point():
    def cell(written, target="h14"):
        return ne.tsv(table(written), target)[1].split("\t")[-1]

    assert cell({"KernelCfg": 0x82, "MacCfg": 0x00100000}) == "20"
    assert cell({"KernelCfg": 0x10082, "MacCfg": 0x00121C0C}) == "16"
    assert cell({"KernelCfg": 0x81, "MacCfg": 0x00101C00}) == "-"  # an int8 kernel
    assert cell({"KernelCfg": 0x80, "MacCfg": 0x00100000}, "h13") == "-"  # an elementwise add
    assert cell({"KernelCfg": 0x82}) == "20"  # H14 leaves MacCfg out of an fp16 task: the word is then 0x00100000
    assert cell({"KernelCfg": 0x82}, "h13") == "-"  # H13 writes every word: no word left out
    # H14 leaves KernelCfg out of an fp16 matmul: only a field other than 0 tells it from another task
    assert cell({"MacCfg": 0x00101C0C}) == "16"
    assert cell({"MacCfg": 0x0010000C}) == "-"


def test_a_word_that_two_kinds_of_task_write_shows_the_binary_point_and_counts_the_others():
    rows = table({"KernelCfg": 0x82, "MacCfg": 0x00100000}, {"KernelCfg": 0x80, "MacCfg": 0x00100000})
    lines = ne.summary(rows, "h13")
    assert lines[2] == "0x00100000 | 2 | - x1, 20 x1 | 0 | 0x00000080 x1, 0x00000082 x1"
    assert lines[-1].startswith("writing MacCfg without a binary point: 1 (")
    assert not any("without a binary point" in line for line in ne.summary(rows, "h13", (10, 4)))


def test_the_fixture_matmuls_have_the_default_binary_point():
    for target, points in (("h13", [16]), ("h14", [16, 16])):
        rows = ne.load(str(FIXTURES / f"{target}-anec/matvec/program-0.anec"), target)
        assert [line.split("\t")[-1] for line in ne.tsv(rows, target)[1:]] == [str(point) for point in points]


def test_the_tsv_has_one_line_per_task():
    rows = table({}, {"KernelCfg": 0x10080, "MacCfg": 0x0012000C, "PostScale": 0x3C00}, {})
    assert ne.tsv(rows, "h14") == [
        "task\tKernelCfg\tMacCfg\tMatrixVectorBias\tAccBias\tPostScale\tMacCfg_last_written\tMacCfg_last_written_by"
        "\tbinary_point",
        "0\t-\t-\t-\t-\t-\t-\t-\t-",
        "1\t0x00010080\t0x0012000c\t-\t-\t0x00003c00\t0x0012000c\t1\t-",
        "2\t-\t-\t-\t-\t-\t0x0012000c\t1\t-",
    ]


def test_two_programs_are_compared_by_position_and_by_count():
    left = table({"MacCfg": 0x00101C00}, {}, {"KernelCfg": 0x82, "MacCfg": 0x00101C00})
    assert ne.difference(left, table(*[row["written"] for row in left])) == ([
        "task descriptors: 3 and 3", "the two write each MacCfg word the same number of times",
        "every task descriptor writes the same NE words in both"], False)
    lines, differs = ne.difference(left, table({"MacCfg": 0x00103C00}, {"MacCfg": 0x00101C00}, {"KernelCfg": 0x82}))
    assert differs and lines == [
        "task descriptors: 3 and 3",
        "MacCfg written | in the first | in the second",
        "0x00101c00 | 2 | 1",
        "0x00103c00 | 0 | 1",
        "task descriptors whose written word differs: MacCfg 3",
        "task 0: MacCfg 0x00101c00 and 0x00103c00",
        "task 1: MacCfg - and 0x00101c00",
        "task 2: MacCfg 0x00101c00 and -",
    ]
    # the same words in another order: equal counts, different positions
    lines, differs = ne.difference(left, table({}, {"MacCfg": 0x00101C00}, {"KernelCfg": 0x82, "MacCfg": 0x00101C00}))
    assert differs and lines[1] == "the two write each MacCfg word the same number of times"
    assert lines[2] == "task descriptors whose written word differs: MacCfg 2"
    lines, differs = ne.difference(left, left[:2])
    assert differs and lines[-1] == "the numbers of task descriptors differ: no comparison by position"
    many = table(*[{"MacCfg": index} for index in range(50)])
    lines, _ = ne.difference(many, table(*[{"MacCfg": index + 1} for index in range(50)]), limit=5)
    assert lines[2:5] == ["0x00000000 | 1 | 0", "0x00000032 | 0 | 1", "task descriptors whose written word differs: MacCfg 50"]
    assert len(lines) == 5 + 5  # five tasks shown, not fifty


def test_the_command_line(tmp_path, capsys):
    add = str(FIXTURES / "h13-anec/add/program-0.anec")
    matvec = str(FIXTURES / "h13-anec/matvec/program-0.anec")
    assert ne.main(["--target", "h13", add]) == 0
    assert "0x00100000 | 1 | - | 0 | 0x00000080 x1" in capsys.readouterr().out
    assert ne.main(["--target", "h13", "--bits", "20:1", add]) == 0
    assert "0x00100000 | 1 | 1 | 0 | 0x00000080 x1" in capsys.readouterr().out
    assert ne.main(["--target", "h13", "--tsv", matvec]) == 0
    assert capsys.readouterr().out.splitlines()[1] == "0\t0x00000082\t0x00101c00\t0x00000000\t0x00000000\t0x00003c00\t0x00101c00\t0\t16"
    assert ne.main(["--target", "h13", add, "--diff", add]) == 0
    assert "every task descriptor writes the same NE words in both" in capsys.readouterr().out
    assert ne.main(["--target", "h13", add, "--diff", matvec]) == 1
    assert "task 0: KernelCfg 0x00000080 and 0x00000082; MacCfg 0x00100000 and 0x00101c00; PostScale" in capsys.readouterr().out
    assert ne.main(["--target", "h13", str(tmp_path / "missing.anec")]) == 2
    assert "ane_td_ne:" in capsys.readouterr().err
    odd = tmp_path / "odd.anec"
    odd.write_bytes(anec(h14_stream(h14_task([h14_run(0x7000, 5)])), 10, 1))
    assert ne.main(["--target", "h14", str(odd)]) == 2  # an address no block table lists
    assert "register addresses no block table lists: 1, first 0x07000" in capsys.readouterr().out
    assert ne.main(["--target", "h14", str(odd), "--diff", str(odd)]) == 2
    with pytest.raises(SystemExit):
        ne.main(["--target", "h13", add, "--bits", "30:4"])
    with pytest.raises(SystemExit):
        ne.main([add])  # no --target: it is never guessed


@pytest.mark.parametrize("text,bits", [("0:32", (0, 32)), ("0:1", (0, 1)), ("31:1", (31, 1)), ("-1:4", None),
                                       ("0:0", None), ("1:32", None), ("32:1", None), ("x:4", None),
                                       ("4", None), ("1:2:3", None), (":8", None), ("8:", None)])
def test_the_bits_option_takes_ranges_inside_the_word_only(text, bits):
    if bits:
        assert ne.bit_range(text) == bits
    else:
        with pytest.raises(argparse.ArgumentTypeError):
            ne.bit_range(text)


# ---- three cases of #944, on the summary() that #943 changed


def bits_printed(rows, lsb, width):
    """{MacCfg word as printed: its watched bits as printed} from the summary's lines, one per word."""
    return {line.split(" | ")[0]: line.split(" | ")[2] for line in ne.summary(rows, "h13", (lsb, width))[2:-1]}


def test_the_watched_bits_are_the_range_asked_for_and_no_neighbour():
    """Bits 10 to 13: bit 9 below and bit 14 above never reach the number, whatever else the word holds."""
    cases = {0x00003C00: 15, 0x00004200: 0, 0xFFFFC3FF: 0, 0x00002400: 9, 0x00007E00: 15, 0xFFFFFFFF: 15,
             0x00000400: 1, 0x00002000: 8}
    rows = table(*[{"MacCfg": word} for word in cases])
    assert bits_printed(rows, 10, 4) == {ne.hexword(word): str(value) for word, value in cases.items()}
    # any other range the same way: one bit at either end of the word, the bits between, the whole word
    one = table({"MacCfg": 0x80000001})
    assert [bits_printed(one, lsb, width)["0x80000001"] for lsb, width in ((0, 1), (31, 1), (1, 30), (0, 32))] == [
        "1", "1", "0", str(0x80000001)]


def test_with_no_bits_option_the_column_is_the_binary_point(tmp_path, capsys):
    """No --bits prints the binary point column (#951's default; the word has no fp16
    kernel, so it reads '-'). MacCfg 0x600 has bits 9 and 10 set: 10:4 reads 1, 9:4 reads 3."""
    task = h14_task([h14_run(0xD00, 0x10080, 0x00000600)])
    program = tmp_path / "bits.anec"
    program.write_bytes(anec(h14_stream(task), len(task), 1))
    assert ne.main(["--target", "h14", str(program)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1].startswith("MacCfg written | task descriptors | binary point | ")
    assert out[2] == "0x00000600 | 1 | - | 0 | 0x00010080 x1"
    assert ne.main(["--target", "h14", str(program), "--bits", "10:4"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1].startswith("MacCfg written | task descriptors | bits 10 to 13 | ")
    assert out[2] == "0x00000600 | 1 | 1 | 0 | 0x00010080 x1"
    assert ne.main(["--target", "h14", str(program), "--bits", "9:4"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1].startswith("MacCfg written | task descriptors | bits 9 to 12 | ")
    assert out[2] == "0x00000600 | 1 | 3 | 0 | 0x00010080 x1"


def test_an_h14_task_of_1024_words_or_more_is_one_task():
    """The size of an H14 to H18 task is an eleven-bit field: its top bit counts."""
    big = h14_task([h14_run(0xD00, 0x10082, 0x00101C00)] + [h14_run(0x0504, index) for index in range(600)])
    small = h14_task([h14_run(0x0504, 1)])
    assert 1024 <= len(big) <= 0x7FF
    tasks = ne.split_tasks(h14_stream(big, small), "h14", None, 2)
    assert tasks == [tuple(big), tuple(small)]
    assert [row["written"] for row in ne.ne_table(tasks, "h14")] == [{"KernelCfg": 0x10082, "MacCfg": 0x00101C00}, {}]


def test_the_last_summary_line_tells_tasks_after_a_maccfg_write_from_tasks_before_any():
    rows = table({}, {}, {}, {"MacCfg": 0x00101C00}, {}, {"KernelCfg": 0x82})
    assert ne.summary(rows, "h13")[-1] == "not writing MacCfg: 2 after an earlier descriptor wrote it, 3 before any did"


def run_main(argv):
    try:
        return ne.main(argv)
    except SystemExit as exit_code:
        return exit_code.code


@pytest.fixture
def h18_program():
    paths = sorted(ROOT.glob("tests/fixtures/h18-*/program-0.hwx"))
    assert paths, "the checked-in H18 programs are missing"
    return str(paths[0])


def test_the_rejected_option_combinations_exit_with_a_usage_error(h18_program):
    for argv in (
        [h18_program, "--target", "h18", "--tsv", "--bits", "8:6"],
        [h18_program, "--target", "h18", "--diff", h18_program, "--tsv"],
        [h18_program, "--target", "h18", "--diff", h18_program, "--bits", "8:6"],
    ):
        assert run_main(argv) == 2


def test_the_tsv_run_of_a_checked_in_program_succeeds(h18_program, capsys):
    assert run_main([h18_program, "--target", "h18", "--tsv"]) in (0, 2)
    captured = capsys.readouterr()
    assert captured.out.startswith("task\t")

def test_the_diff_of_a_program_with_itself_agrees(h18_program, capsys):
    assert run_main([h18_program, "--target", "h18", "--diff", h18_program]) == 0
    out = capsys.readouterr().out
    assert "the two write each MacCfg word the same number of times" in out


def test_the_diff_of_two_different_programs_reports_the_differences(h18_program, capsys):
    other = str(max(ROOT.glob("tests/fixtures/h18-*/program-0.hwx")))
    code = run_main([h18_program, "--target", "h18", "--diff", other])
    out = capsys.readouterr().out
    assert code in (0, 1)
    assert ("the two write each MacCfg word the same number of times" in out) == (code == 0)
