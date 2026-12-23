#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""tools/ane_wavefront.py run_paired: a BaseException leg can not poison
the worker pool.

Regression for the #901 review finding: the leg guard caught Exception
only, so a SystemExit or KeyboardInterrupt escaping a pooled worker's
fn killed its daemon thread; _done still set in the worker's finally,
the corpse was released, and the next acquire deadlocked on wait().
The guard now catches BaseException, both legs always settle, and the
first error re-raises on the caller. Pool reuse after each failure is
checked on a bounded side thread so a real deadlock fails the test
instead of hanging the suite.
"""

import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_wavefront as wf  # noqa: E402


def _bounded_paired(legs, timeout=5.0):
    """run_paired on a side thread; a deadlock fails the assert instead
    of hanging pytest. Returns the raised exception or None."""
    out = []

    def go():
        try:
            wf.run_paired(legs, parallel=True)
        except BaseException as exc:
            out.append(exc)

    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(timeout)
    assert not t.is_alive(), "run_paired deadlocked on a reused worker"
    return out[0] if out else None


def noop():
    pass


@pytest.mark.parametrize("killer", [SystemExit, KeyboardInterrupt])
@pytest.mark.parametrize("pos", [0, 1])
def test_baseexception_leg_re_raises_and_pool_survives(killer, pos):
    def boom():
        raise killer("leg%d" % pos)

    legs = [(noop, ()), (noop, ())]
    legs[pos] = (boom, ())
    with pytest.raises(killer):
        wf.run_paired(legs, parallel=True)
    assert _bounded_paired([(noop, ()), (noop, ())]) is None


@pytest.mark.parametrize("pos", [0, 1])
def test_both_legs_settle_before_reraise(pos):
    """The healthy leg always runs to completion before the first
    error re-raises: a fast killer in either position must not skip
    the other leg's work."""
    done = threading.Event()

    def slow():
        time.sleep(0.05)
        done.set()

    def boom():
        raise SystemExit("leg%d" % pos)

    legs = [(noop, ()), (noop, ())]
    legs[pos] = (boom, ())
    legs[1 - pos] = (slow, ())
    with pytest.raises(SystemExit):
        wf.run_paired(legs, parallel=True)
    assert done.is_set()


def test_exception_still_re_raises_and_pool_survives():
    def boom():
        raise ValueError("plain failure")

    with pytest.raises(ValueError):
        wf.run_paired([(boom, ()), (noop, ())], parallel=True)
    assert _bounded_paired([(noop, ()), (noop, ())]) is None


def test_concurrent_pairs_do_not_deadlock():
    """Four callers racing the pool (idle cap 8) all finish."""
    errs = []

    def driver():
        try:
            for _ in range(8):
                wf.run_paired([(noop, ()), (noop, ())], parallel=True)
        except BaseException as exc:
            errs.append(exc)

    ts = [threading.Thread(target=driver) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
        assert not t.is_alive(), "concurrent run_paired deadlocked"
    assert errs == []


def test_reentrant_pair_from_inside_a_leg():
    """A leg that itself calls run_paired acquires a second worker and
    still completes."""
    done = []

    def outer():
        wf.run_paired([(noop, ()), (lambda: done.append(1), ())],
                      parallel=True)

    wf.run_paired([(outer, ()), (noop, ())], parallel=True)
    assert done == [1]


def test_parallel_false_path_still_reraises():
    """The fresh-thread arm collects and re-raises the same way."""
    def boom():
        raise SystemExit("threads")

    with pytest.raises(SystemExit):
        wf.run_paired([(noop, ()), (boom, ())], parallel=False)
