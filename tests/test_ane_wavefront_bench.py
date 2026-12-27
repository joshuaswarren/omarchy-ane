#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""tools/ane_wavefront_bench.py end to end against fake resident engines: with a kernel that answers callm the bench times the
serial-vs-burst ABBA and the dual arm as before; with one that refuses the verb (an ane_h18 build without callm) it falls back to
plain calls for both arms, checks each engine's digests against its own solo reference, and says so in the JSON; digests that
disagree between solo and dual make it refuse to report."""

import errno
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_chain
import ane_wavefront_bench as bench


class FakeEngine:
    """Answers retain/call/free; callm only when allowed. digest(h) is a fixed function of the handle."""

    def __init__(self, base, callm=True, flaky_digest=False):
        self.base = base
        self.callm_ok = callm
        self.flaky = flaky_digest
        self.calls = 0
        self.callm_writes = 0
        self.freed = []
        self.live = []

    def open(self):
        return self

    def retain(self, name, bufs, text, text_const, kern, kern_slot):
        h = self.base + len(self.live) + 1
        self.live.append(h)
        return h

    def free(self, h):
        self.freed.append(h)

    def _digest(self, h):
        d = (h * 0x9E3779B97F4A7C15) & ((1 << 64) - 1)
        # corrupt exactly one call, the first after the solo reference run: several identical flips would cancel in the xor
        if self.flaky and self.calls == len(self.live) + 1:
            d ^= 1
        return d

    def call(self, h):
        self.calls += 1
        return 100, self._digest(h)

    def callm(self, hs):
        self.callm_writes += 1
        if not self.callm_ok:
            raise OSError(errno.EINVAL, "Invalid argument")
        dg = 0
        for h in hs:
            dg ^= self._digest(h)
        return 100 * len(hs), dg, len(hs)


def _spec(tmp_path, n_programs):
    progs = [{"file": "p%d.anep" % i,
              "runProg": {"bufs": "0x10", "text": "0x20", "text_const": "0x30", "kern": "0x40", "kern_slot": 1}}
             for i in range(n_programs)]
    p = tmp_path / "spec.json"
    p.write_text(json.dumps({"programs": progs}))
    return p


def _run(tmp_path, monkeypatch, engines, n=4, pairs=3):
    spec = _spec(tmp_path, 2 * n)
    out = tmp_path / "out.json"
    paths = ["/sys/kernel/debug/ane%d/resident" % i for i in range(len(engines))]
    monkeypatch.setattr(bench.glob, "glob", lambda pattern: paths)
    monkeypatch.setattr(ane_chain, "open_resident", lambda path: engines[paths.index(path)])
    monkeypatch.setattr(sys, "argv", ["ane_wavefront_bench.py", "--spec", str(spec), "--engines",
                                      ",".join(str(i) for i in range(len(engines))), "--n", str(n),
                                      "--pairs", str(pairs), "--json", str(out)])
    bench.main()
    return json.loads(out.read_text())


def test_callm_kernel_keeps_the_burst_arms(tmp_path, monkeypatch):
    res = _run(tmp_path, monkeypatch, [FakeEngine(0x1000), FakeEngine(0x2000)])
    assert res["mode"] == "callm"
    assert res["parity"]["identical"] is True
    assert set(res["med_ns"]) == {"serial", "callm"}
    assert set(res["dual_med_ns"]) == {"dual", "single"}


def test_kernel_without_callm_falls_back_to_plain_calls(tmp_path, monkeypatch):
    e0, e1 = FakeEngine(0x1000, callm=False), FakeEngine(0x2000, callm=False)
    res = _run(tmp_path, monkeypatch, [e0, e1])
    assert res["mode"] == "serial"
    assert "med_ns" not in res and "parity" not in res
    assert set(res["dual_med_ns"]) == {"dual", "single"}
    assert res["dual_parity"] == {"eng0": {"identical": True}, "eng1": {"identical": True}}
    assert e0.calls > 0 and e1.calls > 0
    assert e0.freed and e1.freed


def test_serial_mode_refuses_to_time_disagreeing_digests(tmp_path, monkeypatch):
    e0, e1 = FakeEngine(0x1000, callm=False), FakeEngine(0x2000, callm=False, flaky_digest=True)
    with pytest.raises(ane_chain.ChainError, match="digest"):
        _run(tmp_path, monkeypatch, [e0, e1])
    assert e1.freed, "handles must be released on the refusal path"


@pytest.mark.parametrize("err", [errno.ENOTTY, errno.ENOSYS, errno.EINVAL])
def test_callm_supported_reads_the_old_kernel_errnos(err):
    class R:
        def callm(self, hs):
            raise OSError(err, "x")
    assert bench.callm_supported(R(), [1]) is False


def test_callm_supported_true_and_other_errors_propagate():
    class Good:
        def callm(self, hs):
            return 1, 2, len(hs)

    class Busy:
        def callm(self, hs):
            raise OSError(errno.EBUSY, "busy")
    assert bench.callm_supported(Good(), [1]) is True
    with pytest.raises(OSError):
        bench.callm_supported(Busy(), [1])


def test_bench_records_fast_cluster_pin_when_applied(tmp_path, monkeypatch):
    monkeypatch.setattr(bench.pcore_mask, "pin_fast_cluster",
                        lambda: [0, 7, 8, 9, 10, 11])
    res = _run(tmp_path, monkeypatch, [FakeEngine(0x1000), FakeEngine(0x2000)])
    assert res["cpu_pin"] == [0, 7, 8, 9, 10, 11]


def _refuse(tmp_path, monkeypatch, *extra):
    """main() must refuse the arg shape with SystemExit(2) before any
    engine is opened."""
    spec = _spec(tmp_path, 8)
    monkeypatch.setattr(sys, "argv",
                        ["ane_wavefront_bench.py", "--spec", str(spec),
                         *extra])
    with pytest.raises(SystemExit) as ei:
        bench.main()
    assert ei.value.code == 2


@pytest.mark.parametrize("engines", ["-1", "abc", "0,0", "0,1,2", ""])
def test_bad_engines_list_refuses_at_parse(tmp_path, monkeypatch, engines):
    # -1 used to silently time paths[-1] (the last node, fail-open);
    # 0,0 opened the same engine twice; 0,1,2 leaked a third session;
    # abc/"" crashed on ValueError.
    _refuse(tmp_path, monkeypatch, "--engines", engines)


@pytest.mark.parametrize("flag", ["--n", "--pairs"])
@pytest.mark.parametrize("value", ["0", "-1"])
def test_zero_or_negative_counts_refuse(tmp_path, monkeypatch, flag, value):
    # --n 0 left h0 empty (h0[0] IndexError under keepalive); --pairs 0
    # skipped the pair loop so results["pairs"] KeyError'd, then the
    # medians StatisticsError'd on [].
    _refuse(tmp_path, monkeypatch, flag, value)


def test_engine_index_beyond_resident_nodes_refuses(tmp_path, monkeypatch):
    monkeypatch.setattr(bench.glob, "glob",
                        lambda pattern: ["/sys/kernel/debug/ane0/resident"])
    # --n defaults to 16 but the spec carries 8 programs; main() checks
    # that mismatch before the engine index, so pin --n to reach the new check.
    _refuse(tmp_path, monkeypatch, "--engines", "0,1", "--n", "8")
