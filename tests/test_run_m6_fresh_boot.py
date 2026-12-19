# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""run-fresh-boot.sh: three dual-engine profiles on one boot, with the module identity and the kernel log recorded around them.

The script is driven with fake sysfs files, a fake profile tool and a fake klog tool, so every outcome the hardware can give is
reachable: a clean run, a profile that fails, a kernel log with a failure line, and a loaded module that is not the one the row pinned.
"""
import os
import pathlib
import subprocess

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "receipts/2026-12-18-m6-dual-ane-first-call-stall-fresh-boot/scripts/run-fresh-boot.sh"
BUILD_ID = "179644ff1bdc2629b2743605cc48fdd60ed7ee8b"

FAKE_PROFILE = """#!/usr/bin/env python3
import json, os, sys
a = sys.argv
out = a[a.index("--out") + 1]
if not os.path.exists(os.environ["MARK_FILE"]):
    print("profile ran before the kernel log was marked"); sys.exit(2)
n = int(open(os.environ["COUNT_FILE"]).read() or 0) + 1
open(os.environ["COUNT_FILE"], "w").write(str(n))
if os.environ.get("FAIL_RUN") == str(n):
    print("digest mismatch"); sys.exit(1)
json.dump({"run": n, "args": a[1:]}, open(out, "w"))
print("profile ok", n)
"""

FAKE_KLOG = """#!/usr/bin/env python3
import os, sys
cmd = sys.argv[1]
if cmd == "mark":
    n = int(open(os.environ["MARK_FILE"]).read() or 0) + 1 if os.path.exists(os.environ["MARK_FILE"]) else 1
    open(os.environ["MARK_FILE"], "w").write(str(n))
    print(f"TOKEN-{n}")
elif cmd == "delta":
    print("ane_h18 ordinary line")
elif cmd == "bad":
    # a failure line belongs to the window that opened at the first mark
    if os.environ.get("KLOG_BAD") and sys.argv[2] == "TOKEN-1":
        print("ane_h18 resident call timed out"); sys.exit(1)
"""


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "out"
    root.mkdir()
    (tmp_path / "profile.py").write_text(FAKE_PROFILE)
    (tmp_path / "klog.py").write_text(FAKE_KLOG)
    (tmp_path / "spec.json").write_text("{}")
    notes = tmp_path / "notes"
    notes.write_bytes(bytes.fromhex("04000000140000000300000047" "4e5500" + BUILD_ID))
    params = tmp_path / "params"
    params.mkdir()
    for k, v in {"pmc_floor": "0", "call_spin_us": "512", "engine_mask": "3"}.items():
        (params / k).write_text(v + "\n")
    mods = tmp_path / "modules"
    mods.write_text("ane_h18 180224 0 - Live 0x0\namdgpu 13025280 0 - Live 0x0\n")
    cmdline = tmp_path / "cmdline"
    cmdline.write_text("root=/dev/nvme0n1p6 panic=0\n")
    freq = tmp_path / "cpufreq"
    for p in ("policy0", "policy1"):
        (freq / p).mkdir(parents=True)
        (freq / p / "scaling_cur_freq").write_text("2940000\n")
    cnt = tmp_path / "count"
    cnt.write_text("0")
    e = dict(os.environ, ROOT=str(root), TOOLS=str(tmp_path), SPEC=str(tmp_path / "spec.json"), PROFILE=str(tmp_path / "profile.py"),
             KLOG=str(tmp_path / "klog.py"), SUDO="", NOTES=str(notes), PARAMDIR=str(params), PROC_MODULES=str(mods),
             CMDLINE=str(cmdline), CPUFREQ=str(freq), EXPECT_BUILD_ID=BUILD_ID, COUNT_FILE=str(cnt), RUNS="3", IDLE_S="0",
             DRIVER_LINK=str(tmp_path / "nolink"), BOOT="b15d97d3", MARK_FILE=str(tmp_path / "marked"))
    e.pop("FAIL_RUN", None)
    e.pop("KLOG_BAD", None)
    return e, root


def run(e):
    return subprocess.run(["bash", str(SCRIPT)], env=e, capture_output=True, text=True, timeout=60)


def out_dir(root):
    d = list(root.glob("fresh-*"))
    assert len(d) == 1
    return d[0]


def test_a_clean_boot_gives_three_results_and_the_module_identity(env):
    e, root = env
    r = run(e)
    assert r.returncode == 0, r.stdout + r.stderr
    d = out_dir(root)
    assert sorted(p.name for p in d.glob("run*/result.json")) == ["result.json"] * 3
    ident = (d / "module-identity.txt").read_text()
    assert BUILD_ID in ident and "ane_h18 180224" in ident and "amdgpu 13025280" in ident and "pmc_floor=0" in ident
    assert "policy0 2940000" in ident
    assert "done rc=0" in (d / "steps.txt").read_text()


def test_the_profile_gets_the_matched_arguments(env):
    e, root = env
    assert run(e).returncode == 0
    import json
    args = json.loads(next(out_dir(root).glob("run1/result.json")).read_text())["args"]
    assert args[args.index("--n") + 1] == "16" and args[args.index("--blocks") + 1] == "40"


def test_the_arguments_can_be_replaced_so_the_same_wrapper_runs_another_probe(env):
    e, root = env
    e["PROBE_ARGS"] = "--spec " + e["SPEC"] + " --k 3 --rounds 25"
    e["RUNS"] = "1"
    assert run(e).returncode == 0
    import json
    args = json.loads(next(out_dir(root).glob("run1/result.json")).read_text())["args"]
    assert args[args.index("--k") + 1] == "3" and args[args.index("--rounds") + 1] == "25" and "--blocks" not in args


def test_a_failing_profile_fails_the_row_and_stops_the_remaining_runs(env):
    e, root = env
    e["FAIL_RUN"] = "2"
    r = run(e)
    assert r.returncode != 0
    d = out_dir(root)
    assert not (d / "run3").exists()
    assert "profile rc=1" in (d / "steps.txt").read_text()


def test_a_kernel_log_failure_line_fails_the_row_even_when_every_profile_passed(env):
    e, root = env
    e["KLOG_BAD"] = "1"
    r = run(e)
    assert r.returncode != 0
    steps = (out_dir(root) / "steps.txt").read_text()
    assert "kernel log: FAILURE LINES" in steps and (out_dir(root) / "klog-bad.txt").read_text().strip()


def test_a_loaded_module_that_is_not_the_pinned_build_is_refused_before_any_call(env):
    e, root = env
    e["EXPECT_BUILD_ID"] = "00" * 20
    r = run(e)
    assert r.returncode != 0
    d = out_dir(root)
    assert not list(d.glob("run*"))
    assert "ABORT" in (d / "steps.txt").read_text()
    assert open(e["COUNT_FILE"]).read() == "0"
