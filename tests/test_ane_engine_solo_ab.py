"""ane_engine_solo_ab: the same programs on each engine, interleaved, and the per-engine speed difference."""
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import ane_engine_solo_ab as eab  # noqa: E402

TOOL = os.path.join(os.path.dirname(__file__), "..", "tools", "ane_engine_solo_ab.py")


class FakeClock:
    def __init__(self):
        self.t = 0

    def __call__(self):
        return self.t


class FakeSession:
    """call(h) advances the shared clock by per_call_ns[engine] and returns (ns, digest of the handle)."""

    def __init__(self, clock, per_call_ns, digest_xor=0):
        self.clock, self.per, self.dx = clock, per_call_ns, digest_xor
        self.calls = 0

    def call(self, h):
        self.clock.t += self.per
        self.calls += 1
        return self.per, (h * 0x9E3779B97F4A7C15 ^ self.dx) & (2 ** 64 - 1)


def make(per0, per1, dx1=0):
    clock = FakeClock()
    return clock, [FakeSession(clock, per0), FakeSession(clock, per1, dx1)]


def test_block_wall_is_the_sum_of_calls():
    clock, (s0, _) = make(300_000, 300_000)
    wall, digests = eab.run_block(s0, [1, 2, 3], clock=clock)
    assert wall == 900_000 and len(digests) == 3


def test_paired_ratio_sees_a_faster_engine_through_drift():
    # engine 1 is 5 % faster; both creep up 2 % per block in run order
    clock, ss = make(0, 0)
    out = []
    for i, e in enumerate((0, 1, 1, 0, 0, 1, 1, 0)):
        f = 1 + 0.02 * i
        out.append((e, 300_000 * (0.95 if e == 1 else 1.0) * f * 16))
    s = eab.summarize(out)
    assert 4.0 < s["paired_pct"] < 6.0, s       # engine 1 faster by about 5 %
    assert s["engine_faster_in"][1] == s["n_pairs"]


def test_no_difference_reads_as_zero():
    out = [(e, 300_000 * 16) for e in (0, 1, 1, 0, 0, 1, 1, 0)]
    assert abs(eab.summarize(out)["paired_pct"]) < 0.01


def test_ab_runs_the_order_and_refuses_a_digest_mismatch():
    clock, ss = make(300_000, 300_000, dx1=1)       # engine 1 returns different digests for the same program
    try:
        eab.ab(ss, [[1, 2], [1, 2]], order=(0, 1), passes=2, clock=clock)
    except eab.SoloError as e:
        assert "digest" in str(e)
    else:
        raise AssertionError("engines returning different digests for the same program must be refused")


def test_ab_returns_one_entry_per_block_in_order():
    clock, ss = make(300_000, 285_000)
    blocks = eab.ab(ss, [[1, 2, 3], [1, 2, 3]], order=(0, 1, 1, 0), passes=2, clock=clock)
    assert [e for e, _ in blocks] == [0, 1, 1, 0]
    assert blocks[0][1] == 3 * 300_000 * 1 and blocks[1][1] == 3 * 285_000      # median pass wall per block
    assert ss[0].calls > 0 and ss[1].calls > 0


def test_summarize_needs_both_engines():
    try:
        eab.summarize([(0, 1.0), (0, 1.0)])
    except eab.SoloError as e:
        assert "both" in str(e)
    else:
        raise AssertionError("one engine only")


def test_block_value_is_the_median_pass_not_the_fastest():
    clock = FakeClock()
    seq = iter([100, 100, 100, 100, 100, 100, 900, 900, 900])     # three passes of three calls: 300, 300, 2700

    class Jittery:
        def call(self, h):
            clock.t += next(seq)
            return 0, h

    blocks = eab.ab([Jittery(), Jittery()], [[1, 2, 3], [1, 2, 3]], order=(0,), passes=3, clock=clock)
    assert blocks[0][1] == 300
    seq2 = iter([100, 100, 100, 500, 500, 500, 900, 900, 900])    # 300, 1500, 2700: median is the middle one

    class Jittery2:
        def call(self, h):
            clock.t += next(seq2)
            return 0, h

    assert eab.ab([Jittery2(), Jittery2()], [[1, 2, 3], [1, 2, 3]], order=(0,), passes=3, clock=clock)[0][1] == 1500


def test_cli_summarizes_a_json_of_blocks(tmp_path):
    import json
    p = tmp_path / "b.json"
    p.write_text(json.dumps({"blocks": [[0, 4800000], [1, 4560000], [1, 4560000], [0, 4800000]]}))
    r = subprocess.run([sys.executable, TOOL, "--summarize", str(p)], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    assert "engine 1 faster" in r.stdout and "+5.0" in r.stdout
