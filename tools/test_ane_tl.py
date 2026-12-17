#!/usr/bin/env python3
"""Host unit test for tools/ane_tl.py's ring parsing and percentile split.

Feeds a synthetic timeline ring (the ane_timeline debugfs format:
seq submit_ns start_ns end_ns tasks rc tmst, newest first) through
ane_tl.read_ring()'s row contract by writing a temp file and monkey-
patching the glob + subprocess layer, then checks:
  - newest-first input is reordered to submit order before splitting
  - device busy = end - start, driver turnaround = next submit - end
  - the --last N tail selection keeps the newest rows
  - a header-only ring exits cleanly

CPU-only; no device, no libane, no root.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ane_tl

HEADER = "# ane_timeline: seq submit_ns start_ns end_ns tasks rc tmst\n"


def ring_to_text(rows):
    """Renders newest-first like the driver's show function."""
    lines = [HEADER]
    for submit, start, end in sorted(rows, reverse=True):
        lines.append(f"0 {submit} {start} {end} 2 0 0\n")
    return "".join(lines)


def with_ring(rows, tail):
    text = ring_to_text(rows)
    with tempfile.NamedTemporaryFile("w", suffix=".timeline") as f:
        f.write(text)
        f.flush()
        orig_glob = ane_tl.glob.glob
        orig_run = ane_tl.subprocess.run
        ane_tl.glob.glob = lambda pattern: [f.name]
        ane_tl.subprocess.run = lambda *a, **k: orig_run(
            ["cat", f.name], capture_output=True, text=True, check=True)
        try:
            return ane_tl.read_ring()[-tail:]
        finally:
            ane_tl.glob.glob = orig_glob
            ane_tl.subprocess.run = orig_run


def main():
    # submit < start on every row: the submit/start field swap the
    # reviewers caught is invisible when submit == start
    rows = [
        (1000, 1400, 3000),   # busy 1600, turnaround 4000-3000 = 1000
        (4000, 4500, 6000),   # busy 1500, turnaround 8000-6000 = 2000
        (8000, 8300, 10500),  # busy 2200, turnaround 12000-10500 = 1500
        (12000, 12500, 15000),
    ]
    got = with_ring(rows, 10)
    assert [r[0] for r in got] == [1000, 4000, 8000, 12000], "submit order"
    execs = sorted(e - s for _, s, e in got)
    assert execs == [1500, 1600, 2200, 2500], execs
    gaps = sorted(got[i + 1][0] - got[i][2] for i in range(len(got) - 1))
    assert gaps == [1000, 1500, 2000], gaps

    tail = with_ring(rows, 2)
    assert [r[0] for r in tail] == [8000, 12000], "--last keeps newest"

    empty = with_ring([], 10)
    assert empty == [], "header-only ring yields no rows"

    print("ane_tl: 3 checks pass")
    return 0


if __name__ == "__main__":
    sys.exit(main())
