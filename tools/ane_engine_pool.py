#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Work-conserving dispatch of independent resident calls across engines.

ane_chain assigns each step to an engine in the spec, so a two-engine run
is a static split fixed before the first call. A static split cannot
absorb per-call cost variance or a rate asymmetry between accel0 and
accel1 (on the t8152 pair the per-call rates have measured 0.5% to ~5%
apart depending on boot and load); whichever list the slower engine
draws becomes the wall.

The pool instead holds one pull queue: each engine thread takes the next
job when its call returns, so a faster engine simply does more jobs and
the tail is at most one job long on the slow engine. Every job runs the
same retained program, so each program is retained once per engine at
pool setup rather than per job.

A session is any object with the ane_chain.Resident shape (open, close,
retain, call_multi, free), so the accel ioctl session and the debugfs
session both plug in, and a mock session exercises the scheduler in unit
tests without hardware.

    pool = EnginePool([Resident(path0).open(), Resident(path1).open()])
    handles = pool.retain_all("prog", bufs, text, text_const, kern, slot)
    result = pool.run(jobs, lambda session, engine_idx, job:
                      session.call_multi(handles[engine_idx],
                                         job["inputs"], job["outputs"]))
    # result.results[i] is job i's return value, result.engine_calls[e]
    # the per-engine job count and seconds.

Errors: if any job raises, the pool stops feeding the queue, joins the
engine threads, and raises PoolError naming the first job to fail.
"""

import errno
import os
import threading
import time
from collections import deque

# A resident open after a call timeout. No kernel code returns -1080:
# the driver reports the wedge as ESHUTDOWN, which open(2) surfaces as
# errno 108 and a negative-calling-convention path as -108. -1080 is the
# dispatch contract's own name for that wedge (issue #1085), chosen so a
# caller can never confuse it with a real errno: this path treats both
# kernel spellings as the wedge and never hands -1080 back. Negative
# return codes are errors; a positive int is a valid fd, never an errno.
TIMEOUT_OPEN_ERROR = -1080
_TIMEOUT_OPEN_CODES = frozenset({-1080, -108})
# Positive errno values an OSError carries for the same wedge.
_TIMEOUT_OPEN_ERRNOS = frozenset({errno.ESHUTDOWN, 1080})


def _is_timeout_open(code):
    return isinstance(code, int) and code in _TIMEOUT_OPEN_CODES


def _opener_code(opener):
    """opener() -> fd (>=0) or a negative errno, or raises OSError."""
    try:
        code = opener()
    except OSError as exc:
        if exc.errno in _TIMEOUT_OPEN_ERRNOS:
            return TIMEOUT_OPEN_ERROR
        raise
    if _is_timeout_open(code):
        return TIMEOUT_OPEN_ERROR
    return code


def open_resident_dispatch(opener, recover):
    """Open one resident engine on the dispatch path.

    After a call timeout the device open returns -1080 (or the kernel's
    -ESHUTDOWN, which this path treats as the same wedge). recover() runs
    once and the open is repeated. The value returned to the caller is
    never -1080: a cleared wedge returns the new fd, and a wedge that
    survives recovery returns -ENODEV.
    """
    code = _opener_code(opener)
    if not _is_timeout_open(code):
        return code
    recover()
    code = _opener_code(opener)
    if _is_timeout_open(code):
        return -errno.ENODEV
    return code


def open_session_for_dispatch(path, recover=None):
    """Open the session the pool dispatches on.

    A post-timeout wedge (errno 108 / 1080, or a session open that
    returns -1080) is recovered once. The caller never observes -1080.
    """
    import ane_chain

    def opener():
        session = ane_chain.open_resident(path)
        opened = session.open()
        if isinstance(opened, int) and opened < 0:
            return opened
        return session

    def recover_once():
        if recover is not None:
            recover()

    got = open_resident_dispatch(opener, recover_once)
    if got == -errno.ENODEV:
        raise OSError(errno.ENODEV, os.strerror(errno.ENODEV))
    if isinstance(got, int) and got < 0:
        raise OSError(-got, os.strerror(-got))
    return got


class PoolError(Exception):
    pass


class PoolResult:
    """results[i]: job i's return value; engine_calls[e]: (jobs, seconds)."""

    def __init__(self, results, engine_calls):
        self.results = results
        self.engine_calls = engine_calls


class EnginePool:
    """One pull queue feeding one worker thread per resident session."""

    def __init__(self, sessions):
        if not sessions:
            raise PoolError("an engine pool needs at least one session")
        self.sessions = list(sessions)

    def retain_all(self, name, bufs, text, text_const, kern, kern_slot):
        """Retain the same program on every engine; return [handle]. If a
        later retain fails, the handles already held are freed
        best-effort before the error re-raises."""
        handles = []
        try:
            for session in self.sessions:
                handles.append(session.retain(name, bufs, text,
                                              text_const, kern, kern_slot))
        except Exception:
            for session, handle in zip(self.sessions, handles):
                try:
                    session.free(handle)
                except Exception:
                    pass
            raise
        return handles

    def close(self):
        for session in self.sessions:
            session.close()

    def run(self, jobs, submit):
        """Run every job, returning PoolResult. submit(session,
        engine_index, job) must return the job's value.

        Lists and tuples are pulled directly; don't mutate them during
        the run. Other iterables are advanced on the caller thread while
        the engines run, with at most one queued job per engine. Keep
        yielded buffers valid until submit returns. If iteration fails,
        already submitted jobs finish; pending jobs are abandoned."""
        direct = type(jobs) in (list, tuple)
        source = enumerate(jobs)
        results = [None] * len(jobs) if direct else []
        calls = [[0, 0.0] for _ in self.sessions]
        pending = deque()
        ready = threading.Condition()
        finished = False
        cancelled = False
        errors = []

        def feed():
            # Never run user iterator code under the workers' lock.
            while True:
                with ready:
                    while len(pending) >= len(self.sessions) and not errors:
                        ready.wait()
                    if errors:
                        return
                item = next(source, None)
                if item is None:
                    return
                with ready:
                    if errors:  # a submit failed while next() ran
                        return
                    results.append(None)
                    pending.append(item)
                    ready.notify()

        def worker(engine_idx, session):
            while True:
                with ready:
                    while not direct and not pending and not finished and not errors:
                        ready.wait()
                    if cancelled or errors:
                        return
                    if direct:
                        item = next(source, None)
                        if item is None:
                            return
                        index, job = item
                    else:
                        if not pending:
                            return
                        index, job = pending.popleft()
                        ready.notify_all()
                t0 = time.perf_counter()
                try:
                    results[index] = submit(session, engine_idx, job)
                except BaseException as exc:
                    with ready:
                        errors.append((index, exc))
                        ready.notify_all()
                    return
                # Each worker owns one stats row and distinct result slots.
                calls[engine_idx][0] += 1
                calls[engine_idx][1] += time.perf_counter() - t0
                del job

        started = []
        try:
            for i, session in enumerate(self.sessions):
                t = threading.Thread(target=worker, args=(i, session))
                t.start()
                started.append(t)
            if not direct:
                feed()
        except BaseException:
            with ready:
                cancelled = True
            raise
        finally:
            with ready:
                finished = True
                ready.notify_all()
            for t in started:
                t.join()
        if errors:
            index, exc = errors[0]
            if not isinstance(exc, Exception):
                raise exc
            raise PoolError("job %d failed: %s" % (index, exc)) from exc
        return PoolResult(results, calls)
