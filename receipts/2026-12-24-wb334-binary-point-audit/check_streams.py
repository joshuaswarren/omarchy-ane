#!/usr/bin/env python3
"""The binary point of random task streams, by mil-hwx-compiler's C++ and by tools/ane_td_ne.py.

    check_streams.py MIL_HWX_CHECKOUT      (joshuaswarren/mil-hwx-compiler at 5c852be or later; needs g++)

check_sweep.py compares the two on words the reference compiler wrote. This makes descriptors it never wrote: KernelCfg
or MacCfg left out, either order, every form of register record, an extra header word, fields outside 4 to 31. The C++
is built from lib/HWX/BinaryPoint.cpp with tests/binary_point_driver.cpp. Opens no device.
"""
import random
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import ane_td_ne as ne

FIELD = 0x3F << 8


def later_task(target, rng):
    """One H14 to H18 task descriptor as words, and the (KernelCfg, MacCfg) it writes."""
    base = ne.ne_base(target) // 4
    words = [0] * ne.HEADER_WORDS[target]
    if rng.random() < 0.3:  # both low bits of the last header word announce one more
        words[-1] = 3
        words.append(rng.getrandbits(32))
    kernel = rng.choice([None, rng.getrandbits(32), rng.getrandbits(30) << 2 | 2, rng.getrandbits(30) << 2 | 2])
    mac = rng.choice([None, 0x00100000, rng.getrandbits(32), rng.getrandbits(32) & ~FIELD, 0x00103C00, 0x00101C00])
    form = rng.choice(["run", "mask", "single"])
    if form == "run" and None not in (kernel, mac):
        words += [base | 1 << 15, kernel, mac]
    elif form == "mask" and None not in (kernel, mac):
        words += [0x80000000 | base | 1 << 15, kernel, mac]
    elif form == "mask" and kernel is None and mac is not None:
        words += [0x80000000 | (base + 1), mac]
    else:
        for slot, value in rng.sample([(0, kernel), (1, mac)], 2):
            if value is not None:
                words += [base + slot, value]
    if rng.random() < 0.4:
        words += [(base + 2) | 2 << 15, 1, 2, 3]  # the three NE words after MacCfg
    words[0] = len(words) << 16
    return words, (kernel, mac)


def later_stream(target, rng):
    blob, written = b"", []
    for _ in range(rng.randint(1, 5)):
        words, pair = later_task(target, rng)
        blob += struct.pack(f"<{len(words)}I", *words)
        blob += b"\0" * (-len(blob) % 16 + 16 * (rng.random() < 0.2))
        written.append(pair)
    return blob, written, 0


def h13_stream(rng):
    base, tasks, written = ne.ne_base("h13"), [], []
    for _ in range(rng.randint(1, 4)):
        kernel = rng.choice([rng.getrandbits(32), rng.getrandbits(30) << 2 | 2])
        mac = rng.choice([0x00100000, rng.getrandbits(32), 0x00101C00, rng.getrandbits(32) & ~FIELD])
        tasks.append([0] * 10 + [base | 4 << 26, kernel, mac, 1, 2, 3])
        written.append((kernel, mac))
    blob, offsets = bytearray(), []
    for words in tasks:
        offsets.append(len(blob))
        blob += struct.pack(f"<{len(words)}I", *words)
        blob += b"\0" * (-len(blob) % 16)
    for index in range(len(tasks) - 1):  # word 7: where the next task is; word 1: its size less one
        struct.pack_into("<I", blob, offsets[index] + 28, offsets[index + 1])
        struct.pack_into("<I", blob, offsets[index] + 4, (len(tasks[index + 1]) - 1) << 16)
    return bytes(blob), written, len(tasks[0])


def main(checkout, streams=4000):
    rng, asks, wants, shown, left_out, no_setting = random.Random(3341), [], [], [0, 0], [0, 0], 0
    for target in ne.TARGETS:
        for _ in range(streams):
            blob, written, first_words = h13_stream(rng) if target == "h13" else later_stream(target, rng)
            rows = ne.ne_table(ne.split_tasks(blob, target, first_words or None, len(written)), target)
            assert [(row["written"].get("KernelCfg"), row["written"].get("MacCfg")) for row in rows] == written
            points = [ne.descriptor_binary_point(row["written"], target) for row in rows]
            for point, (kernel, mac) in zip(points, written):
                shown[point is None] += 1
                left_out[0] += kernel is None
                left_out[1] += mac is None
                no_setting += point is not None and not 4 <= point <= 31
            wants.append(" ".join("-" if point is None else str(point) for point in points))
            asks.append(f"get {target[1:]} {len(written)} {first_words * 4} {blob.hex()}")
    with tempfile.TemporaryDirectory() as scratch:
        driver = str(Path(scratch) / "driver")
        subprocess.run(["g++", "-std=c++20", "-O1", f"-I{checkout / 'lib/HWX'}", str(checkout / "lib/HWX/BinaryPoint.cpp"),
                        str(checkout / "tests/binary_point_driver.cpp"), "-o", driver], check=True)
        got = subprocess.run([driver], input="\n".join(asks) + "\n", capture_output=True, text=True, check=True).stdout.splitlines()
    differing = [(ask[:24], want, line) for ask, want, line in zip(asks, wants, got, strict=True) if want != line]
    print(f"{len(asks)} random streams, {sum(shown)} task descriptors: {shown[0]} with a binary point, {shown[1]} without")
    print(f"KernelCfg left out: {left_out[0]}; MacCfg left out: {left_out[1]}; a reading outside 4 to 31: {no_setting}")
    print(f"streams where the C++ and ane_td_ne.py differ: {len(differing)}")
    for row in differing[:10]:
        print("  ", *row)
    return int(bool(differing))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    raise SystemExit(main(Path(sys.argv[1])))
