#!/usr/bin/env python3
"""tools/ane_td_ne.py against the reference compiler's task descriptors, as mil-hwx-compiler decoded them.

usage: crosscheck_oracles.py MIL_HWX_CHECKOUT [REPO_ROOT]

mil-hwx-compiler keeps one JSON per program the reference compiler built (research/oracles/<target>/**):
for every task descriptor, its header words, its register records and the value at every address. This
script turns each program back into a task stream (header words, then each record's header and values,
tasks placed the way the target's stream places them), gives the stream to ane_td_ne's splitter and
decoder, and compares every register address and value with the JSON. The addresses a record header
names are taken from mil-hwx-compiler's own decoder (research/h13_td.py), so the two decoders are
compared on every record of the corpus.

It then reads every program under fixtures/ (h13-anec, h14-anec, h15-hwx) with ane_td_ne and gives the
bytes of each task descriptor to mil-hwx-compiler's decode_task: the NE words must be the same.

Prints one line per target, one per fixture and a total. Exit status 1 when anything differs.
"""
import importlib.util
import json
import pathlib
import struct
import sys


def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def task_words(task, target, reference):
    """The words of one task descriptor: its header, then every record header with its values."""
    header = [int(word, 16) for word in task["header_words"]]
    values = {int(address, 16): int(value, 16)
              for block in task["blocks"].values() for address, value in block["words"].items()}
    words = list(header)
    for record in task["records"]:
        record_header = int(record["header"], 16)
        probe = tuple(header) + (record_header,) + (0,) * record["count"]
        decoded = (reference._h13_records(probe) if target == "h13" else reference._packed_records(probe, target))
        addresses = decoded[0]["addresses"]
        assert len(decoded) == 1 and len(addresses) == record["count"] and addresses[0] == int(record["address"], 16)
        words += [record_header] + [values[address] for address in addresses]
    return words


def stream_of(tasks, target):
    """(stream bytes, words of the first task): H13 tasks at the offsets their word 7 gives, the
    others on 16-byte boundaries behind the 16-byte zero frame an ANEC stream starts with."""
    if target == "h13":
        stream, offset = bytearray(), 0
        for words in tasks:
            stream += bytes(offset - len(stream))
            stream += struct.pack(f"<{len(words)}I", *words)
            offset = words[7]
        return bytes(stream), len(tasks[0])
    stream = bytearray(16)
    for words in tasks:
        stream += struct.pack(f"<{len(words)}I", *words)
        stream += bytes(-len(stream) % 16)
    return bytes(stream), None


def main(argv):
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    checkout = pathlib.Path(argv[1])
    root = pathlib.Path(argv[2]) if len(argv) > 2 else pathlib.Path(__file__).resolve().parents[2]
    tool = module(root / "tools" / "ane_td_ne.py", "ane_td_ne")
    reference = module(checkout / "research" / "h13_td.py", "h13_td")
    bad = total_tasks = 0
    for target in tool.TARGETS:
        files = programs = tasks_seen = addresses_seen = ne_tasks = unknown = differing = 0
        for path in sorted((checkout / "research" / "oracles" / target).rglob("*.json")):
            files += 1
            doc = json.loads(path.read_text())
            if not doc.get("task_descriptors"):
                continue
            programs += 1
            tasks = [task_words(task, target, reference) for task in doc["task_descriptors"]]
            stream, first_words = stream_of(tasks, target)
            try:
                split = tool.split_tasks(stream, target, first_words, len(tasks))
                rows = tool.ne_table(split, target)
            except ValueError as error:
                differing += 1
                print(f"{target} {path.name}: {error}")
                continue
            base = tool.ne_base(target)
            for task, words, row in zip(doc["task_descriptors"], split, rows):
                expected = {int(address, 16): int(value, 16)
                            for block in task["blocks"].values() for address, value in block["words"].items()}
                got = dict(tool.register_writes(words, target))
                named = {name: expected[base + 4 * slot] for slot, name in enumerate(tool.NE_WORDS)
                         if base + 4 * slot in expected}
                if got != expected or row["written"] != named or len(split) != len(tasks):
                    differing += 1
                    print(f"{target} {path.name} task {row['index']}: differs")
                tasks_seen += 1
                addresses_seen += len(expected)
                ne_tasks += bool(named)
                unknown += len(row["unknown"])
        print(f"{target}: {files} files, {programs} with task descriptors, {tasks_seen} task descriptors, "
              f"{addresses_seen} register values, {ne_tasks} writing an NE word, "
              f"{unknown} addresses outside the block table, {differing} differing")
        bad += differing
        total_tasks += tasks_seen
    print(f"total: {total_tasks} task descriptors, {bad} differing")
    fixtures = sorted((root / "fixtures").glob("h1?-anec/*/program-0.anec")) + sorted((root / "fixtures").glob("h1?-hwx/*/model.hwx"))
    for path in fixtures:
        target = path.parts[-3][:3]
        stream, first_words, count = tool.read_stream(path.read_bytes(), str(path))
        split = tool.split_tasks(stream, target, first_words, count)
        rows = tool.ne_table(split, target)
        base, same = tool.ne_base(target), True
        for words, row in zip(split, rows):
            decoded = reference.decode_task(struct.pack(f"<{len(words)}I", *words), target)
            theirs = {int(address, 16): int(value, 16) for block in decoded["blocks"].values()
                      if block["name"] == "ne" for address, value in block["words"].items()}
            named = {name: theirs[base + 4 * slot] for slot, name in enumerate(tool.NE_WORDS) if base + 4 * slot in theirs}
            unknown = sum(block["name"].startswith("unknown") for block in decoded["blocks"].values())
            same = same and named == row["written"] and not unknown and not row["unknown"]
        bad += not same
        print(f"{path.relative_to(root)}: {len(split)} task descriptors, "
              f"{sum(bool(row['written']) for row in rows)} writing an NE word, {'same' if same else 'DIFFERS'}")
    print(f"fixtures: {len(fixtures)} programs, {bad} differing in all")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
