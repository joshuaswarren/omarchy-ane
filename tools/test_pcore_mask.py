#!/usr/bin/env python3
"""Self-test for tools/pcore_mask.py — P-core pinning helpers.

p_core_cpus over synthetic sysfs trees (mixed/uniform/unreadable/
missing capacities), _target's allowed-set rules incl. the env
opt-out, and main()'s taskset -c run-length format. Host-run.
"""
import importlib.util
import io
import contextlib
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "pcore_mask", REPO / "tools/pcore_mask.py")
pm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pm)


def sysfs(caps: dict) -> Path:
    root = Path(tempfile.mkdtemp())
    for cpu, cap in caps.items():
        d = root / f"cpu{cpu}"
        d.mkdir()
        if cap is not None:
            (d / "cpu_capacity").write_text(str(cap))
    return root


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    # mixed capacities -> top tier only
    r = sysfs({0: 512, 1: 512, 2: 512, 3: 512,
               4: 1024, 5: 1024, 6: 1024, 7: 1024})
    check("mixed", pm.p_core_cpus(r) == [4, 5, 6, 7])
    # uniform -> None (nothing to pin)
    r = sysfs({0: 1024, 1: 1024})
    check("uniform", pm.p_core_cpus(r) is None)
    # no cpus -> None
    r = sysfs({})
    check("empty", pm.p_core_cpus(r) is None)
    # unreadable capacity -> None
    r = sysfs({0: 512, 1: None})
    check("unreadable", pm.p_core_cpus(r) is None)
    # non-cpu entries ignored
    r = sysfs({0: 512, 4: 1024})
    (r / "cpufoo").mkdir()
    (r / "cpufreq").mkdir()
    check("noncpu ignored", pm.p_core_cpus(r) == [4])

    # enabled / opt-out
    check("enabled default", pm.enabled({}))
    check("opt-out 1", not pm.enabled({pm.OPT_OUT: "1"}))
    check("other value on", pm.enabled({pm.OPT_OUT: "0"}))

    # _target rules
    r = sysfs({0: 512, 1: 512, 4: 1024, 5: 1024})
    check("target full", pm._target({0, 1, 4, 5}, r, {}) == {4, 5})
    check("target subset", pm._target({4, 5}, r, {}) is None)  # already pinned
    check("target ecore-only", pm._target({0, 1}, r, {}) is None)
    check("target opt-out", pm._target({0, 1, 4, 5}, r,
                                       {pm.OPT_OUT: "1"}) is None)

    # main(): run-length taskset format
    r = sysfs({0: 512, 1: 512, 4: 1024, 5: 1024, 6: 1024, 7: 1024})
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = pm.main(r)
    check("main rc", rc == 0)
    check("main runs", buf.getvalue().strip() == "4-7")
    r = sysfs({0: 512, 4: 1024, 6: 1024, 7: 1024})
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        pm.main(r)
    check("main split runs", buf.getvalue().strip() == "4,6-7")
    r = sysfs({0: 512, 4: 1024})
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        pm.main(r)
    check("main single", buf.getvalue().strip() == "4")
    r = sysfs({0: 512, 1: 512})
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        pm.main(r)
    check("main empty", buf.getvalue() == "")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        pm.main(sysfs({0: 512, 4: 1024}), {pm.OPT_OUT: "1"})
    check("main opt-out empty", buf.getvalue() == "")

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
