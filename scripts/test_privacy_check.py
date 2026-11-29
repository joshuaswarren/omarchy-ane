#!/usr/bin/env python3
"""Self-test for scripts/privacy_check.py — pattern compile + scan.

compile_patterns() generic set, .private-patterns loading (comments,
blanks, env name override), and scan() hit recording for every
generic class plus a site pattern. Host-run (stdlib only).
"""
import importlib.util
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "privacy_check", REPO / "scripts/privacy_check.py")
pc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pc)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    # generic patterns cover each class
    rxs = pc.compile_patterns(str(REPO))
    check("generic nonempty", len(rxs) >= len(pc.GENERIC_PATTERNS))

    def hits_for(content):
        hits = []
        pc.scan(content, "lbl", rxs, hits)
        return hits

    check("home path blocked", hits_for(b"see /home/joshuawarren/x"))
    check("users path blocked", hits_for(b"/Users/josh/x"))
    check("10.x blocked", hits_for(b"host 10.0.3.4 up"))
    check("192.168 blocked", hits_for(b"lan 192.168.2.240"))
    check("172.16 blocked", hits_for(b"net 172.16.5.5"))
    check("100.64 blocked", hits_for(b"ts 100.64.1.2"))
    check("172.32 free", not hits_for(b"net 172.32.5.5"))
    check("8.8 free", not hits_for(b"dns 8.8.8.8"))
    check("clean free", not hits_for(b"plain neutral text\n"))

    # .private-patterns file loading
    with tempfile.TemporaryDirectory() as tmp:
        site = Path(tmp) / ".private-patterns"
        site.write_bytes(b"# comment\n\n   \nmylabhost-[0-9]+\n")
        rxs2 = pc.compile_patterns(tmp)
        check("site pattern loaded", len(rxs2) > len(rxs))
        hits = []
        pc.scan(b"host mylabhost-42", "lbl", rxs2, hits)
        check("site pattern blocks", hits == ["lbl"])

        # env override picks a different filename
        os.environ["PRIVACY_PATTERNS_NAME"] = ".alt-patterns"
        try:
            alt = Path(tmp) / ".alt-patterns"
            alt.write_bytes(b"althost\n")
            rxs3 = pc.compile_patterns(tmp)
            hits = []
            pc.scan(b"althost mylabhost-9", "lbl", rxs3, hits)
            check("env override", hits == ["lbl"])  # alt blocks, site not loaded
        finally:
            os.environ.pop("PRIVACY_PATTERNS_NAME")

    # scan appends one hit per matching pattern (deduped counts
    # inside a single pattern's findall)
    hits = []
    pc.scan(b"10.0.0.1 10.0.0.2 10.0.0.3", "lbl", rxs, hits)
    check("one hit per pattern", hits == ["lbl"])
    hits = []
    pc.scan(b"10.0.0.1 192.168.1.1", "lbl", rxs, hits)
    check("hit per matched pattern", hits == ["lbl", "lbl"])

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
