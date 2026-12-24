#!/usr/bin/env python3
"""What tools/ane_td_ne.py shows for task descriptors whose binary point is known.

    check_sweep.py MIL_HWX_CHECKOUT      (joshuaswarren/mil-hwx-compiler with #124: tests/fixtures/binary_point_sweep.json)

The sweep holds KernelCfg and MacCfg of 160 task descriptors, compiled at each ANEBinaryPoint. A descriptor whose MacCfg
moves with the setting has that setting. One whose MacCfg never moves has none. The oracle corpus was compiled without the
setting, so B = 16 there. Opens no device.
"""
import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import ane_td_ne as ne


def number(text):
    return None if text is None else int(text, 16)


def mac_at(words, index):
    """The MacCfg a compile left in slot `index`. A word the compile never wrote reads as the
    OMITTED_MACCFG sentinel; a word it did write -- including 0x0 -- reads as itself. (The old
    `number(w) or OMITTED_MACCFG` conflated a written 0x0 with a missing word.)"""
    text = words[index]
    return ne.OMITTED_MACCFG if text is None else number(text)


def from_word_only(written, target):
    """What the tool showed in #943: MacCfg alone, whatever the kernel."""
    return ne.binary_point(written["MacCfg"], target) if "MacCfg" in written else None


def moves_at(compiles, index):
    """True when some compile of this task wrote a different MacCfg here: the slot carries the setting."""
    return len({mac_at(words, index) for words in compiles.values()}) > 1


def sweep(path):
    counts, left_out = collections.defaultdict(collections.Counter), 0
    for targets in json.loads(path.read_text())["cases"].values():
        for target, case in targets.items():
            compiles = {int(b): words for b, words in case["sweep"].items() if words}
            for index, (kernel, _) in enumerate(case["tasks"]):
                moves = moves_at(compiles, index)
                for b, words in compiles.items():
                    pair = (("KernelCfg", number(kernel)), ("MacCfg", number(words[index])))
                    written = {name: value for name, value in pair if value is not None}
                    earlier = [word for word in words[:index] if word]
                    left_out += (moves and target != "h13" and words[index] is None and bool(earlier)
                                 and number(earlier[-1]) != ne.OMITTED_MACCFG)
                    for name, read in (("MacCfg alone (#943)", from_word_only), ("this rule", ne.descriptor_binary_point)):
                        got, want = read(written, target), b if moves else None
                        counts[name]["right" if got == want else "shows none" if got is None else "WRONG NUMBER"] += 1
    for name, count in counts.items():
        print(f"{name}: {dict(count)}")
    print(f"MacCfg left out after an earlier descriptor of the program wrote another word: {left_out}")


def corpus(root):
    """An fp16 descriptor without MacCfg would read 20 here, against a corpus compiled at 16."""
    for target in ne.TARGETS:
        base, counts = ne.ne_base(target), collections.Counter()
        for path in (root / target).rglob("*.json"):
            for task in json.loads(path.read_text()).get("task_descriptors") or []:
                for block in task["blocks"].values():
                    if block.get("name") == "ne":
                        words = {int(key, 16): int(value, 16) for key, value in block["words"].items()}
                        written = {name: words[base + 4 * slot] for slot, name in enumerate(ne.NE_WORDS) if base + 4 * slot in words}
                        fp16 = "-" if "KernelCfg" not in written else "fp16" if written["KernelCfg"] & 3 == ne.FP16_KERNEL else "other"
                        counts[f"kernel {fp16}: {ne.binary_point_text(written, target)}"] += 1
        print(target, dict(sorted(counts.items())))


def main(argv):
    if len(argv) != 1:
        sys.exit(__doc__)
    try:
        sweep(Path(argv[0]) / "tests/fixtures/binary_point_sweep.json")
        corpus(Path(argv[0]) / "research/oracles")
    except (OSError, ValueError) as error:
        print(f"check_sweep: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
