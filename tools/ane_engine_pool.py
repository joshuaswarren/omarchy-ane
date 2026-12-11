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

import queue
import threading
import time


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
        engine_index, job) must return the job's value."""
        jobs = list(jobs)
        results = [None] * len(jobs)
        calls = [[0, 0.0] for _ in self.sessions]
        work = queue.Queue()
        for i, job in enumerate(jobs):
            work.put((i, job))
        errors = []
        stat_lock = threading.Lock()

        def worker(engine_idx, session):
            while True:
                with stat_lock:
                    if errors:
                        return
                try:
                    index, job = work.get_nowait()
                except queue.Empty:
                    return
                t0 = time.perf_counter()
                try:
                    results[index] = submit(session, engine_idx, job)
                except Exception as exc:
                    with stat_lock:
                        errors.append((index, exc))
                    continue
                with stat_lock:
                    calls[engine_idx][0] += 1
                    calls[engine_idx][1] += time.perf_counter() - t0

        threads = [
            threading.Thread(target=worker, args=(i, session))
            for i, session in enumerate(self.sessions)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if errors:
            index, exc = errors[0]
            raise PoolError("job %d failed: %s" % (index, exc)) from exc
        return PoolResult(results, calls)
