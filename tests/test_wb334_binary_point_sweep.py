#!/usr/bin/env python3
"""tools/ane_td_ne.py's binary point against words the reference compiler wrote at a known setting.

tests/fixtures/wb334-binary-point-sweep/binary_point_sweep.json is a copy of mil-hwx-compiler's
tests/fixtures/binary_point_sweep.json: KernelCfg and MacCfg of 160 task descriptors (14 programs, H13 to H18), compiled
once without `ANEBinaryPoint` and once at each value the compiler took. A descriptor whose MacCfg moves with the setting
has that setting. One whose MacCfg never moves has none.

receipts/2026-12-24-wb334-binary-point-audit ran this comparison by hand, from a compiler checkout. Here it runs with
the suite. The other tests of the binary point use words written out in the test. No device is involved.
"""
import collections
import contextlib
import hashlib
import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_td_ne as ne  # noqa: E402

DIR = ROOT / "tests" / "fixtures" / "wb334-binary-point-sweep"
COPY = DIR / "binary_point_sweep.json"
SWEEP = json.loads(COPY.read_text())
NARROW = ("h13", "h14", "h15")  # a 5-bit field; the others have 6
EVERY = tuple(range(4, 32))
SOME = (4, 6, 12, 16, 20, 31)

Descriptor = collections.namedtuple("Descriptor", "case target task kernel words moves")


def number(text):
    return None if text is None else int(text, 16)


def descriptors():
    """One for each task descriptor of each program and target. `words` is {setting: MacCfg, None when left out}."""
    found = []
    for name, targets in SWEEP["cases"].items():
        for target, case in targets.items():
            compiles = {int(b): words for b, words in case["sweep"].items() if words}
            for task, (kernel, _) in enumerate(case["tasks"]):
                words = {b: number(compiled[task]) for b, compiled in compiles.items()}
                moves = len({ne.OMITTED_MACCFG if word is None else word for word in words.values()}) > 1
                found.append(Descriptor(name, target, task, number(kernel), words, moves))
    return found


DESCRIPTORS = descriptors()
MOVING = [d for d in DESCRIPTORS if d.moves]


def written(descriptor, b):
    pair = (("KernelCfg", descriptor.kernel), ("MacCfg", descriptor.words[b]))
    return {name: value for name, value in pair if value is not None}


def test_the_copy_is_the_file_its_checksum_names():
    digest, name = (DIR / "SHA256SUMS").read_text().split()
    assert name == COPY.name and hashlib.sha256(COPY.read_bytes()).hexdigest() == digest
    assert SWEEP["schema"] == "mil-hwx/binary-point-sweep/v1"
    assert SWEEP["attribute"] == "program ANEBinaryPoint = int32(B)"
    assert digest in (DIR / "README.md").read_text()


def test_the_sweep_has_the_programs_targets_and_settings_the_receipt_counted():
    assert len(SWEEP["cases"]) == 14 and len(DESCRIPTORS) == 160 and len(MOVING) == 95
    for name, targets in SWEEP["cases"].items():
        assert tuple(targets) == ne.TARGETS, name
        for target, case in targets.items():
            assert all(len(words) == len(case["tasks"]) for words in case["sweep"].values() if words)
            taken = tuple(sorted(int(b) for b, words in case["sweep"].items() if words))
            refused = tuple(sorted(int(b) for b, words in case["sweep"].items() if not words))
            # one program was compiled at every value; the compiler takes 4 to 31 and nothing else
            assert (taken, refused) == ((EVERY, (-1, 0, 1, 2, 3, 32, 63, 64)) if name == "mm_rt_64" else (SOME, ()))


def test_without_the_attribute_the_compiler_writes_what_it_writes_at_16():
    for name, targets in SWEEP["cases"].items():
        for target, case in targets.items():
            assert [word for _, word in case["tasks"]] == case["sweep"]["16"], (name, target)


@pytest.mark.parametrize("target", ne.TARGETS)
def test_only_the_field_moves_and_it_holds_the_setting_less_20(target):
    """Read from the words alone, without the tool: bits 8 to 12 on H13 to H15, 8 to 13 on H16 to H18."""
    mask = (0x1F if target in NARROW else 0x3F) << 8
    mine = [d for d in MOVING if d.target == target]
    assert mine
    for d in mine:
        words = {b: ne.OMITTED_MACCFG if word is None else word for b, word in d.words.items()}
        assert len({word & ~mask for word in words.values()}) == 1, d
        assert all(word & mask == (b - 20 << 8) & mask for b, word in words.items()), d


@pytest.mark.parametrize("target", ne.TARGETS)
def test_the_tool_reads_the_setting_out_of_every_word_that_moves(target):
    count = 0
    for d in MOVING:
        if d.target == target:
            for b, word in d.words.items():
                assert ne.binary_point(ne.OMITTED_MACCFG if word is None else word, target) == b, (d, b)
                count += 1
    assert count == (142 if target == "h13" else 112)  # H13 has 20 such descriptors, the others 15


def test_below_20_the_two_widths_write_different_words_and_a_5_bit_one_read_as_6_bits_is_32_too_high():
    """So --target cannot be guessed from an H13 to H15 program. A 6-bit word reads the same either
    way: the 5-bit read drops its bit 13."""
    by_setting = collections.defaultdict(lambda: collections.defaultdict(set))
    for d in MOVING:
        for b, word in d.words.items():
            if word is not None:
                by_setting[b]["narrow" if d.target in NARROW else "wide"].add(word >> 8 & 0x3F)
    for b, fields in sorted(by_setting.items()):
        assert fields == {"narrow": {b - 20 & 0x1F}, "wide": {b - 20 & 0x3F}}, b
        if b < 20:
            assert ne.binary_point((b - 20 & 0x3F) << 8, "h15") == b
            assert ne.binary_point((b - 20 & 0x1F) << 8, "h16") == b + 32  # bit 12 is no sign bit there
        else:
            assert fields["narrow"] == fields["wide"]


def test_a_descriptor_shows_its_setting_unless_it_is_20_with_no_kernel_word():
    """The count of the receipt: 1,186 right, 38 that show none, no wrong number."""
    counts, hidden = collections.Counter(), []
    for d in DESCRIPTORS:
        for b in d.words:
            got, want = ne.descriptor_binary_point(written(d, b), d.target), b if d.moves else None
            counts["right" if got == want else "shows none" if got is None else "wrong number"] += 1
            if got != want:
                hidden.append((d, b))
    assert counts == {"right": 1186, "shows none": 38}
    # all 38 are one case: B = 20 where KernelCfg is left out, so neither word says the kernel is fp16
    assert all(b == 20 and d.kernel is None and d.target != "h13" for d, b in hidden)
    # 15 leave MacCfg out as well; the others write it with a field of 0, which is also what a kernel that is not fp16 has
    assert collections.Counter(d.words[20] for d, _ in hidden) == {
        None: 15, 0x0010000C: 15, 0x0011000C: 5, 0x08100000: 3}
    assert hidden == [(d, 20) for d in MOVING if d.kernel is None]


def test_a_descriptor_whose_word_never_moves_shows_none_at_any_setting():
    still = [d for d in DESCRIPTORS if not d.moves]
    assert len(still) == 65
    for d in still:
        assert {ne.binary_point_text(written(d, b), d.target) for b in d.words} == {"-"}, d
        # H13 writes 0x00100000 beside a kernel that is not fp16; H14 to H18 leave the word out
        assert set(d.words.values()) == ({ne.OMITTED_MACCFG} if d.target == "h13" else {None}), d
        assert d.kernel is None or d.kernel & 3 != ne.FP16_KERNEL, d


def test_no_setting_the_compiler_took_is_marked_as_no_such_setting():
    texts = {ne.binary_point_text(written(d, b), d.target) for d in MOVING for b in d.words}
    assert texts == {str(b) for b in EVERY} | {"-"}


def test_h14_to_h18_leave_the_word_out_exactly_where_it_would_be_0x00100000():
    left_out = 0
    for d in MOVING:
        constant = next(word for word in d.words.values() if word is not None) & ~(0x3F << 8)
        for b, word in d.words.items():
            would_be = constant | (b - 20 & (0x1F if d.target in NARROW else 0x3F)) << 8
            if d.target == "h13":
                assert word == would_be, (d, b)  # H13 writes every word
            else:
                assert word == (None if would_be == ne.OMITTED_MACCFG else would_be), (d, b)
                left_out += word is None
    assert left_out == 37


def task(target, writes):
    """A task descriptor that writes these NE words, as the tuple of words ne_table takes: a header
    of zeros, then one record of one word for each."""
    base, body = ne.ne_base(target), []
    for name, value in writes.items():
        address = base + 4 * ne.NE_WORDS.index(name)
        body += [address if target == "h13" else address // 4, value]
    return tuple([0] * ne.HEADER_WORDS[target] + body)


@pytest.mark.parametrize("target", ne.TARGETS)
def test_the_table_of_a_program_shows_each_descriptor_its_own_setting(target):
    """Per task descriptor, through the record decoder, the NE table and the --tsv column. The column
    is the descriptor's own: in 20 rows of each H14 to H18 target a descriptor without a binary point
    follows one that wrote MacCfg, and the word "last written" there would read as a setting."""
    not_its_own = 0
    for name in SWEEP["cases"]:
        mine = [d for d in DESCRIPTORS if (d.case, d.target) == (name, target)]
        for b in mine[0].words:
            rows = ne.ne_table([task(target, written(d, b)) for d in mine], target)
            assert [row["written"] for row in rows] == [written(d, b) for d in mine]
            assert all(not row["unknown"] for row in rows)
            column = [line.split("\t")[-1] for line in ne.tsv(rows, target)[1:]]
            expected = ["-" if not d.moves or (b == 20 and d.kernel is None) else str(b) for d in mine]
            assert column == expected, (name, target, b)
            for row, shown in zip(rows, column):
                if "MacCfg" not in row["written"] and "MacCfg" in row["last"]:
                    carried = ne.binary_point_text({"MacCfg": row["last"]["MacCfg"][0]}, target)
                    not_its_own += shown == "-" and carried != "-"
    assert not_its_own == (0 if target == "h13" else 20)


PAIR_AT_20 = {  # mm_const_pair at B = 20: (MacCfg each descriptor writes, the column)
    "h13": ([0x0010000C, 0x00100000, 0x00100000], ["20", "20", "20"]),  # every kernel word is there
    "h14": ([0x0010000C, None, None], ["-", "-", "-"]),
    "h15": ([0x0010000C, None, None], ["-", "-", "-"]),
    "h16": ([0x0010000C, None, None], ["-", "-", "-"]),
    "h17": ([0x0010000C, None, None], ["-", "20", "20"]),  # the two write KernelCfg, fp16, and no MacCfg
    "h18": ([0x0010000C, 0x08100000, 0x08100000], ["-", "-", "-"]),  # another bit is set: not left out
}


@pytest.mark.parametrize("target", ne.TARGETS)
def test_three_descriptors_at_20_show_it_only_where_a_kernel_word_says_fp16(target):
    pair = [d for d in DESCRIPTORS if (d.case, d.target) == ("mm_const_pair", target)]
    rows = ne.ne_table([task(target, written(d, 20)) for d in pair], target)
    words, column = PAIR_AT_20[target]
    assert [row["written"].get("MacCfg") for row in rows] == words
    assert [line.split("\t")[-1] for line in ne.tsv(rows, target)[1:]] == column
    last = [(word, index) if word is not None else (words[0], 0) for index, word in enumerate(words)]
    assert [row["last"]["MacCfg"] for row in rows] == last
    # the two columns before it: the word last written and the descriptor that wrote it
    assert [tuple(line.split("\t")[-3:-1]) for line in ne.tsv(rows, target)[1:]] == [
        (f"0x{word:08x}", str(by)) for word, by in last]


def test_the_receipt_script_prints_its_numbers_from_this_copy():
    """receipts/2026-12-24-wb334-binary-point-audit/README.md quotes these three lines' numbers."""
    script = ROOT / "receipts" / "2026-12-24-wb334-binary-point-audit" / "check_sweep.py"
    spec = importlib.util.spec_from_file_location("check_sweep", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        module.sweep(COPY)
    assert printed.getvalue().splitlines() == [
        "MacCfg alone (#943): {'WRONG NUMBER': 82, 'right': 1105, 'shows none': 37}",
        "this rule: {'right': 1186, 'shows none': 38}",
        "MacCfg left out after an earlier descriptor of the program wrote another word: 12"]
    readme = script.with_name("README.md").read_text()
    assert "| 1,186 | 38 | 0 |" in readme and "| 1,105 | 37 | 82 |" in readme
