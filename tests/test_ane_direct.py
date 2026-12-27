#!/usr/bin/env python3
"""Host checks for tools/qwen4/ane_direct.py. No device, no libane.

Prog.exec must refuse a buffer smaller than the driver-reported surface
(__ane_src_size / __ane_dst_size) before any bytes move: the C layer
copies the full surface span, so an undersized numpy array would be
read or written past its end. The guard turns that into a ValueError.
"""

import sys
import types
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "qwen4"))

with mock.patch("ctypes.CDLL"):
    import ane_direct  # noqa: E402


class _Buf:
    """Stand-in for a numpy array: a byte count and a data address."""

    def __init__(self, nbytes, data=0x1000):
        self.nbytes = nbytes
        self.ctypes = types.SimpleNamespace(data=data)


def _prog(sent, read):
    ane_direct._src_size = lambda nn, i: 4096
    ane_direct._dst_size = lambda nn, i: 4096
    ane_direct._send = lambda nn, data, i: sent.append((data, i))
    ane_direct._read = lambda nn, data, i: read.append((data, i))
    ane_direct._lib.ane_exec = lambda nn: 0
    prog = ane_direct.Prog.__new__(ane_direct.Prog)
    prog.nn = object()
    return prog


def _raises_value_error(fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_undersized_input_rejected():
    sent, read = [], []
    prog = _prog(sent, read)
    _raises_value_error(lambda: prog.exec([_Buf(2048)], [_Buf(4096)]))
    assert sent == [] and read == []


def test_undersized_output_rejected():
    sent, read = [], []
    prog = _prog(sent, read)
    _raises_value_error(lambda: prog.exec([_Buf(4096)], [_Buf(2048)]))
    assert sent == [(0x1000, 0)] and read == []


def test_exact_and_oversized_buffers_pass():
    sent, read = [], []
    prog = _prog(sent, read)
    prog.exec([_Buf(4096, 0x11), _Buf(8192, 0x22)],
            [_Buf(4096, 0x33), _Buf(8192, 0x44)])
    assert sent == [(0x11, 0), (0x22, 1)]
    assert read == [(0x33, 0), (0x44, 1)]


def test_none_positions_skipped():
    sent, read = [], []
    prog = _prog(sent, read)
    prog.exec([None, _Buf(4096, 0x55)], [None])
    assert sent == [(0x55, 1)] and read == []


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
            print(f"ok {name}")
    print("ANE_DIRECT_OK")


def _bare_prog(nn):
    prog = ane_direct.Prog.__new__(ane_direct.Prog)
    prog.nn = nn
    return prog


def test_share_rides_the_first_progs_fd_and_links_the_group(monkeypatch):
    """ABI 1: programs that alternate keep each other's buffers in the DART
    (libane ane_resident_group), which needs one fd for all of them."""
    import ctypes

    monkeypatch.delenv("QWEN4_ANE_RESIDENT", raising=False)
    fd = ctypes.c_int(77)  # struct ane_nn begins with `int fd`
    root = _bare_prog(ctypes.addressof(fd))
    opened, grouped = [], []
    monkeypatch.setattr(ane_direct, "_init_on",
                        lambda path, f: opened.append((path, f)) or 0xB0)
    monkeypatch.setattr(ane_direct, "_init",
                        lambda *a: (_ for _ in ()).throw(AssertionError("own fd")))
    monkeypatch.setattr(ane_direct, "_resident_group",
                        lambda arr, n: grouped.append(list(arr)[:n]) or 0)
    other = ane_direct.Prog("dn.anec", share=root)
    assert opened == [(b"dn.anec", 77)] and other.nn == 0xB0
    assert ane_direct.link_resident([root, other]) == 0
    assert grouped == [[root.nn, 0xB0]]


def test_kill_switch_keeps_one_fd_per_program(monkeypatch):
    monkeypatch.setenv("QWEN4_ANE_RESIDENT", "0")
    own, grouped = [], []
    monkeypatch.setattr(ane_direct, "_init",
                        lambda path, dev: own.append((path, dev)) or 0xA0)
    monkeypatch.setattr(ane_direct, "_init_on",
                        lambda *a: (_ for _ in ()).throw(AssertionError("shared fd")))
    monkeypatch.setattr(ane_direct, "_resident_group",
                        lambda arr, n: grouped.append(n) or 0)
    root = _bare_prog(0x1)
    other = ane_direct.Prog("dn.anec", share=root)
    assert own == [(b"dn.anec", 0)] and other.nn == 0xA0
    assert ane_direct.link_resident([root, other]) == 0 and grouped == []


def test_old_libane_without_the_group_call_changes_nothing(monkeypatch):
    monkeypatch.delenv("QWEN4_ANE_RESIDENT", raising=False)
    monkeypatch.setattr(ane_direct, "_resident_group", None)
    assert not ane_direct.resident_enabled()
    assert ane_direct.link_resident([_bare_prog(1), _bare_prog(2)]) == 0


def test_link_reports_enospc_and_skips_single_prog(monkeypatch):
    monkeypatch.delenv("QWEN4_ANE_RESIDENT", raising=False)
    calls = []
    monkeypatch.setattr(ane_direct, "_resident_group",
                        lambda arr, n: calls.append(n) or -28)
    assert ane_direct.link_resident([_bare_prog(1), _bare_prog(2)]) == -28
    assert ane_direct.link_resident([_bare_prog(1)]) == 0 and calls == [2]


def test_surface_sizes_read_the_projected_io_counts(monkeypatch):
    import ctypes

    mem = ctypes.create_string_buffer(64)
    nn = ctypes.addressof(mem)
    ctypes.c_uint32.from_address(nn + ane_direct._NN_SRC_COUNT).value = 2
    ctypes.c_uint32.from_address(nn + ane_direct._NN_DST_COUNT).value = 1
    monkeypatch.setattr(ane_direct, "_src_size", lambda nn, i: 100 + i)
    monkeypatch.setattr(ane_direct, "_dst_size", lambda nn, i: 200 + i)

    prog = _bare_prog(nn)
    assert prog.io_counts() == (2, 1)
    assert prog.surface_sizes() == ([100, 101], [200])


def test_tile_shift_constructor_uses_the_libane_shift_entry(monkeypatch):
    calls = []
    monkeypatch.setattr(
        ane_direct, "_init_shift",
        lambda path, dev, shift: calls.append((path, dev, shift)) or 0xC0)
    monkeypatch.setattr(
        ane_direct, "_init",
        lambda *a: (_ for _ in ()).throw(AssertionError("default init")))

    prog = ane_direct.Prog("whole.anec", dev=2, tile_shift=9)
    assert prog.nn == 0xC0
    assert calls == [(b"whole.anec", 2, 9)]


# --- ANE_PIN_FAST: opt-in pin of the submitting thread to the fastest cpufreq cluster ---

def _cpufreq(tmp_path, policies):
    """policies: {name: (cpuinfo_max_freq, "cpu list")} -> a fake /sys/devices/system/cpu/cpufreq tree."""
    for name, (freq, cpus) in policies.items():
        d = tmp_path / name
        d.mkdir()
        (d / "cpuinfo_max_freq").write_text(f"{freq}\n")
        (d / "related_cpus").write_text(f"{cpus}\n")
    return tmp_path


def test_fast_cluster_cpus_are_every_cpu_of_the_highest_policy(tmp_path):
    root = _cpufreq(tmp_path, {"policy0": (2064000, "0 1 2 3"), "policy4": (3204000, "4 5 6 7")})
    assert ane_direct.fast_cluster_cpus(root) == {4, 5, 6, 7}


def test_fast_cluster_cpus_ties_take_every_tied_policy(tmp_path):
    root = _cpufreq(tmp_path, {"policy0": (2064000, "0 1"), "policy6": (3228000, "6 7 8 9"), "policy2": (3228000, "2 3 4 5")})
    assert ane_direct.fast_cluster_cpus(root) == {2, 3, 4, 5, 6, 7, 8, 9}


def test_fast_cluster_cpus_is_none_when_there_is_nothing_to_prefer(tmp_path):
    assert ane_direct.fast_cluster_cpus(tmp_path / "missing") is None
    root = _cpufreq(tmp_path, {"policy0": (3000000, "0 1"), "policy2": (3000000, "2 3")})
    assert ane_direct.fast_cluster_cpus(root) is None


def _pin_env(monkeypatch, tmp_path, on=True, policies=None):
    root = _cpufreq(tmp_path, policies or {"policy0": (2064000, "0 1 2 3"), "policy4": (3204000, "4 5 6 7")})
    calls = []
    monkeypatch.setattr(ane_direct, "_PIN_FAST", on)
    monkeypatch.setattr(ane_direct, "_CPUFREQ", root)
    monkeypatch.setattr(ane_direct, "_sched_setaffinity", lambda pid, cpus: calls.append((pid, set(cpus))))
    monkeypatch.setattr(ane_direct, "_sched_getaffinity", lambda pid: set(range(8)) if policies is None else set(range(64)))
    monkeypatch.delattr(ane_direct._pin_state, "done", raising=False)   # this thread has not pinned yet
    return calls


def test_kill_switch_turns_the_pin_off(monkeypatch, tmp_path):
    calls = _pin_env(monkeypatch, tmp_path, on=False)
    _prog([], []).exec_only()
    assert calls == []


def test_pin_pins_the_calling_thread_once(monkeypatch, tmp_path):
    calls = _pin_env(monkeypatch, tmp_path)
    p = _prog([], [])
    p.exec_only()
    p.exec_only()
    assert calls == [(0, {4, 5, 6, 7})]


def test_each_submitting_thread_pins_itself(monkeypatch, tmp_path):
    import threading
    calls = _pin_env(monkeypatch, tmp_path)
    p = _prog([], [])
    p.exec_only()
    t = threading.Thread(target=p.exec_only)
    t.start()
    t.join()
    assert calls == [(0, {4, 5, 6, 7}), (0, {4, 5, 6, 7})]


def test_a_refused_pin_warns_once_and_the_call_still_runs(monkeypatch, tmp_path, capsys):
    calls = _pin_env(monkeypatch, tmp_path)

    def refuse(pid, cpus):
        calls.append(pid)
        raise OSError(22, "Invalid argument")
    monkeypatch.setattr(ane_direct, "_sched_setaffinity", refuse)
    p = _prog([], [])
    assert p.exec_only() >= 0 and p.exec_only() >= 0
    assert calls == [0]
    assert capsys.readouterr().err.count("ANE_PIN_FAST") == 1


def test_no_cpufreq_tree_means_no_pin_and_no_noise(monkeypatch, tmp_path, capsys):
    calls = _pin_env(monkeypatch, tmp_path, policies={"policy0": (3000000, "0 1")})
    _prog([], []).exec_only()
    assert calls == [] and capsys.readouterr().err == ""


def test_pin_does_not_touch_the_data_path(monkeypatch, tmp_path):
    sent, read = [], []
    _pin_env(monkeypatch, tmp_path)
    p = _prog(sent, read)
    p.exec([_Buf(4096)], [_Buf(4096)])
    assert sent == [(0x1000, 0)] and read == [(0x1000, 0)]


def test_unreadable_policy_files_mean_no_pin(tmp_path):
    bad = tmp_path / "policy0"
    bad.mkdir()
    (bad / "cpuinfo_max_freq").write_text("not a number\n")
    (bad / "related_cpus").write_text("0 1\n")
    assert ane_direct.fast_cluster_cpus(tmp_path) is None
    (bad / "cpuinfo_max_freq").write_text("3000000\n")
    (bad / "related_cpus").unlink()          # a policy without related_cpus
    assert ane_direct.fast_cluster_cpus(tmp_path) is None


def test_pin_is_on_unless_the_kill_switch_is_exactly_zero():
    cases = ({}, {"ANE_PIN_FAST": "1"}, {"ANE_PIN_FAST": ""}, {"ANE_PIN_FAST": "true"}, {"ANE_PIN_FAST": "0"}, {"ANE_PIN_FAST": "00"})
    assert [ane_direct._pin_enabled(e) for e in cases] == [True, True, True, True, False, True]


def test_a_mask_someone_already_narrowed_is_left_alone(monkeypatch, tmp_path):
    calls = _pin_env(monkeypatch, tmp_path)
    monkeypatch.setattr(ane_direct, "_sched_getaffinity", lambda pid: {1, 2})      # taskset, a cpuset, or a caller's own pin
    _prog([], []).exec_only()
    assert calls == []


def test_a_full_mask_is_pinned(monkeypatch, tmp_path):
    calls = _pin_env(monkeypatch, tmp_path)
    monkeypatch.setattr(ane_direct, "_sched_getaffinity", lambda pid: set(range(16)))   # a superset of every policy's CPUs
    _prog([], []).exec_only()
    assert calls == [(0, {4, 5, 6, 7})]


def test_no_getaffinity_means_no_pin(monkeypatch, tmp_path):
    calls = _pin_env(monkeypatch, tmp_path)
    monkeypatch.setattr(ane_direct, "_sched_getaffinity", None)
    _prog([], []).exec_only()
    assert calls == []


# colocate_fast_cpu: a consumer whose own threads hand work to each other (the S=128 block's four submit workers and the main
# thread) narrows its mask to ONE CPU of the fast cluster before it starts them; they inherit it, and the per-thread pin then leaves
# a narrowed mask alone. receipts/2026-12-17-ane-pin-distinct-cpu: +7.58 % (base M1) and +2.21 % (M1 Max) against the cluster mask.
def test_colocate_pins_the_caller_to_the_lowest_fast_cpu(monkeypatch, tmp_path):
    calls = _pin_env(monkeypatch, tmp_path)
    monkeypatch.delenv("ANE_BLOCK_COLOCATE", raising=False)
    assert ane_direct.colocate_fast_cpu() == 4
    assert calls == [(0, {4})]


def test_colocate_takes_the_lowest_cpu_of_every_tied_fast_policy(monkeypatch, tmp_path):
    calls = _pin_env(monkeypatch, tmp_path, policies={"policy0": (2064000, "0 1"), "policy6": (3228000, "6 7 8 9"), "policy2": (3228000, "2 3 4 5")})
    assert ane_direct.colocate_fast_cpu() == 2
    assert calls == [(0, {2})]


def test_colocate_kill_switches(monkeypatch, tmp_path):
    calls = _pin_env(monkeypatch, tmp_path)
    monkeypatch.setenv("ANE_BLOCK_COLOCATE", "0")
    assert ane_direct.colocate_fast_cpu() is None
    monkeypatch.delenv("ANE_BLOCK_COLOCATE")
    monkeypatch.setattr(ane_direct, "_PIN_FAST", False)          # ANE_PIN_FAST=0 turns every pin off
    assert ane_direct.colocate_fast_cpu() is None
    assert calls == []


def test_colocate_is_on_unless_its_switch_is_exactly_zero(monkeypatch, tmp_path):
    _pin_env(monkeypatch, tmp_path)
    got = []
    for v in ("1", "", "true", "00"):
        monkeypatch.setenv("ANE_BLOCK_COLOCATE", v)
        got.append(ane_direct.colocate_fast_cpu())
    assert got == [4, 4, 4, 4]


def test_colocate_leaves_a_callers_own_mask_alone(monkeypatch, tmp_path):
    calls = _pin_env(monkeypatch, tmp_path)
    for mask in ({1, 2}, {5}, {4, 5, 6, 7}):          # taskset to slow CPUs, to one CPU, to the cluster
        monkeypatch.setattr(ane_direct, "_sched_getaffinity", lambda pid, m=mask: m)
        assert ane_direct.colocate_fast_cpu() is None
    assert calls == []


def test_colocate_is_a_no_op_without_two_cpu_classes(monkeypatch, tmp_path, capsys):
    calls = _pin_env(monkeypatch, tmp_path, policies={"policy0": (3000000, "0 1")})
    assert ane_direct.colocate_fast_cpu() is None
    monkeypatch.setattr(ane_direct, "_CPUFREQ", tmp_path / "missing")
    assert ane_direct.colocate_fast_cpu() is None
    assert calls == [] and capsys.readouterr().err == ""


def test_colocate_is_a_no_op_without_getaffinity(monkeypatch, tmp_path):
    calls = _pin_env(monkeypatch, tmp_path)
    monkeypatch.setattr(ane_direct, "_sched_getaffinity", None)
    assert ane_direct.colocate_fast_cpu() is None
    assert calls == []


def test_colocate_refused_pin_warns_and_returns_none(monkeypatch, tmp_path, capsys):
    _pin_env(monkeypatch, tmp_path)

    def refuse(pid, cpus):
        raise OSError(22, "Invalid argument")
    monkeypatch.setattr(ane_direct, "_sched_setaffinity", refuse)
    assert ane_direct.colocate_fast_cpu() is None
    assert capsys.readouterr().err.count("ANE_PIN_FAST") == 1


def test_the_per_thread_pin_leaves_a_colocated_mask_alone(monkeypatch, tmp_path):
    calls = _pin_env(monkeypatch, tmp_path)
    assert ane_direct.colocate_fast_cpu() == 4
    monkeypatch.setattr(ane_direct, "_sched_getaffinity", lambda pid: {4})       # what a worker thread inherits
    _on_new_thread_plain(_prog([], []).exec_only)
    assert calls == [(0, {4})]


def _on_new_thread_plain(fn):
    import threading
    t = threading.Thread(target=fn)
    t.start()
    t.join()
