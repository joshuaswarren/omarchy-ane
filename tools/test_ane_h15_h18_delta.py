#!/usr/bin/env python3
"""docs/ane-constants-h15-h18.md against the source it describes (Q-88).

Every [ANE_H15_*] or [ANE_H18_*] reference in the doc must name exactly one
#define in the named tree (no `*` patterns, no `A/B` pairs). A numeric
define written right after its own value (`` `0x80` [ANE_H18_PSD_STATUS] ``)
must equal that value; a reference with no value of its own must equal one
of the numeric backtick tokens in its cell. Non-numeric defines (GENMASK,
SZ_1M, BIT(n)) only need to exist. The doc is public text, so it must
carry no em or en dash.
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOC = ROOT / "docs/ane-constants-h15-h18.md"
DEF = re.compile(r"^#define\s+(\w+)\s+([^/\n]+)", re.MULTILINE)


def load():
    out = {}
    for tag, d in (("ANE_H15", "ane/h15"), ("ANE_H18", "ane/h18")):
        for p in sorted((ROOT / d).glob("*.[ch]")):
            for name, val in DEF.findall(p.read_text()):
                out[name] = val
    return out


def num(tok):
    tok = tok.strip()
    m = re.fullmatch(r"(0x[0-9a-fA-F]+|\d+)[uUlL]*", tok)
    if m:
        return int(m.group(1), 0)
    m = re.fullmatch(r"(?:\()?1[uUlL]*\s*<<\s*(\d+)(?:\))?", tok)
    if m:
        return 1 << int(m.group(1))
    return None


def main():
    defs = load()
    text = DOC.read_text()
    errs = []
    for ln, line in enumerate(text.splitlines(), 1):
        if "\u2013" in line or "\u2014" in line:
            errs.append(f"L{ln}: em or en dash in public text")
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        for cell in cells:
            for bad in re.findall(r"\[(ANE_H1[58]_[^\]]*)\]", cell):
                if not re.fullmatch(r"ANE_H1[58]_\w+", bad):
                    errs.append(f"L{ln}: [{bad}] must name exactly one define")
            refs = re.findall(r"(?:`([^`]+)`\s*)?\[(ANE_H1[58]_\w+)\]", cell)
            if not refs:
                continue
            ticks = {num(t) for t in re.findall(r"`([^`]+)`", cell)}
            ticks.discard(None)
            for own, ref in refs:
                val = defs.get(ref)
                if val is None:
                    errs.append(f"L{ln}: {ref} is not a #define anywhere")
                    continue
                dnum = num(val)
                if dnum is None:
                    continue
                if own and num(own) is not None:
                    if num(own) != dnum:
                        errs.append(f"L{ln}: {ref} is {val} but its value in the cell is {own}")
                elif ticks and dnum not in ticks:
                    errs.append(f"L{ln}: {ref} is {val} but cell says none of {ticks}")
    for e in errs:
        print("FAIL", e)
    print(f"{len(errs)} failures")
    sys.exit(1 if errs else 0)


if __name__ == "__main__":
    main()
