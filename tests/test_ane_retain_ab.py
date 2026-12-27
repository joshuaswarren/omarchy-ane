"""ane_retain_ab: retaining one program set per engine one engine after the other against both engines at once."""
import os
import subprocess
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import ane_retain_ab as ra  # noqa: E402

TOOL = os.path.join(os.path.dirname(__file__), "..", "tools", "ane_retain_ab.py")


class Clock:
    def __init__(self):
        self.t, self.lock = 0, threading.Lock()

    def __call__(self):
        with self.lock:
            self.t += 1
            return self.t


class FakeEngine:
    """retain returns a handle, free releases it, call(h) returns (ns, digest of the program)."""

    def __init__(self, tracker, dx=0):
        self.tracker, self.dx, self.live, self.freed = tracker, dx, set(), []

    def retain(self, name, *args):
        self.tracker.enter()
        h = (id(self), name)
        self.live.add(h)
        self.tracker.leave()
        return h

    def call(self, h):
        assert h[0] == id(self), "a handle was called on an engine that did not retain it"
        return 1, (hash(h[1]) & 0xFFFF) ^ self.dx

    def free(self, h):
        self.live.discard(h)
        self.freed.append(h)


class Tracker:
    def __init__(self):
        self.active = self.peak = 0
        self.lock = threading.Lock()
        self.gate = threading.Barrier(2, timeout=0.05)
        self.use_gate = False

    def enter(self):
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        if self.use_gate:
            try:
                self.gate.wait()
            except threading.BrokenBarrierError:
                pass

    def leave(self):
        with self.lock:
            self.active -= 1


def progs(n):
    return [{"file": f"/x/p{i}.anep", "runProg": {"bufs": "0x1", "text": "0x2", "text_const": "0x3", "kern": "0x4", "kern_slot": 1}} for i in range(n)]


def retain_fn(eng, p):
    return eng.retain(os.path.basename(p["file"]))


def test_sequential_retains_one_engine_at_a_time_and_parallel_retains_both_at_once():
    tr = Tracker()
    tr.use_gate = True        # a concurrent retain would meet the other one at the barrier and show peak 2
    engs = [FakeEngine(tr), FakeEngine(tr)]
    ra.cycle("S", engs, [progs(2), progs(2)], retain_fn, clock=Clock())
    assert tr.peak == 1
    tr2 = Tracker()
    tr2.use_gate = True
    engs2 = [FakeEngine(tr2), FakeEngine(tr2)]
    ra.cycle("D", engs2, [progs(3), progs(3)], retain_fn, clock=Clock())
    assert tr2.peak == 2


def test_every_handle_is_freed_after_a_cycle():
    tr = Tracker()
    engs = [FakeEngine(tr), FakeEngine(tr)]
    ra.cycle("D", engs, [progs(4), progs(4)], retain_fn, clock=Clock())
    assert all(not e.live and len(e.freed) == 4 for e in engs)


def test_handles_are_freed_even_when_a_retain_fails():
    tr = Tracker()
    engs = [FakeEngine(tr), FakeEngine(tr)]
    bad = engs[1]
    real = bad.retain

    def boom(name, *a):
        if name == "p2.anep":
            raise OSError(5, "EIO")
        return real(name, *a)
    bad.retain = boom
    try:
        ra.cycle("S", engs, [progs(4), progs(4)], retain_fn, clock=Clock())
    except OSError:
        pass
    else:
        raise AssertionError("a failed retain must propagate")
    assert all(not e.live for e in engs)


def test_a_failure_in_one_parallel_thread_propagates_and_frees_the_other():
    tr = Tracker()
    engs = [FakeEngine(tr), FakeEngine(tr)]
    real = engs[0].retain

    def boom(name, *a):
        if name == "p1.anep":
            raise OSError(5, "EIO")
        return real(name, *a)
    engs[0].retain = boom
    try:
        ra.cycle("D", engs, [progs(3), progs(3)], retain_fn, clock=Clock())
    except OSError:
        pass
    else:
        raise AssertionError("must propagate")
    assert all(not e.live for e in engs)


def test_digests_are_per_engine_per_program_in_order():
    tr = Tracker()
    engs = [FakeEngine(tr), FakeEngine(tr)]
    c = ra.cycle("S", engs, [progs(3), progs(3)], retain_fn, clock=Clock())
    assert len(c["digests"][0]) == 3 and len(c["digests"][1]) == 3
    assert c["digests"][0] == c["digests"][1]          # same program set, same digests


def test_run_refuses_a_digest_that_changes_between_cycles():
    tr = Tracker()
    engs = [FakeEngine(tr), FakeEngine(tr)]
    flip = {"n": 0}
    real = engs[0].call

    def call(h):
        flip["n"] += 1
        ns, d = real(h)
        return ns, d ^ (1 if flip["n"] > 3 else 0)       # from the second cycle on, engine 0 answers differently
    engs[0].call = call
    try:
        ra.run(engs, [progs(3), progs(3)], retain_fn, order="SDDS", clock=Clock())
    except ra.RetainError as e:
        assert "digest" in str(e)
    else:
        raise AssertionError("a changed digest must abort")


def test_summary_pairs_each_parallel_cycle_with_neighbouring_sequential_ones():
    cycles = [("S", 1000.0), ("D", 560.0), ("D", 540.0), ("S", 1100.0), ("S", 1000.0), ("D", 550.0), ("D", 570.0), ("S", 1100.0)]
    s = ra.summarize(cycles)
    assert 45.0 < s["saving_pct"] < 49.0 and s["faster_in"] == s["n_pairs"] == 4


def test_summary_needs_both_arms():
    try:
        ra.summarize([("S", 1.0), ("S", 2.0)])
    except ra.RetainError as e:
        assert "both" in str(e)
    else:
        raise AssertionError("one arm only")


def test_cli_summarizes_a_json(tmp_path):
    import json
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"cycles": [["S", 1000.0], ["D", 520.0], ["D", 520.0], ["S", 1000.0]]}))
    r = subprocess.run([sys.executable, TOOL, "--summarize", str(p)], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    assert "+48.0" in r.stdout


def test_the_compared_wall_is_the_retain_only_not_the_calls():
    tr = Tracker()
    clock = Clock()
    engs = [FakeEngine(tr), FakeEngine(tr)]
    for e in engs:
        real = e.call
        e.call = lambda h, real=real: (clock.__setattr__("t", clock.t + 100000), real(h))[1]
    c = ra.cycle("S", engs, [progs(3), progs(3)], retain_fn, clock=clock)
    assert c["retain_ns"] < 1000


class FreeGateEngine(FakeEngine):
    """free passes through its own tracker, so concurrent frees (not retains) show up as a peak of 2."""

    def __init__(self, tracker, free_tracker):
        super().__init__(tracker)
        self.free_tracker = free_tracker

    def free(self, h):
        self.free_tracker.enter()
        super().free(h)
        self.free_tracker.leave()


def test_the_arm_decides_whether_the_two_engines_free_at_once():
    peaks = {}
    for arm in "SD":
        tr, ftr = Tracker(), Tracker()
        ftr.use_gate = True
        engs = [FreeGateEngine(tr, ftr), FreeGateEngine(tr, ftr)]
        ra.cycle(arm, engs, [progs(3), progs(3)], retain_fn, clock=Clock())
        peaks[arm] = ftr.peak
        assert all(not e.live and len(e.freed) == 3 for e in engs)
    assert peaks == {"S": 1, "D": 2}


def test_the_free_wall_is_timed_apart_from_the_retain_and_the_calls():
    tr, clock = Tracker(), Clock()
    engs = [FakeEngine(tr), FakeEngine(tr)]
    for e in engs:
        real = e.call
        e.call = lambda h, real=real: (clock.__setattr__("t", clock.t + 100000), real(h))[1]
    c = ra.cycle("S", engs, [progs(3), progs(3)], retain_fn, clock=clock)
    assert 0 < c["free_ns"] < 1000 and c["retain_ns"] < 1000


def test_a_failed_free_aborts_a_normal_cycle_after_every_handle_was_tried():
    tr = Tracker()
    engs = [FakeEngine(tr), FakeEngine(tr)]
    real = engs[0].free

    def boom(h):
        real(h)
        if h[1] == "p1.anep":
            raise OSError(5, "EIO")
    engs[0].free = boom
    try:
        ra.cycle("D", engs, [progs(3), progs(3)], retain_fn, clock=Clock())
    except ra.RetainError as e:
        assert "free" in str(e)
    else:
        raise AssertionError("a refused free on a normal cycle is a finding, not noise")
    assert all(not e.live for e in engs)


def test_run_hands_back_every_cycles_free_wall_when_asked():
    tr = Tracker()
    engs = [FakeEngine(tr), FakeEngine(tr)]
    out = []
    cycles = ra.run(engs, [progs(2), progs(2)], retain_fn, order="SDDS", clock=Clock(), free_out=out)
    assert [a for a, _w in out] == [a for a, _w in cycles] == list("SDDS") and all(w > 0 for _a, w in out)


def test_free_walls_are_summarized_the_same_way_as_retain_walls():
    free = [("S", 2000.0), ("D", 1100.0), ("D", 1100.0), ("S", 2000.0)]
    s = ra.summarize(free)
    assert 44.0 < s["saving_pct"] < 46.0 and s["faster_in"] == s["n_pairs"] == 2


def test_cli_prints_the_free_line_when_the_json_has_free_cycles(tmp_path):
    import json
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"cycles": [["S", 1000.0], ["D", 520.0], ["D", 520.0], ["S", 1000.0]],
                             "free_cycles": [["S", 2000.0], ["D", 1000.0], ["D", 1000.0], ["S", 2000.0]]}))
    r = subprocess.run([sys.executable, TOOL, "--summarize", str(p)], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    assert "+48.0" in r.stdout and "free wall" in r.stdout and "+50.0" in r.stdout


def test_the_free_wall_carries_what_the_frees_cost():
    tr, clock = Tracker(), Clock()
    engs = [FakeEngine(tr), FakeEngine(tr)]
    for e in engs:
        real = e.free
        e.free = lambda h, real=real: (clock.__setattr__("t", clock.t + 10000), real(h))[1]
    c = ra.cycle("S", engs, [progs(3), progs(3)], retain_fn, clock=clock)
    assert c["free_ns"] >= 6 * 10000 and c["retain_ns"] < 1000


def cli_summarize(tmp_path, doc_text):
    p = tmp_path / "r.json"
    p.write_text(doc_text)
    return subprocess.run([sys.executable, TOOL, "--summarize", str(p)], capture_output=True, text=True, check=False)


def test_summarize_refuses_a_receipt_without_cycles(tmp_path):
    """doc["cycles"] used to raise KeyError on a receipt missing the key."""
    import json
    r = cli_summarize(tmp_path, json.dumps({"ts": "x"}))
    assert r.returncode == 2 and "refused" in r.stderr


def test_summarize_refuses_a_non_object_receipt(tmp_path):
    import json
    r = cli_summarize(tmp_path, json.dumps([["S", 1.0], ["D", 1.0]]))
    assert r.returncode == 2 and "refused" in r.stderr


def test_summarize_refuses_a_truncated_cycle_row(tmp_path):
    """["S"] used to escape the two-field unpack as a bare ValueError."""
    import json
    r = cli_summarize(tmp_path, json.dumps({"cycles": [["S", 1000.0], ["D"], ["S", 1000.0]]}))
    assert r.returncode == 2 and "refused" in r.stderr


def test_summarize_refuses_non_finite_and_non_numeric_walls(tmp_path):
    """nan/inf walls used to render "+nan %"; strings died in the division."""
    import json
    for w in ("NaN", "Infinity", '"soon"', "null", "0", "-5"):
        body = '{"cycles": [["S", 1000.0], ["D", %s], ["D", 500.0], ["S", 1000.0]]}' % w
        r = cli_summarize(tmp_path, body)
        assert r.returncode == 2 and "refused" in r.stderr, w


def test_summarize_refuses_malformed_free_cycles(tmp_path):
    import json
    r = cli_summarize(tmp_path, json.dumps(
        {"cycles": [["S", 1000.0], ["D", 500.0], ["D", 500.0], ["S", 1000.0]],
         "free_cycles": "all"}))
    assert r.returncode == 2 and "refused" in r.stderr


def test_summarize_refuses_a_receipt_that_is_not_json(tmp_path):
    r = cli_summarize(tmp_path, "{not json")
    assert r.returncode == 2 and "refused" in r.stderr

def test_summarize_refuses_a_wall_time_past_the_float_range(tmp_path):
    """w71: math.isfinite(10**400) raises OverflowError, which main's
    OSError/ValueError/RetainError catch missed - a traceback instead of
    the named refusal. JSON allows whole numbers of any size."""
    import json
    for wall in (10 ** 400, -(10 ** 400)):
        r = cli_summarize(tmp_path, json.dumps(
            {"cycles": [["S", 1000.0], ["D", 500.0], ["D", 500.0], ["S", wall]],
             "free_cycles": "all"}))
        assert r.returncode == 2 and "refused" in r.stderr
