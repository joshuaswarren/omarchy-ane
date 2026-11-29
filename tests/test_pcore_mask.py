#!/usr/bin/env python3
"""Host checks for tools/pcore_mask.py. sysfs is fabricated; affinity calls
are monkeypatched."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import pcore_mask as pm  # noqa: E402


def fake_sysfs(root, caps):
    """caps: {cpu_id: capacity}"""
    for cpu, cap in caps.items():
        d = Path(root) / f"cpu{cpu}"
        d.mkdir(parents=True)
        (d / "cpu_capacity").write_text(str(cap))


class TestPCoreCpus:
    def test_split_chip(self, tmp_path):
        fake_sysfs(tmp_path, {0: 100, 1: 100, 2: 100, 3: 100,
                              4: 300, 5: 300, 6: 300, 7: 300})
        assert pm.p_core_cpus(tmp_path) == [4, 5, 6, 7]

    def test_uniform_chip_left_alone(self, tmp_path):
        fake_sysfs(tmp_path, {0: 200, 1: 200})
        assert pm.p_core_cpus(tmp_path) is None

    def test_no_capacity_files(self, tmp_path):
        (tmp_path / "cpu0").mkdir()
        assert pm.p_core_cpus(tmp_path) is None

    def test_unreadable_capacity(self, tmp_path):
        fake_sysfs(tmp_path, {0: 100, 4: 300})
        (tmp_path / "cpu9").mkdir()  # no cpu_capacity file
        assert pm.p_core_cpus(tmp_path) is None

    def test_noncpu_dirs_ignored(self, tmp_path):
        fake_sysfs(tmp_path, {0: 100, 4: 300})
        (tmp_path / "cpufreq").mkdir()
        (tmp_path / "cpuX").mkdir()
        assert pm.p_core_cpus(tmp_path) == [4]


class TestEnabledTarget:
    def test_opt_out(self):
        assert not pm.enabled({pm.OPT_OUT: "1"})
        assert pm.enabled({pm.OPT_OUT: "0"})
        assert pm.enabled({})

    def test_opt_out_disables_target(self, tmp_path):
        fake_sysfs(tmp_path, {0: 100, 4: 300})
        assert pm._target({0, 1, 2, 3, 4}, tmp_path, {pm.OPT_OUT: "1"}) is None

    def test_intersect_with_allowed(self, tmp_path):
        fake_sysfs(tmp_path, {0: 100, 4: 300, 5: 300})
        # caller may only use cpu4 of the p-cores
        assert pm._target({0, 4}, tmp_path, {}) == {4}

    def test_already_pinned_mask_unchanged(self, tmp_path):
        fake_sysfs(tmp_path, {0: 100, 4: 300})
        # allowed == the p-core set: a mask change would do nothing
        assert pm._target({4}, tmp_path, {}) is None

    def test_e_only_caller_not_moved(self, tmp_path):
        fake_sysfs(tmp_path, {0: 100, 4: 300})
        assert pm._target({0}, tmp_path, {}) is None


class TestPinSelf:
    def test_sets_affinity(self, tmp_path, monkeypatch):
        fake_sysfs(tmp_path, {0: 100, 1: 100, 4: 300, 5: 300})
        monkeypatch.setattr(pm.os, "sched_getaffinity", lambda t: {0, 1, 4, 5})
        calls = []
        monkeypatch.setattr(pm.os, "sched_setaffinity",
                            lambda t, m: calls.append((t, m)))
        assert pm.pin_self(tmp_path, {}) == [4, 5]
        assert calls == [(0, {4, 5})]

    def test_noop_returns_none(self, tmp_path, monkeypatch):
        fake_sysfs(tmp_path, {0: 200, 4: 200})
        monkeypatch.setattr(pm.os, "sched_getaffinity", lambda t: {0, 4})
        monkeypatch.setattr(pm.os, "sched_setaffinity",
                            lambda t, m: pytest.fail("must not set"))
        assert pm.pin_self(tmp_path, {}) is None


class TestPinTasks:
    def test_counts_set_tasks(self, tmp_path, monkeypatch):
        fake_sysfs(tmp_path, {0: 100, 4: 300})
        monkeypatch.setattr(pm.os, "listdir",
                            lambda p: ["10", "11"] if p == "/proc/7/task" else [])
        monkeypatch.setattr(pm.os, "sched_getaffinity", lambda t: {0, 4})
        calls = []
        monkeypatch.setattr(pm.os, "sched_setaffinity",
                            lambda t, m: calls.append((t, m)))
        # allowed {0,4}, p-cores {4}: mask {4} != allowed {0,4} → both pinned
        assert pm.pin_tasks(7, tmp_path, {}) == 2
        assert sorted(t for t, _ in calls) == [10, 11]

    def test_gone_pid_zero(self, tmp_path, monkeypatch):
        fake_sysfs(tmp_path, {0: 100, 4: 300})
        def no_such(p):
            raise OSError("gone")
        monkeypatch.setattr(pm.os, "listdir", no_such)
        assert pm.pin_tasks(999, tmp_path, {}) == 0


class TestMain:
    def test_taskset_list(self, tmp_path, capsys):
        fake_sysfs(tmp_path, {0: 100, 1: 100, 4: 300, 5: 300,
                              6: 300, 7: 300, 9: 300})
        assert pm.main(tmp_path, {}) == 0
        assert capsys.readouterr().out.strip() == "4-7,9"

    def test_opt_out_prints_nothing(self, tmp_path, capsys):
        fake_sysfs(tmp_path, {0: 100, 4: 300})
        pm.main(tmp_path, {pm.OPT_OUT: "1"})
        assert capsys.readouterr().out == ""
