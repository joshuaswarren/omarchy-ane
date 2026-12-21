#!/usr/bin/env python3
"""Build four 8-program subsets of a 32-program bench spec for a batched Dual-ANE A/B.

usage: mk-batch-specs.py SRC_SPEC.json OUTDIR

The bench gives engine 0 the first n programs of a spec and engine 1 the next n, and refuses a
spec with fewer than 2n programs. So a four-batch arm at n=4 needs four specs of 8 programs each.
Subsets are interleaved so that every batch keeps the one-batch arm's program-to-engine mapping:
engine 0 receives programs 0-15 across the four batches and engine 1 receives 16-31.
"""
import json
import sys


def main(argv):
    if len(argv) != 3:
        print("usage: mk-batch-specs.py SRC_SPEC.json OUTDIR", file=sys.stderr)
        return 2
    src, outdir = argv[1], argv[2]
    with open(src) as fh:
        programs = json.load(fh)["programs"]
    if len(programs) != 32:
        print("expected 32 programs, got %d" % len(programs), file=sys.stderr)
        return 2
    groups = {}
    for k, tag in enumerate("ABCD"):
        groups["spec%s.json" % tag] = programs[4 * k:4 * k + 4] + programs[16 + 4 * k:20 + 4 * k]
    covered = []
    for name, group in groups.items():
        if len(group) != 8:
            print("%s has %d programs, expected 8" % (name, len(group)), file=sys.stderr)
            return 2
        with open("%s/%s" % (outdir, name), "w") as fh:
            json.dump({"programs": group}, fh, indent=2)
            fh.write("\n")
        covered.extend(p["file"] for p in group)
        print("%s %d" % (name, len(group)))
    expected = [p["file"] for p in programs]
    if sorted(covered) != sorted(expected):
        print("the four subsets do not cover the 32 programs exactly once", file=sys.stderr)
        return 2
    for name, group in groups.items():
        eng0 = [p["file"] for p in group[:4]]
        eng1 = [p["file"] for p in group[4:]]
        if any(int(f.rsplit("-", 1)[1].split(".")[0]) >= 16 for f in eng0):
            print("%s puts a program from 16-31 on engine 0" % name, file=sys.stderr)
            return 2
        if any(int(f.rsplit("-", 1)[1].split(".")[0]) < 16 for f in eng1):
            print("%s puts a program from 0-15 on engine 1" % name, file=sys.stderr)
            return 2
    print("ok: 4 subsets, 8 programs each, 32 covered once, engine mapping preserved")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
