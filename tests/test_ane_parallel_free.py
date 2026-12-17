"""parallel_free (ane_wavefront): free each engine's handles on its own thread, newest first, never leaving a handle behind."""
import os
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import ane_chain  # noqa: E402
import ane_wavefront as wf  # noqa: E402


class Eng:
    """free records the order and the peak number of engines inside free at once; gate makes two concurrent frees meet."""

    def __init__(self, shared, gate=False, fail=()):
        self.shared, self.gate, self.fail, self.freed = shared, gate, set(fail), []

    def free(self, h):
        with self.shared["lock"]:
            self.shared["active"] += 1
            self.shared["peak"] = max(self.shared["peak"], self.shared["active"])
        if self.gate:
            try:
                self.shared["barrier"].wait()
            except threading.BrokenBarrierError:
                pass
        self.freed.append(h)
        with self.shared["lock"]:
            self.shared["active"] -= 1
        if h in self.fail:
            raise OSError(5, "EIO")


def shared():
    return {"lock": threading.Lock(), "active": 0, "peak": 0, "barrier": threading.Barrier(2, timeout=0.05)}


def test_two_engines_free_at_the_same_time():
    sh = shared()
    wf.parallel_free([Eng(sh, gate=True), Eng(sh, gate=True)], [[1, 2, 3], [1, 2, 3]], parallel=True)
    assert sh["peak"] == 2


def test_each_engine_frees_its_handles_newest_first_and_every_one():
    sh = shared()
    a, b = Eng(sh), Eng(sh)
    wf.parallel_free([a, b], [[1, 2, 3], [7, 8]], parallel=True)
    assert a.freed == [3, 2, 1] and b.freed == [8, 7]


def test_the_same_session_behind_both_indices_is_never_freed_from_two_threads():
    sh = shared()
    e = Eng(sh, gate=True)
    wf.parallel_free([e, e], [[1, 2], [3, 4]], parallel=True)      # a single-engine run: nodes * 2
    assert sh["peak"] == 1 and sorted(e.freed) == [1, 2, 3, 4]


def test_kill_switch_frees_one_engine_after_the_other_with_the_same_result():
    sh = shared()
    a, b = Eng(sh, gate=True), Eng(sh, gate=True)
    wf.parallel_free([a, b], [[1, 2], [3, 4]], parallel=False)
    assert sh["peak"] == 1 and a.freed == [2, 1] and b.freed == [4, 3]


def test_default_follows_the_retain_switch(monkeypatch):
    sh = shared()
    monkeypatch.setenv("ANE_PARALLEL_RETAIN", "0")
    wf.parallel_free([Eng(sh, gate=True), Eng(sh, gate=True)], [[1], [1]])
    assert sh["peak"] == 1
    monkeypatch.delenv("ANE_PARALLEL_RETAIN")
    sh2 = shared()
    wf.parallel_free([Eng(sh2, gate=True), Eng(sh2, gate=True)], [[1], [1]])
    assert sh2["peak"] == 2


def test_a_failing_free_does_not_stop_the_rest_and_the_first_error_is_raised():
    sh = shared()
    a, b = Eng(sh, fail=[2]), Eng(sh)
    try:
        wf.parallel_free([a, b], [[1, 2, 3], [4, 5, 6]], parallel=True)
    except OSError as e:
        assert e.errno == 5
    else:
        raise AssertionError("a failed free must be raised")
    assert a.freed == [3, 2, 1] and b.freed == [6, 5, 4]


def test_serial_path_also_frees_everything_after_a_failure():
    sh = shared()
    a, b = Eng(sh, fail=[3]), Eng(sh)
    try:
        wf.parallel_free([a, b], [[1, 2, 3], [4, 5]], parallel=False)
    except OSError:
        pass
    else:
        raise AssertionError("a failed free must be raised")
    assert a.freed == [3, 2, 1] and b.freed == [5, 4]


def test_engines_and_handle_lists_must_line_up():
    sh = shared()
    try:
        wf.parallel_free([Eng(sh), Eng(sh)], [[1]])
    except ane_chain.ChainError as e:
        assert "line up" in str(e)
    else:
        raise AssertionError("a mismatch must be refused")
