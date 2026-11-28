#!/usr/bin/env python3
"""Self-test for tools/gen_coverage_table.py — README table generator.

table() row-per-datafile consistency against the real data/ane-soc/
and packaging/dt/ trees, --write then --check round-trip on the
worktree README block, and the missing-block refusal. Host-run.
"""
import importlib.util
import io
import contextlib
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "gct", REPO / "tools/gen_coverage_table.py")
gct = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gct)


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    out = gct.table()
    lines = out.strip().splitlines()
    check("header", lines[0].startswith("| SoC |") and "---" in lines[1])

    rows = lines[2:]
    soc_files = sorted((REPO / "data/ane-soc").glob("*.json"))
    check("row count", len(rows) == len(soc_files))

    for row, path in zip(rows, soc_files):
        cells = [c.strip() for c in row.strip("|").split("|")]
        doc = json.loads(path.read_text())
        soc = doc["soc"]
        check(f"{soc} name", cells[0] == soc.upper())
        gen = doc["generation"].get("v") or "unknown"
        check(f"{soc} gen", cells[1] == gen)
        check(f"{soc} boards", cells[2] == str(len(doc["boards"])))
        want = "yes" if (REPO / f"packaging/dt/{soc}-ane-dataonly.dts").is_file() else "no"
        check(f"{soc} overlay", cells[3] == want)

    # no args -> prints table, rc 0
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = gct.main([])
    check("default rc", rc == 0)
    check("default out", buf.getvalue() == out)

    # --write then --check must agree on this worktree's README
    readme = (REPO / "README.md").read_text()
    try:
        rc = gct.main(["--write"])
        check("write rc", rc == 0)
        check("block written", gct.BEGIN in (REPO / "README.md").read_text())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = gct.main(["--check"])
        check("check after write", rc == 0 and "ok" in buf.getvalue())
    finally:
        (REPO / "README.md").write_text(readme)

    # stale table -> check refuses
    try:
        text = (REPO / "README.md").read_text()
        head, begin, rest = text.partition(f"{gct.BEGIN}\n")
        before, _, tail = rest.partition(gct.END)
        block_lines = before.splitlines()
        block_lines[1] = "| T9999 | stale | 0 | no |"
        stale = head + gct.BEGIN + "\n" + "\n".join(
            block_lines) + gct.END + tail
        (REPO / "README.md").write_text(stale)
        buf = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            rc = gct.main(["--check"])
        check("stale refused", rc == 1 and "stale" in err.getvalue())
    finally:
        (REPO / "README.md").write_text(readme)

    # README without the block -> rc 1
    try:
        (REPO / "README.md").write_text("# nothing\n")
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            rc = gct.main(["--check"])
        check("no block refused", rc == 1 and "no" in buf.getvalue())
    finally:
        (REPO / "README.md").write_text(readme)

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
