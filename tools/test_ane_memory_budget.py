#!/usr/bin/env python3
"""tools/ane_memory_budget.py: the receipt names no host and carries the BO ladder it ran."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

TOOL = Path(__file__).resolve().parent / "ane_memory_budget.py"
FAKE_PROBE = """#!/bin/sh
echo "args: $*"
echo "sysfs: $ANE_BO_PROBE_SYSFS"
echo "r0 4095 MiB (iova class 4096 MiB) ok"
echo "r0 4096 MiB (iova class 4096 MiB) fail (No space left on device)"
echo "r0 largest=4095 MiB"
exit 0
"""


def run(*args, cwd):
    return subprocess.run([sys.executable, str(TOOL), *args], cwd=cwd,
                          capture_output=True, text=True, check=False)


def main():
    with tempfile.TemporaryDirectory() as d:
        r = run(cwd=d)
        assert r.returncode == 2 and "--label" in r.stderr, (r.returncode, r.stderr)

        probe = Path(d) / "probe"
        probe.write_text(FAKE_PROBE)
        probe.chmod(0o755)
        r = run("--label", "m1max-16inch", "--bo-probe", str(probe), "--sizes", "4095,4096", cwd=d)
        assert r.returncode == 0, r.stderr
        out = Path(d) / "ane-budget-m1max-16inch.json"
        text = out.read_text()
        budget = json.loads(text)
        assert budget["label"] == "m1max-16inch"
        assert "host" not in budget
        assert os.uname().nodename not in text
        if "tool" in budget["selfcheck"]:
            assert not Path(budget["selfcheck"]["tool"]).is_absolute(), budget["selfcheck"]
        ladder = budget["bo_ladder"]
        assert not Path(ladder["command"][0]).is_absolute(), ladder["command"]
        assert ladder["command"][-2:] == ["--sizes", "4095,4096"], ladder["command"]
        assert ladder["returncode"] == 0
        assert "r0 4096 MiB (iova class 4096 MiB) fail (No space left on device)" in ladder["stdout"]
        assert ladder["stdout"][1].startswith("sysfs: /sys/module/")
        assert isinstance(ladder["mem_available_kb_before"], int)
    print("test_ane_memory_budget: OK")


if __name__ == "__main__":
    main()
