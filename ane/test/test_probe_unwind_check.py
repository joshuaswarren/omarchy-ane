#!/usr/bin/env python3
"""Self-test for ane/test/probe_unwind_check.py — subprocess, cwd-fixture.

The checker reads ane/src/ane_drv.c relative to its cwd. The good case
runs against the real driver in this worktree; mutants copy that file
into a private temp root and break one rule each, which the checker
must refuse.
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CHECKER = REPO / "ane/test/probe_unwind_check.py"
DRV = REPO / "ane/src/ane_drv.c"


def run(cwd):
    return subprocess.run(
        [sys.executable, str(CHECKER)], cwd=cwd,
        capture_output=True, text=True)


def main():
    fails = []

    # real driver unwinds correctly
    r = run(REPO)
    if r.returncode != 0 or "all checks passed" not in r.stdout:
        fails.append(f"real ane_drv.c: rc={r.returncode} out={r.stdout!r}")

    src = DRV.read_text()

    def mutant(name, old, new, expect):
        if old not in src:
            fails.append(f"{name}: fixture anchor {old!r} not in ane_drv.c")
            return
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ane/src").mkdir(parents=True)
            (root / "ane/src/ane_drv.c").write_text(src.replace(old, new, 1))
            rr = run(root)
            if rr.returncode == 0 or expect not in rr.stdout:
                fails.append(
                    f"{name}: rc={rr.returncode} out={rr.stdout!r}")

    # a goto after ane_dvfs_init must not target detach_boost
    mutant(
        "late-goto-to-boost",
        "\t\tgoto detach_dvfs;",
        "\t\tgoto detach_boost;",
        "is after ane_dvfs_init")

    # tail labels must end unregister -> disable_pm -> detach_dvfs -> detach_boost
    mutant(
        "tail-order",
        "detach_dvfs:\n",
        "detach_zdvfs:\n",
        "tail label order")

    # ane_dvfs_init's own failure must go to detach_boost (line init+2)
    mutant(
        "dvfs-fail-target",
        "err = ane_dvfs_init(ane);\n\tif (err < 0)\n\t\tgoto detach_boost;",
        "err = ane_dvfs_init(ane);\n\tif (err < 0)\n\t\tgoto disable_pm;",
        "must go to detach_boost")

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
