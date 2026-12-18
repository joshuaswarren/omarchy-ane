"""tools/klog_delta.py: the kernel-log lines added during a run, on a fake dmesg and a fake journalctl.

The line-count diff the run scripts used (N0 = lines before, tail from N0+1) reads nothing on a kernel log ring that is full, because
every new line evicts an old one and the count stays put. The first test builds that ring and shows the old diff misses a new error
line while this module finds it.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
_spec = importlib.util.spec_from_file_location("klog_delta", TOOLS / "klog_delta.py")
kd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(kd)

RING = 6


def line(ts, text):
    return f"[{ts:12.6f}] {text}"


class Ring:
    """a dmesg that keeps only the newest RING lines"""

    def __init__(self, n_lines=RING):
        self.n = n_lines
        self.lines = [line(100.0 + i, "watchdog: watchdog0: watchdog did not stop!") for i in range(n_lines)]

    def emit(self, ts, text):
        self.lines = (self.lines + [line(ts, text)])[-self.n:]

    def run(self, cmd):
        assert cmd[0] == "dmesg"
        return "\n".join(self.lines) + "\n"


def test_old_line_count_diff_is_blind_on_a_full_ring_and_this_is_not():
    ring = Ring()
    n0 = len(ring.run(["dmesg"]).splitlines())
    mark = kd.mark(ring.run, use_journal=False)
    ring.emit(200.0, "ane_h18 resident call recovery failed: slot HELD, engine broken until reboot")
    after = ring.run(["dmesg"]).splitlines()
    assert after[n0:] == []  # the old gate: nothing, whatever happened
    got = kd.delta(ring.run, mark, use_journal=False)
    assert any("engine broken until reboot" in x for x in got)


def test_delta_of_an_idle_interval_is_empty():
    ring = Ring()
    mark = kd.mark(ring.run, use_journal=False)
    assert kd.delta(ring.run, mark, use_journal=False) == []


def test_lines_sharing_the_marked_timestamp_are_counted_once():
    ring = Ring()
    ring.emit(150.0, "first at 150")
    mark = kd.mark(ring.run, use_journal=False)
    ring.emit(150.0, "second at 150")
    ring.emit(151.0, "later")
    got = kd.delta(ring.run, mark, use_journal=False)
    assert [x.split("] ", 1)[1] for x in got] == ["second at 150", "later"]


def test_two_lines_at_the_marked_timestamp_are_both_skipped():
    ring = Ring()
    ring.emit(150.0, "a at 150")
    ring.emit(150.0, "b at 150")
    mark = kd.mark(ring.run, use_journal=False)
    ring.emit(150.0, "c at 150")
    got = kd.delta(ring.run, mark, use_journal=False)
    assert [x.split("] ", 1)[1] for x in got] == ["c at 150"]


def test_mark_on_an_empty_log_sees_every_later_line():
    empty = lambda cmd: ""  # noqa: E731
    mark = kd.mark(empty, use_journal=False)
    lines = [line(5.0, "a"), line(6.0, "b")]
    got = kd.delta(lambda cmd: "\n".join(lines) + "\n", mark, use_journal=False)
    assert len(got) == 2


@pytest.mark.parametrize("text", [
    "Oops: 0000 [#1] SMP",
    "BUG: KASAN: slab-out-of-bounds in foo",
    "Unable to handle kernel paging request at 0x0",
    "Kernel panic - not syncing",
    "something in kmalloc-8k slab corrupted",
    "ane_h18 481600000.ane: ane_h18 resident call timed out (prog=0x1e proc=0x1e waited=5000ms)",
    "ane_h18 cmd 0x203: no answer within 5000ms (header 0x3ffffbc0400)",
    "ane_h18 resident call recovery failed (term=-110 destroy=0): slot HELD, engine broken until reboot",
    "ane_h18 resident open refused: engine broken until reboot",
    "ane_h18 recovery failed (term=-110 destroy=0)",
    "ane_h18 engine broken until reboot",
    "ane_h18 slot HELD after a short unmap",
])
def test_bad_lines_flags_every_failure_shape_seen_on_hardware(text):
    assert kd.bad_lines([line(1.0, text)]) == [line(1.0, text)]


@pytest.mark.parametrize("text", [
    "watchdog: watchdog0: watchdog did not stop!",
    "ane_h18 481600000.ane: ane_h18 resident retain w7rwf-0.anep -> handle=0000001f00000000 slot=0 prog=0x1e proc=0x1e",
    "ane_h18 cmd 0x200 answered after 1ms: header=0x3ffffbc0401",
    "aurora-g18 580000000.gpu: G18_JOB_PHASES compute=51200",
])
def test_bad_lines_ignores_ordinary_traffic(text):
    assert kd.bad_lines([line(1.0, text)]) == []


def test_journal_path_marks_with_a_cursor_and_reads_after_it():
    calls = []

    def journalctl(cmd):
        calls.append(cmd)
        if "--show-cursor" in cmd:
            return "-- cursor: s=abc;i=1\n"
        assert "--after-cursor=s=abc;i=1" in cmd
        return line(9.0, "m6 kernel: new line") + "\n"

    mark = kd.mark(journalctl, use_journal=True)
    got = kd.delta(journalctl, mark, use_journal=True)
    assert got == [line(9.0, "m6 kernel: new line")]
    assert all(c[0] == "journalctl" and "-k" in c for c in calls)


def test_a_dmesg_mark_cannot_be_read_as_a_journal_cursor():
    ring = Ring()
    mark = kd.mark(ring.run, use_journal=False)
    with pytest.raises(ValueError):
        kd.delta(ring.run, mark, use_journal=True)


def test_bad_prints_nothing_when_there_is_nothing_to_report(capsys):
    # a script that counts the output lines (wc -l) must read 0, not 1 from a blank line
    ring = Ring()
    assert kd.main(["mark", "--dmesg"], run=ring.run) == 0
    token = capsys.readouterr().out.strip()
    ring.emit(300.0, "ordinary traffic")
    assert kd.main(["bad", token, "--dmesg"], run=ring.run) == 0
    assert capsys.readouterr().out == ""


def test_delta_prints_nothing_when_no_line_is_new(capsys):
    ring = Ring()
    assert kd.main(["mark", "--dmesg"], run=ring.run) == 0
    token = capsys.readouterr().out.strip()
    assert kd.main(["delta", token, "--dmesg"], run=ring.run) == 0
    assert capsys.readouterr().out == ""


def test_cli_roundtrip_prints_a_mark_then_the_new_lines(capsys):
    ring = Ring()
    assert kd.main(["mark", "--dmesg"], run=ring.run) == 0
    token = capsys.readouterr().out.strip()
    ring.emit(300.0, "BUG: something")
    assert kd.main(["delta", token, "--dmesg"], run=ring.run) == 0
    out = capsys.readouterr().out
    assert "BUG: something" in out
    assert kd.main(["bad", token, "--dmesg"], run=ring.run) == 1  # 1 = bad lines present
