#!/usr/bin/env python3
"""Self-test for ane/h15/sim/mutate_overlay.py — regression gate
for the mutation harness itself.

Runs the harness end-to-end: every mutant anchor must still match
the C source exactly once, the unmutated sim must pass, and every
mutation must be caught (or fail to compile). Host-run, needs cc.
"""
import shutil
import subprocess
import sys
from pathlib import Path

HARNESS = Path(__file__).resolve().parent / "mutate_overlay.py"


def main():
    if shutil.which("cc") is None:
        print("no cc on this host; skipped")
        return 0
    r = subprocess.run([sys.executable, str(HARNESS)],
                       capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or "MUTATION: all caught" not in r.stdout:
        sys.stderr.write(r.stdout[-2000:] + r.stderr[-2000:])
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
