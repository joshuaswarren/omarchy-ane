"""The sweep script must finish a clean row and stop at once on an unrecoverable engine.

The bench, sudo and dmesg here are stand-ins, so no device is touched.
"""

import os
import pathlib
import subprocess

REPO = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = REPO / "receipts" / "2026-12-21-m6-dual-ane-mix-sweep" / "scripts" / "ane-mix-sweep.sh"

FAKE_BENCH = """#!/usr/bin/env python3
import sys
n = int(sys.argv[sys.argv.index("--n") + 1])
print("dual med: %dus vs single %dus ratio=%.3f" % (100 * n, 300 * n, 1 / 3))
"""

# A refusal before timing: no result line, so the row's dual median is NA.
FAKE_BENCH_REFUSES_B = """#!/usr/bin/env python3
import sys
spec = sys.argv[sys.argv.index("--spec") + 1]
n = int(sys.argv[sys.argv.index("--n") + 1])
if "specB" in spec:
    sys.exit(1)
print("dual med: %dus vs single %dus ratio=%.3f" % (100 * n, 300 * n, 1 / 3))
"""

SUDO = """#!/bin/bash
[ "${1:-}" = "-n" ] && shift
exec "$@"
"""

# Each call appends one line and prints the whole log, so the script's "tail -n +N" delta holds the
# line this call added. The script reads dmesg twice per invocation (before and after the bench), so
# an even SMOKE_WEDGE_AT puts the wedge line in an invocation's delta.
DMESG = """#!/bin/bash
LOG="$SMOKE_DMESG"
n=$(wc -l < "$LOG" 2>/dev/null || echo 0)
n=$((n + 1))
if [ "$n" = "$SMOKE_WEDGE_AT" ]; then
  echo "ane_h18 419600000.ane: ane_h18 cmd 0x203: no answer within 5000ms" >> "$LOG"
else
  echo "smoke line $n" >> "$LOG"
fi
cat "$LOG"
"""

ENTRIES = ["A:specA.json:4", "B:specB.json:4", "C:specC.json:4", "D:specD.json:4",
           "AB:specAB.json:8", "CD:specCD.json:8", "FULL:spec32.json:16"]


def run(tmp_path, bench=FAKE_BENCH, wedge_at="0", reps="2"):
    root = tmp_path / "root"
    (root / "tools").mkdir(parents=True)
    (root / "tools" / "ane_wavefront_bench.py").write_text(bench)
    shim = tmp_path / "shim"
    shim.mkdir()
    for name, body in (("sudo", SUDO), ("dmesg", DMESG)):
        path = shim / name
        path.write_text(body)
        path.chmod(0o755)
    out = tmp_path / "out"
    env = dict(os.environ)
    env["PATH"] = "%s:%s" % (shim, env["PATH"])
    env["REPS"] = reps
    env["OUTDIR"] = str(out)
    env["SMOKE_DMESG"] = str(tmp_path / "dmesg.txt")
    env["SMOKE_WEDGE_AT"] = wedge_at
    proc = subprocess.run(["bash", str(SCRIPT), str(root)] + ENTRIES,
                          capture_output=True, text=True, timeout=120, env=env, check=False)
    rows = (out / "summary.tsv").read_text().splitlines()[1:]
    return proc.returncode, rows, proc.stdout


def test_a_clean_sweep_runs_every_entry_in_both_reps(tmp_path):
    code, rows, _ = run(tmp_path)
    assert code == 0
    assert len(rows) == 14
    assert all(row.endswith("\t0\t0\t0\t0") for row in rows)


def test_a_wedged_engine_stops_the_sweep(tmp_path):
    code, rows, out = run(tmp_path, wedge_at="6")
    assert code != 0
    assert len(rows) == 3
    assert rows[-1].split("\t")[2] == "C"
    assert rows[-1].split("\t")[-1] == "1"
    assert "STOP at rep=1 pos=3 label=C" in out


def test_a_transient_refusal_does_not_stop_the_sweep(tmp_path):
    code, rows, out = run(tmp_path, bench=FAKE_BENCH_REFUSES_B, reps="1")
    assert code != 0
    assert len(rows) == 7
    assert [row.split("\t")[2] for row in rows] == ["A", "B", "C", "D", "AB", "CD", "FULL"]
    assert rows[1].split("\t")[4] == "NA"
    assert rows[1].split("\t")[9] == "1"
    assert rows[1].split("\t")[-1] == "0"
    assert "STOP" not in out
