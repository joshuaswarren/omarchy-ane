"""ane_direct_digest: fixed finite fp16 inputs and a stable output digest for bit-exact before/after checks."""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import ane_direct_digest as dd  # noqa: E402


def test_fixed_input_is_deterministic_and_the_requested_size():
    a, b = dd.fixed_input(4096, seed=1), dd.fixed_input(4096, seed=1)
    assert a.nbytes == 4096 and a.dtype == np.uint8 and bytes(a) == bytes(b)
    assert bytes(dd.fixed_input(4096, seed=2)) != bytes(a)


def test_fixed_input_is_finite_fp16():
    v = np.frombuffer(bytes(dd.fixed_input(8192, seed=3)), dtype=np.float16)
    assert np.isfinite(v).all() and float(np.abs(v).max()) < 16


def test_odd_sizes_are_padded_not_truncated():
    assert dd.fixed_input(4097, seed=1).nbytes == 4097


class FakeProg:
    """exec(ins, outs): outs[0] gets a function of ins[0] (so a changed input changes the digest)."""

    def __init__(self, flip=False):
        self.flip, self.n = flip, 0

    def exec(self, ins, outs):
        outs[0][:] = (ins[0] ^ 0x5A)[: outs[0].nbytes]
        if self.flip and self.n == 2:
            outs[0][0] ^= 1                       # one bit differs on the third run
        self.n += 1
        return 0.0


def test_digest_is_stable_across_runs():
    d = dd.program_digest(FakeProg(), in_bytes=4096, out_bytes=4096, runs=3, seed=7)
    assert len(d) == 64 and d == dd.program_digest(FakeProg(), 4096, 4096, 3, 7)


def test_a_run_that_differs_by_one_bit_is_refused():
    try:
        dd.program_digest(FakeProg(flip=True), in_bytes=4096, out_bytes=4096, runs=3, seed=7)
    except dd.DigestError as e:
        assert "differs" in str(e)
    else:
        raise AssertionError("a nondeterministic output must be refused")


def test_different_programs_give_different_digests():
    class Other(FakeProg):
        def exec(self, ins, outs):
            outs[0][:] = (ins[0] ^ 0x33)[: outs[0].nbytes]
            return 0.0
    assert dd.program_digest(FakeProg(), 4096, 4096, 2, 7) != dd.program_digest(Other(), 4096, 4096, 2, 7)


def test_a_run_that_does_not_write_its_output_is_refused():
    class WritesOnce:
        n = 0

        def exec(self, ins, outs):
            if self.n == 0:
                outs[0][:] = 7
            self.n += 1
            return 0.0
    try:
        dd.program_digest(WritesOnce(), 4096, 4096, 3, 1)
    except dd.DigestError:
        pass
    else:
        raise AssertionError("a stale output buffer must not pass as a repeated result")
