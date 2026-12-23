#!/usr/bin/env python3
"""Build program subsets of a 32-program bench spec for a mix-controlled batch-size sweep.

usage: mk-mix-specs.py SRC_SPEC.json OUTDIR

The bench gives engine 0 the first n programs of a spec and engine 1 the next n, and refuses a spec
with fewer than 2n programs. Comparing batch sizes therefore needs specs that hold the program mix
and the program-to-engine mapping constant. Each level here covers all 32 programs exactly once and
keeps the source mapping (programs 0-15 on engine 0, 16-31 on engine 1):

  n=4   specA.json .. specD.json    4 specs of  8 programs
  n=8   specAB.json, specCD.json    2 specs of 16 programs
  n=16  the source spec, unchanged   1 spec  of 32 programs

So a level's dual medians summed over its specs estimate the same 16 calls per engine.
"""
import json
import sys

N4 = ["specA.json", "specB.json", "specC.json", "specD.json"]
N8 = ["specAB.json", "specCD.json"]


def number(entry):
    return int(entry["file"].rsplit("-", 1)[1].split(".")[0])


def subsets(programs):
    """Return {name: [program, ...]} for the n=4 and n=8 levels."""
    if len(programs) != 32:
        raise ValueError("expected 32 programs, got %d" % len(programs))
    eng0, eng1 = programs[:16], programs[16:]
    out = {}
    for k, tag in enumerate("ABCD"):
        out["spec%s.json" % tag] = eng0[4 * k:4 * k + 4] + eng1[4 * k:4 * k + 4]
    for k, tag in enumerate(("AB", "CD")):
        out["spec%s.json" % tag] = eng0[8 * k:8 * k + 8] + eng1[8 * k:8 * k + 8]
    return out


def check(programs, groups):
    """Raise ValueError unless each level covers the source once and keeps the mapping."""
    files = sorted(p["file"] for p in programs)
    for level, names, size in (("n=4", N4, 8), ("n=8", N8, 16)):
        covered = []
        for name in names:
            group = groups[name]
            half = len(group) // 2
            if len(group) != size or half * 2 != len(group):
                raise ValueError("%s has %d programs, expected %d" % (name, len(group), size))
            if any(number(p) >= 16 for p in group[:half]):
                raise ValueError("%s puts a 16-31 program on engine 0" % name)
            if any(number(p) < 16 for p in group[half:]):
                raise ValueError("%s puts a 0-15 program on engine 1" % name)
            covered.extend(p["file"] for p in group)
        if sorted(covered) != files:
            raise ValueError("the %s level does not cover the 32 programs exactly once" % level)


def main(argv):
    if len(argv) != 3:
        print("usage: mk-mix-specs.py SRC_SPEC.json OUTDIR", file=sys.stderr)
        return 2
    src, outdir = argv[1], argv[2]
    with open(src) as fh:
        programs = json.load(fh)["programs"]
    try:
        groups = subsets(programs)
        check(programs, groups)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    for name in N4 + N8:
        with open("%s/%s" % (outdir, name), "w") as fh:
            json.dump({"programs": groups[name]}, fh, indent=2)
            fh.write("\n")
        print("%s %d" % (name, len(groups[name])))
    print("ok: 4 specs of 8 and 2 specs of 16, 32 covered once per level, engine mapping preserved")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
